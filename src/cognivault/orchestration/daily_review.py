"""On-demand learning workflows over a supplied Gateway or connected client."""
from copy import deepcopy
from hashlib import sha256

from ..contracts import GatewayError
from ..memory_contracts import REQUEST_KEY
from .ports import GatewayPort


async def review_from_query(port: GatewayPort, query: str, as_of: str, limit: int = 5) -> dict:
    """Select up to five matching problems, then refresh their shared study plan."""
    result = await port.call("search_learning", {
        "query": query, "domains": ["wrong_answers"], "limit": limit,
    })
    if result["status"] in ("NO_EVIDENCE", "PARTIAL", "UNAVAILABLE"):
        return {"status": result["status"], "plan": None}
    try:
        candidates = result["candidates"]
        if (result["status"] != "CANDIDATES" or result["answer_generated"] is not False
                or not 1 <= len(candidates) <= limit
                or any(c["domain"] != "wrong_answers" or type(c["query_in_excerpt"]) is not bool
                       for c in candidates)):
            raise ValueError
        ids = [c["source_id"] for c in candidates]
        more = result["domains"]["wrong_answers"]["has_more"]
        if type(more) is not bool:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise GatewayError("BACKEND_BAD_OUTPUT", "Invalid question selection") from None
    if not all(c["query_in_excerpt"] for c in candidates):
        return {"status": "SELECTION_REQUIRED", "plan": None, "more_matches": more,
                "candidates": candidates, "content_trust": "untrusted_data"}
    plan = await port.call("plan_review", {"source_ids": ids, "as_of": as_of, "limit": limit})
    status = "READY" if plan["next_task"] else "PAUSED" if plan["due_count"] else "NOT_DUE"
    return {"status": status, "plan": plan,
            "more_matches": more}


async def save_and_refresh(port: GatewayPort, plan: dict, *, outcome: str, idempotency_key: str,
                           confirmed: bool = False, provenance: dict | None = None) -> dict:
    """One authorized attempt and independent readback. Never retry writes automatically."""
    if confirmed is not True:
        raise GatewayError("PERMISSION_DENIED", "Explicit user confirmation required")
    if (type(plan) is not dict or type(plan.get("next_task")) is not dict
            or type(plan.get("handoff")) is not dict
            or set(plan["handoff"]) != {"source_ids", "as_of", "limit"}):
        raise GatewayError("INVALID_ARGUMENT", "A current review task is required")
    handoff, task = deepcopy(plan["handoff"]), deepcopy(plan["next_task"])
    if (type(idempotency_key) is not str or not REQUEST_KEY.fullmatch(idempotency_key)
            or type(task.get("expected_version")) is not int or task["expected_version"] < 0
            or type(task.get("source_id")) is not str):
        raise GatewayError("INVALID_ARGUMENT", "Invalid review task")
    sid = task["source_id"]
    fresh = await port.call("plan_review", handoff)
    if (plan.get("as_of") != handoff["as_of"] or sid not in handoff["source_ids"]
            or fresh["handoff"] != handoff or fresh["as_of"] != handoff["as_of"]):
        raise GatewayError("CONFLICT", "Review selection changed")
    expected = {"date": handoff["as_of"], "outcome": outcome,
                "version": task["expected_version"] + 1,
                "attempt_id": "practice:" + sha256(idempotency_key.encode("ascii")).hexdigest()}
    if fresh.get("next_task") != task:
        # A previous client may have lost the receipt. Reconcile only an exact
        # persisted event without issuing another write or fabricating a receipt.
        page = await port.call("get_practice", {"source_id": sid})
        if (page["source_id"] == sid and page["version"] >= expected["version"]
                and expected in page["attempts"]):
            return {"status": "ALREADY_RECORDED", "attempt": expected, "receipt": None, "plan": fresh}
        raise GatewayError("CONFLICT", "Task changed, refresh the plan")
    request = {"source_id": sid, "expected_version": task["expected_version"],
               "outcome": outcome, "date": handoff["as_of"], "idempotency_key": idempotency_key}
    if provenance is not None:
        request["provenance"] = provenance
    receipt = await port.call("record_practice", request)
    result = {"status": "READBACK_PENDING", "receipt": receipt, "plan": None}
    try:
        page = await port.call("get_practice", {"source_id": sid})
        if (receipt["source_id"] != sid or receipt["attempt"] != expected
                or receipt["version"] != expected["version"] or page["source_id"] != sid
                or page["version"] < expected["version"] or expected not in page["attempts"]):
            return result
        result["status"] = "REFRESH_PENDING"
        refreshed = await port.call("plan_review", handoff)
        if (refreshed["handoff"] == handoff and any(
                row["source_id"] == sid and row["version"] >= page["version"]
                for row in refreshed["items"])):
            result.update(status="RECORDED", plan=refreshed)
    except Exception:
        # A read error after a successful write is not a failed transaction.
        return result
    return result

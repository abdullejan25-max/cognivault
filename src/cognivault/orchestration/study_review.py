"""Read-only Study review. A reviewer chooses text or one new query, never tools."""
from collections.abc import Awaitable, Callable
from copy import deepcopy
import re

from ..contracts import GatewayError
from .ports import GatewayPort

Reviewer = Callable[[dict], Awaitable[dict | None]]


async def review_study(port: GatewayPort, question: str, reviewer: Reviewer, *, limit: int = 3) -> dict:
    """Keep the original question across searches. No decision implies no citation."""
    first = await port.call("search_study", {"query": question, "limit": limit})
    return await _review(port, question, question, reviewer, limit, first)


async def _review_study_bundle(port: GatewayPort, question: str, query: str, reviewer: Reviewer,
                               limit: int, bundle: dict) -> dict:
    """Reuse just the Study search in an authorized three-domain result."""
    study = bundle["domains"].get("study")
    if (type(study) is not dict or study.get("status") not in ("ok", "partial", "unavailable")
            or type(study.get("errors")) is not list or type(study.get("partial_backends")) is not list
            or any(type(row) is not dict for row in bundle["evidence"])):
        _bad_output()
    material = [row for row in bundle["evidence"] if row.get("domain") == "study"]
    if type(study.get("returned")) is not int or study["returned"] != len(material):
        _bad_output()
    if study["status"] == "unavailable":
        return _outcome("UNAVAILABLE", 1)
    # Other failures (e.g. documents) stay visible in the original bundle.
    for item in study["errors"] + study["partial_backends"]:
        if type(item) is not dict or type(item.get("backend")) is not str:
            _bad_output()
        if item["backend"] in ("qmd", "local-bge"):
            return _outcome("PARTIAL", 1)
    rows = [{"source_id": row.get("citation"), "snippet": row.get("excerpt"),
             **{k: row[k] for k in ("title", "truncated", "retrieval_backend",
                                    "citation_key", "support_status") if k in row}}
            for row in material if "retrieval_backend" in row]
    return await _review(port, question, query, reviewer, limit, {"results": rows, "partial": False})


def _bad_output():
    raise GatewayError("BACKEND_BAD_OUTPUT", "Invalid Study response")


def _invalid():
    raise GatewayError("INVALID_ARGUMENT", "Invalid Study review decision")


def _outcome(status, searches, **fields):
    return {"status": status, "searches": searches, "answer_generated": False,
            "content_trust": "untrusted_data", **fields}


def _candidates(rows, limit):
    if type(rows) is not list or len(rows) > limit:
        _bad_output()
    keyed = {}
    for row in rows:
        if (type(row) is not dict or type(row.get("source_id")) is not str
                or not row["source_id"].startswith("study:") or type(row.get("snippet")) is not str
                or len(row["snippet"]) > 500 or type(row.get("truncated")) is not bool):
            _bad_output()
        if "citation_key" not in row:
            continue
        key = row["citation_key"]
        if (type(key) is not str or not re.fullmatch("[0-9a-f]{64}", key)
                or key in keyed or row.get("support_status") != "needs_review"):
            _bad_output()
        if not row["truncated"]:
            keyed[key] = row
    return keyed


async def _review(port, question, query, reviewer, limit, found):
    query = query.strip()
    for attempt in (1, 2):
        if found["partial"]:
            return _outcome("PARTIAL", attempt)
        candidates = _candidates(found["results"], limit)
        packet = {"question": question, "query": query, "can_refine": attempt == 1,
                  "results": found["results"], "content_trust": "untrusted_data"}
        if "related" in found:
            packet["related"] = found["related"]  # A lead is never in candidates.
        decision = await reviewer(deepcopy(packet))
        if decision is None:
            break
        if type(decision) is not dict:
            _invalid()
        if set(decision) == {"refinement"}:
            if attempt == 2:
                break
            term = decision["refinement"]
            if (type(term) is not str or not term.strip() or len(term) > 50
                    or term.strip().casefold() == query.casefold() or any(ord(c) < 32 for c in term)):
                _invalid()
            query = term.strip()
            found = await port.call("search_study", {"query": query, "limit": limit})
            continue
        if set(decision) != {"citation_key", "quote"}:
            _invalid()
        key, quote = decision["citation_key"], decision["quote"]
        if type(key) is not str or key not in candidates:
            _invalid()
        if quote is None:
            break
        check = await port.call("check_study_quote", {"query": query, "citation_key": key, "quote": quote})
        if check["status"] in ("CANDIDATE_MISSING", "QUOTE_MISMATCH"):
            return _outcome(check["status"], attempt)
        row = candidates[key]
        if (check["status"] != "QUOTE_FOUND" or check.get("support_status") != "needs_review"
                or check.get("source_id") != row["source_id"] or quote not in row["snippet"]):
            _bad_output()
        return _outcome("QUOTE_FOUND", attempt, source_id=row["source_id"], query=query,
                        citation_key=key, quote=quote, support_status="needs_review")
    return _outcome("INSUFFICIENT_EVIDENCE", attempt)

"""Read-only daily and seven-day review over a bounded, explicit selection."""
from collections import Counter
from datetime import date, timedelta
import re

from .contracts import GatewayError
from .review_schedule import build_review_schedule


def plan_review(gateway, source_ids, as_of, limit=10):
    """Rebuild from authoritative records on every client. Never trust a prior score."""
    gateway._require_capability("read")
    if (type(source_ids) is not list or not 1 <= len(source_ids) <= 20
            or any(type(s) is not str or not re.fullmatch("wrong-answer://sha256/[0-9a-f]{64}", s)
                   for s in source_ids)
            or len(set(source_ids)) != len(source_ids)
            or type(limit) is not int or not 1 <= limit <= 20
            or type(as_of) is not str or not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", as_of)):
        raise GatewayError("INVALID_ARGUMENT", "Invalid review selection")
    try:
        start = (date.fromisoformat(as_of) - timedelta(days=6)).isoformat()
    except (OverflowError, ValueError):
        raise GatewayError("INVALID_ARGUMENT", "Invalid review date") from None

    records = [gateway.get_practice(s) for s in source_ids]
    if [r["source_id"] for r in records] != source_ids:
        raise GatewayError("BACKEND_BAD_OUTPUT", "Unexpected practice source")
    plan = build_review_schedule(records, as_of, limit)
    counts = Counter(e["outcome"] for r in records for e in r["attempts"]
                     if start <= e["date"] <= as_of)
    plan["week"] = {
        "start": start, "end": as_of, "partial": plan["partial"],
        "attempt_count": counts.total(),
        "by_outcome": {key: counts[key] for key in ("correct", "incorrect", "assisted", "skipped")},
    }
    # The handoff contains inputs only. No answer, permissions, paths or write operation.
    plan["handoff"] = {"source_ids": list(source_ids), "as_of": as_of, "limit": limit}
    plan["content_trust"] = "untrusted_data"
    plan["next_task"] = None
    if plan["due_count"] > plan["deferred_count"]:
        sid = plan["queue"][0]["source_id"]
        record = records[source_ids.index(sid)]
        bundle = gateway.get_wrong_answer_bundle(sid, limit=1)
        question = bundle["source"]
        if (question["source_id"] != sid or
                (bundle["analyses"][0]["version"] if bundle["analyses"] else 0) != record["analysis_version"]):
            raise GatewayError("CONFLICT", "Review source changed during planning")
        task = {key: question[key] for key in ("source_id", "source_uri", "page_number", "question_text")}
        task["expected_version"] = record["version"]
        task["analysis_version"] = record["analysis_version"]
        plan["next_task"] = task
    return plan

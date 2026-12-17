"""Pure, bounded review of reported practice. No clock, stores or model calls."""
from collections import defaultdict
from datetime import date, timedelta
import re

from .contracts import GatewayError
from .public_text import PATH_REDACTION, _redact_local_paths, clean_text


# A same-day correction after help or a mistake cannot earn a spaced success.
_PRIORITY = {"skipped": 0, "correct": 1, "assisted": 2, "incorrect": 3}
_INTERVALS = (3, 4, 14)
_MAX_QUESTIONS = 20


def _invalid():
    return GatewayError("INVALID_ARGUMENT", "Invalid review schedule input")


def _date(value):
    if type(value) is str and len(value) == 10:
        try:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return day
        except ValueError:
            pass
    raise _invalid()


def _daily(row, cutoff, seen):
    """Keep one traceable observation per practice date, regardless of arrival order."""
    attempts = row.get("attempts")
    if type(attempts) is not list or len(attempts) > 20:
        raise _invalid()
    days = {}
    versions = set()
    for event in attempts:
        if type(event) is not dict:
            raise _invalid()
        key, version, outcome = event.get("attempt_id"), event.get("version"), event.get("outcome")
        if (type(key) is not str or not re.fullmatch(r"practice:[0-9a-f]{64}", key)
                or type(version) is not int or not 1 <= version <= row["version"]
                or type(outcome) is not str or outcome not in _PRIORITY):
            raise _invalid()
        day = _date(event.get("date"))
        signature = row["source_id"], version, day, outcome
        if key in seen:
            if seen[key] != signature:
                raise _invalid()
            continue
        if version in versions:
            raise _invalid()
        seen[key] = signature
        versions.add(version)
        if day > cutoff:
            continue
        previous = days.get(day)
        if previous and (_PRIORITY[previous["outcome"]], previous["version"]) >= (_PRIORITY[outcome], version):
            continue
        days[day] = {"date": day.isoformat(), "outcome": outcome, "version": version, "attempt_id": key}
    return [days[day] for day in sorted(days)], len(versions)


def _trend(events, partial):
    """Compare two pairs of independent practice dates, one vote per item-day."""
    dates = defaultdict(list)
    for event in events:
        if event["outcome"] in {"correct", "incorrect"}:
            dates[event["date"]].append(event["outcome"] == "correct")
    if partial or len(dates) < 4:
        return "insufficient_evidence"
    recent = [dates[d] for d in sorted(dates)[-4:]]
    first, second = recent[0] + recent[1], recent[2] + recent[3]
    change = sum(second) * len(first) - sum(first) * len(second)
    return "improving" if change > 0 else "declining" if change < 0 else "unchanged"


def _next_review(evidence, cutoff, partial):
    if partial:
        return cutoff, "history_incomplete", "insufficient_evidence"
    stage = 0
    due = None
    reason = "unattempted"
    for event in evidence:
        day, outcome = _date(event["date"]), event["outcome"]
        if outcome == "skipped":
            continue
        if outcome != "correct":
            stage = 0
            interval = 1
            reason = outcome
        elif due is None or day >= due:
            stage = min(stage + 1, len(_INTERVALS))
            interval = _INTERVALS[stage - 1]
            reason = "spaced_retest"
        else:
            continue  # Early successes do not delay an already scheduled retest.
        try:
            due = day + timedelta(days=interval)
        except OverflowError:
            raise _invalid() from None
    if due is None:
        return cutoff, "skipped" if evidence else reason, "insufficient_evidence"
    if stage == len(_INTERVALS):
        return due, reason, "retest_due" if due <= cutoff else "retained"
    return due, reason, "practicing" if stage else "needs_review"


def _summarize(row, cutoff, seen):
    if (type(row) is not dict or type(row.get("source_id")) is not str
            or not re.fullmatch(r"wrong-answer://sha256/[0-9a-f]{64}", row["source_id"])
            or type(row.get("topics")) is not list or len(row["topics"]) > 20
            or type(row.get("has_more")) is not bool
            or any(type(row.get(k)) is not int or row[k] < 0 for k in ("version", "analysis_version"))):
        raise _invalid()
    topics = set()
    for label in row["topics"]:
        if type(label) is not str or len(label) > 200:
            raise _invalid()
        label = _redact_local_paths(clean_text(label))
        if label and PATH_REDACTION not in label:
            topics.add(label)
    evidence, unique_versions = _daily(row, cutoff, seen)
    partial = row["has_more"] or row["version"] > unique_versions
    due, reason, mastery = _next_review(evidence, cutoff, partial)
    return {
        "source_id": row["source_id"], "topics": sorted(topics), "version": row["version"],
        "analysis_version": row["analysis_version"], "partial": partial, "evidence": evidence,
        "independent_days": sum(e["outcome"] in {"correct", "incorrect"} for e in evidence),
        "correct_days": sum(e["outcome"] == "correct" for e in evidence),
        "independent_trend": _trend(evidence, partial),
        "due_on": due.isoformat(), "reason": reason, "mastery": mastery,
    }


def _topic(label, records):
    partial = any(item["partial"] for item in records)
    states = {item["mastery"] for item in records}
    if partial or sum(bool(item["independent_days"]) for item in records) < 2:
        mastery = "insufficient_evidence"
    elif "needs_review" in states:
        mastery = "needs_review"
    elif "insufficient_evidence" in states:
        mastery = "insufficient_evidence"
    elif "practicing" in states:
        mastery = "practicing"
    elif "retest_due" in states:
        mastery = "retest_due"
    else:
        mastery = "retained"
    events = (e for item in records for e in item["evidence"])
    return {"topic": label, "source_ids": sorted(item["source_id"] for item in records),
            "mastery": mastery, "partial": partial, "independent_trend": _trend(events, partial),
            "independent_item_days": sum(item["independent_days"] for item in records),
            "correct_item_days": sum(item["correct_days"] for item in records)}


def build_review_schedule(items: list[dict], as_of: str, limit: int = 10) -> dict:
    """Summarize selected get_practice pages with current tags, as of a caller-selected date."""
    cutoff = _date(as_of)
    if (type(items) is not list or len(items) > _MAX_QUESTIONS
            or type(limit) is not int or not 1 <= limit <= _MAX_QUESTIONS):
        raise _invalid()
    seen = {}
    summaries = [_summarize(row, cutoff, seen) for row in items]
    if len({item["source_id"] for item in summaries}) != len(summaries):
        raise _invalid()
    groups = defaultdict(list)
    for item in summaries:
        for label in item["topics"]:
            groups[label].append(item)
    # A skip or a partial history may still be due. Do not immediately serve it again.
    deferred = {item["source_id"] for item in summaries if item["due_on"] <= as_of
                and item["evidence"] and item["evidence"][-1]["date"] == as_of}
    due = sorted((item for item in summaries if item["due_on"] <= as_of),
                 key=lambda item: (item["source_id"] in deferred, item["due_on"],
                                   item["mastery"] != "needs_review", item["source_id"]))
    return {
        "as_of": as_of, "items": summaries, "partial": any(item["partial"] for item in summaries),
        "topics": [_topic(label, records) for label, records in sorted(groups.items())],
        "due_count": len(due), "deferred_count": len(deferred), "has_more": len(due) > limit,
        "queue": [{k: item[k] for k in ("source_id", "due_on", "reason")} for item in due[:limit]],
    }

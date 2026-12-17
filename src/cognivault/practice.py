"""Explicit, ungraded attempts. Analysis revisions are never counted as attempts."""
from datetime import date as calendar_date
from hashlib import sha256
import json
import re

from .contracts import GatewayError
from .memory_contracts import REQUEST_KEY
from .memory_service import PRACTICE_PREDICATE
from .provenance import ReportedIdentity

_OUTCOMES = {"correct", "incorrect", "assisted", "skipped"}
_ATTEMPT = re.compile(r"practice:[0-9a-f]{64}")


def _valid_result(day, outcome):
    if (type(day) is not str or len(day) != 10 or type(outcome) is not str
            or outcome not in _OUTCOMES):
        return False
    try:
        value = calendar_date.fromisoformat(day)
    except ValueError:
        return False
    return value.isoformat() == day and value <= calendar_date.today()


def _conflict():
    return GatewayError("CONFLICT", "Practice history changed or cannot be verified")


def _context(gateway, source_id):
    gateway._require_capability("read")
    if gateway.memory_store is None:
        raise GatewayError("STORAGE_UNAVAILABLE", "Practice requires Memory storage")
    # Resolve the immutable question even when there are no attempts yet.
    bundle = gateway.get_wrong_answer_bundle(source_id, limit=1)
    slot = gateway.memory_store.matching_slot(source_id, PRACTICE_PREDICATE)
    if slot["total"] > 1:
        raise _conflict()
    return bundle, slot["memories"][0] if slot["total"] else None


def _decode(gateway, source_id, row):
    """Validate both the envelope and the original request binding before counting."""
    try:
        event = json.loads(row["value"])
        if (type(event) is not dict or set(event) != {"attempt_id", "date", "outcome", "version"}
                or type(event["attempt_id"]) is not str or not _ATTEMPT.fullmatch(event["attempt_id"])
                or not _valid_result(event["date"], event["outcome"])
                or type(event["version"]) is not int or event["version"] != row["version"]
                or row["source_refs"] != [source_id] or row["subject"] != source_id
                or row["predicate"] != PRACTICE_PREDICATE or row["state"] != "active"
                or row["epistemic_status"] != "unverified"):
            raise _conflict()
    except (ValueError, TypeError, RecursionError):
        raise _conflict() from None
    try:
        request = gateway.memory_store.request(event["attempt_id"].replace(":", "."))["request"]
    except GatewayError as error:
        if error.code != "RESOURCE_NOT_FOUND":
            raise
        raise _conflict() from None
    if (request["memory_id"], request["version"]) != (row["memory_id"], row["version"]):
        raise _conflict()
    return event


def record_practice(gateway, source_id, date, outcome, idempotency_key, expected_version, provenance=None):
    """Append one caller-reported result to the question's independent Memory history."""
    gateway._require_capability("write")
    gateway._require_capability("read")
    if (not _valid_result(date, outcome) or type(expected_version) is not int
            or not 0 <= expected_version < 1_000_000 or type(idempotency_key) is not str
            or not REQUEST_KEY.fullmatch(idempotency_key)):
        raise GatewayError("INVALID_ARGUMENT", "Invalid practice attempt")
    _, current = _context(gateway, source_id)
    digest = sha256(idempotency_key.encode("ascii")).hexdigest()
    event = {"attempt_id": "practice:" + digest, "date": date, "outcome": outcome,
             "version": expected_version + 1}
    args = dict(value=json.dumps(event, sort_keys=True, separators=(",", ":")),
                source_refs=[source_id], idempotency_key="practice." + digest, identity=ReportedIdentity.from_value(provenance))
    if expected_version == 0:
        result = gateway.memory_store.create(source_id, PRACTICE_PREDICATE, **args)
    else:
        if not current or expected_version > current["version"]:
            raise _conflict()
        # Reuse the original immutable guard for retries after newer attempts.
        # Memory checks request identity before its atomic compare-and-append.
        previous = current
        if expected_version != current["version"]:
            previous = gateway.memory_store.fetch(current["memory_id"], version=expected_version)["memory"]
        _decode(gateway, source_id, previous)
        result = gateway.memory_store.revise(
            previous["memory_id"], expected_version=expected_version,
            target_guard=previous["target_guard"], **args)
    receipt = result["memory"]
    if receipt["version"] != event["version"] or receipt["value"] != args["value"]:
        raise _conflict()
    return {"source_id": source_id, "attempt": event, "version": event["version"],
            "reused": result["reused"]}


def get_practice(gateway, source_id, limit=20, offset=0):
    """Newest registrations first. Topics and error type belong to the latest analysis."""
    gateway._require_capability("read")
    if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or not 0 <= offset <= 1000:
        raise GatewayError("INVALID_ARGUMENT", "Invalid practice page")
    bundle, current = _context(gateway, source_id)
    analysis = bundle["analyses"][0] if bundle["analyses"] else {}
    page = {"versions": [], "has_more": False, "total": 0}
    if current:
        page = gateway.memory_store.versions(current["memory_id"], limit, offset)
        if page["total"] != current["version"]:
            raise _conflict()
    return {"source_id": source_id, "topics": analysis.get("knowledge_points", []),
            "error_type": analysis.get("error_type"), "analysis_version": analysis.get("version", 0),
            "attempts": [_decode(gateway, source_id, row) for row in page["versions"]],
            "version": page["total"], "has_more": page["has_more"]}

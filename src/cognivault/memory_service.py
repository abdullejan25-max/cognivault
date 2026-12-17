"""Memory permission and evidence resolution at the Gateway boundary.

Reference resolution proves availability, never semantic truth. Verified is an
explicit, reported caller review with a note and currently accessible sources.
"""
from datetime import datetime, timezone
from .contracts import GatewayError
from .memory_contracts import EVIDENCE_ID, normalized, validate_assessment, validate_references, validate_target_guard
from .provenance import ReportedIdentity


PRACTICE_PREDICATE = "cognivault.practice.v1"


def _is_practice_slot(slot):
    subject, predicate = slot.get("subject"), slot.get("predicate")
    if type(subject) is not str or type(predicate) is not str or len(subject) > 200 or len(predicate) > 120:
        return False
    subject = normalized(subject)
    return (normalized(predicate) == PRACTICE_PREDICATE and subject.startswith("wrong-answer://")
            and EVIDENCE_ID.fullmatch(subject) is not None)


def resolve_sources(gateway, refs):
    gateway._require_capability("read")
    result = []
    for ref in refs:
        try:
            if ref.startswith("history:"):
                source_time = gateway.fetch_history_item(ref)["item"]["created_at"]
            elif ref.startswith("message:"):
                source_time = gateway.fetch_canonical_message(ref, length=1, evidence_limit=1)["message"].get("occurred_at")
            elif ref.startswith("document://"):
                gateway.fetch_document(ref)
                source_time = None
            else:
                gateway.get_wrong_answer_bundle(ref, limit=1)
                source_time = None
            result.append({"source_ref": ref, "status": "resolved", "occurred_at":source_time})
        except GatewayError as error:
            result.append({"source_ref": ref, "status": "unavailable", "error_code": error.code})
    return result


def decorate(gateway, record):
    result = dict(record)
    result["source_resolution"] = resolve_sources(gateway, record["source_refs"])
    result["sources_resolved"] = all(r["status"] == "resolved" for r in result["source_resolution"])
    result["effective_epistemic_status"] = ("unverified" if record["epistemic_status"] == "verified" and not result["sources_resolved"] else record["epistemic_status"])
    result["evidence_verified"] = False  # Semantic truth is never inferred from ID existence.
    times = [r["occurred_at"] for r in result["source_resolution"] if r.get("occurred_at")]
    parsed = []
    for time in times:
        try:
            stamp = datetime.fromisoformat(time.replace("Z", "+00:00"))
            if stamp.tzinfo is not None: parsed.append(stamp.astimezone(timezone.utc))
        except (ValueError,TypeError):
            pass  # Invalid or undated evidence cannot establish recency.
    result["source_latest_at"] = max(parsed).isoformat().replace("+00:00","Z") if parsed else None
    result["source_time_status"] = ("future" if any(t > datetime.now(timezone.utc) for t in parsed)
                                    else "reported" if parsed else "undated")
    if record["epistemic_status"] == "verified" and result["source_time_status"] == "future":
        result["effective_epistemic_status"] = "unverified"
    result["currency_verified"] = False  # Recording now cannot make an old statement current.
    result["is_current"] = record["state"] == "active"
    return result


def execute(gateway, operation, arguments):
    write = operation in {"create", "revise", "retire"}
    gateway._require_capability("write" if write else "read")
    store = gateway.memory_store
    if store is None:
        raise GatewayError("STORAGE_UNAVAILABLE", "Memory is not configured")
    args = dict(arguments)
    if operation in {"revise", "retire"}:
        args["target_guard"] = validate_target_guard(args.get("target_guard"))
    if write:
        # The generic Memory API must not append, forge or retire practice events.
        # Reserve only the exact source/predicate pair, not ordinary request keys.
        if _is_practice_slot(args if operation == "create" else args["target_guard"]):
            raise GatewayError("INVALID_ARGUMENT", "Use the practice operation for practice records")
        status = args.get("epistemic_status", "unverified")
        note = args.get("verification_note")
        validate_assessment(status, note)
        refs = validate_references(args["source_refs"])
        if status == "verified":
            resolution = resolve_sources(gateway, refs)
            if not all(r["status"] == "resolved" for r in resolution):
                raise GatewayError("RESOURCE_NOT_FOUND", "Memory verification sources are unavailable")
        args["identity"] = ReportedIdentity.from_value(args.pop("provenance", None))
    if operation in {"revise", "retire"}:
        result = store.revise(**args, retire=operation == "retire")
    else:
        result = getattr(store, operation)(**args)
    # A write-only caller receives its own assertion receipt, never source contents.
    if "read" in gateway.capabilities or "admin" in gateway.capabilities:
        if "memory" in result:
            result["memory"] = decorate(gateway, result["memory"])
            latest = store.fetch(result["memory"]["memory_id"])["memory"]
            result["memory"]["is_current"] = result["memory"]["state"] == "active" and latest["version"] == result["memory"]["version"]
        for key in ("memories", "versions"):
            if key in result:
                latest_version = store.fetch(args["memory_id"])["memory"]["version"] if key == "versions" else None
                result[key] = [decorate(gateway, r) for r in result[key]]
                if key == "versions":
                    for r in result[key]:
                        r["is_current"] = r["state"] == "active" and r["version"] == latest_version
    elif write:
        receipt = result["memory"]
        fields = ("memory_id", "version", "subject", "predicate", "value", "state", "source_refs", "epistemic_status", "verification_note")
        if operation != "create":
            fields = tuple(k for k in fields if k not in {"subject", "predicate"})
        result["memory"] = {k: receipt[k] for k in fields}
        result["receipt_only"] = True
    return result

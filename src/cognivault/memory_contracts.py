"""Pure validation, normalization and stable digests shared by Memory readers and writers."""
import hashlib
import json
import re
import unicodedata

from .contracts import GatewayError


CANDIDATE_CLASSES = {"fact_update", "preference_change", "historical_statement", "inference"}
CANDIDATE_ID = re.compile(r"candidate:[0-9a-f]{32}\Z")
MEMORY_ID = re.compile(r"memory:[0-9a-f]{32}\Z")
EVIDENCE_ID = re.compile(
    r"(?:history:[0-9a-f]{64}|message:[0-9a-f]{64}|"
    r"(?:document|wrong-answer)://sha256/[0-9a-f]{64})\Z"
)
REQUEST_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
RECORD_HASH = re.compile(r"[0-9a-f]{64}\Z")


def invalid_memory() -> GatewayError:
    return GatewayError("INVALID_ARGUMENT", "Invalid Memory request")


def validate_text(value: object, maximum: int) -> str:
    if type(value) is not str or not 1 <= len(value.strip()) <= maximum or len(value) > maximum \
            or any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise invalid_memory()
    return value.strip()


def validate_references(value: object) -> list[str]:
    if type(value) is not list or not 1 <= len(value) <= 16 \
            or any(type(ref) is not str or EVIDENCE_ID.fullmatch(ref) is None for ref in value) \
            or len(value) != len(set(value)):
        raise invalid_memory()
    return sorted(value)


def payload_digest(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_target_guard(guard: object) -> dict:
    """A read binding, not an authorization token or a semantic truth claim."""
    if type(guard) is not dict or set(guard) != {"memory_id", "subject", "predicate", "version", "record_sha256"}:
        raise invalid_memory()
    if type(guard["memory_id"]) is not str or MEMORY_ID.fullmatch(guard["memory_id"]) is None \
            or type(guard["version"]) is not int or not 1 <= guard["version"] <= 1000000 \
            or type(guard["record_sha256"]) is not str or RECORD_HASH.fullmatch(guard["record_sha256"]) is None:
        raise invalid_memory()
    validate_text(guard["subject"], 200)
    validate_text(guard["predicate"], 120)
    return dict(guard)


def target_guard(record: dict) -> dict:
    fields = ("memory_id", "subject", "predicate", "version", "value", "state",
              "source_refs", "epistemic_status", "verification_note", "recorded_at")
    return {**{k: record[k] for k in ("memory_id", "subject", "predicate", "version")},
            "record_sha256": payload_digest({k: record[k] for k in fields})}


def validate_assessment(status: str, note: str | None) -> None:
    if type(status) is not str or status not in {"unverified", "verified", "inference"}:
        raise invalid_memory()
    if note is not None:
        validate_text(note, 1000)
    if status == "verified" and note is None:
        raise invalid_memory()


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def candidate_digest(payload: dict) -> str:
    """Relation snapshots can change between retries of the same proposal."""
    return payload_digest({k: v for k, v in payload.items()
                           if k not in {"relations", "relation_scan_truncated"}})

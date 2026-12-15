"""Shared decoding for bounded Codex records, independent of their destination."""

import json


RECORD_TYPES = frozenset({"session_meta", "event_msg", "response_item", "turn_context", "compacted"})


class _DuplicateJSONKey(ValueError):
    pass


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKey
        result[key] = value
    return result


def decode_line(raw: bytes) -> tuple[object, str | None]:
    """Return a value and a path-free error code. JSON null is valid."""
    try:
        return json.loads(raw, object_pairs_hook=_unique_keys), None
    except _DuplicateJSONKey:
        return None, "duplicate_json_key"
    except (ValueError, RecursionError):
        # Includes malformed JSON, invalid encodings and the integer digit cap.
        return None, "malformed_json"

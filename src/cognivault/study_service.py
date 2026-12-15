"""Study search policy shared by direct and cross-domain Gateway requests."""
from contextlib import nullcontext
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from uuid import uuid4

from .adapters.study_qmd import QmdSearchResults, QmdStudyBackend
from .adapters.study_semantic import SemanticHits, SemanticStudyBackend
from .chinese_study import rank_study_hits
from .contracts import BackendStudyHit, GatewayError, SafeStudyResult, StudyBackend
from .learning_retrieval import study_queries
from .policy import safe_relative_source_path
from .public_text import PATH_REDACTION, clean_text, _redact_local_paths


_PUBLIC_BACKEND_MESSAGES = {
    "INVALID_ARGUMENT": "Study request is invalid",
    "STUDY_UNAVAILABLE": "Study search is unavailable",
    "QMD_NOT_FOUND": "Study search executable is unavailable",
    "QMD_RUNTIME_UNSAFE": "Study runtime is unsafe",
    "QMD_VERSION_UNSUPPORTED": "Study search version is unsupported",
    "BACKEND_TIMEOUT": "Study search timed out",
    "BACKEND_BAD_OUTPUT": "Study backend returned invalid results",
    "OUTSIDE_ALLOWLIST": "Study source is outside the allowed root",
    "INTERNAL_ERROR": "Study search failed",
    "PAYLOAD_TOO_LARGE": "Study collection exceeds size limits",
}


def supports_quote(backend: StudyBackend | None) -> bool:
    return isinstance(backend, SemanticStudyBackend)


def search(root: Path | None, backend: StudyBackend | None, query: str, limit: int) -> dict:
    query, root = _validated_study_search(root, backend, query, limit, 20)
    try:
        variants = (query,) if getattr(backend, "handles_rewrites", False) else study_queries(query)
        session = (backend.search_session() if isinstance(backend, QmdStudyBackend)
                   else nullcontext(backend.search))
        try:
            with session as run_search:
                for variant in variants:
                    raw_hits = run_search(variant, limit)
                    if not isinstance(raw_hits, (list, tuple)) or len(raw_hits) > limit:
                        raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
                    unavailable = raw_hits.unavailable_source_count if isinstance(raw_hits, QmdSearchResults) else 0
                    if type(unavailable) is not int or not 0 <= unavailable <= limit - len(raw_hits):
                        raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
                    if raw_hits or unavailable or isinstance(raw_hits, SemanticHits):
                        break
        except GatewayError as exc:
            correlation_id = uuid4().hex if exc.code == "INTERNAL_ERROR" else None
            raise GatewayError(exc.code, _PUBLIC_BACKEND_MESSAGES[exc.code], correlation_id) from None
        backend_name = backend.name
        if not isinstance(backend_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", backend_name):
            raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
        safe_hits = [_safe_hit(root, hit, backend_name) for hit in raw_hits]
        lead = None
        if isinstance(raw_hits, SemanticHits) and not safe_hits and raw_hits.related is not None:
            lead = _safe_hit(root, raw_hits.related, backend_name)
        if variant != query and not unavailable:
            safe_hits = rank_study_hits(query, safe_hits)
    except GatewayError:
        raise
    except TimeoutError:
        raise GatewayError("BACKEND_TIMEOUT", "Study search timed out") from None
    except FileNotFoundError:
        raise GatewayError("QMD_NOT_FOUND", "Study search executable is unavailable") from None
    except Exception:
        raise GatewayError("INTERNAL_ERROR", "Study search failed", uuid4().hex) from None
    result = {
        "backend": backend_name,
        "truncated": any(hit.truncated for hit in safe_hits),
        "partial": unavailable > 0,
        "unavailable_source_count": unavailable,
        "results": [hit.to_dict() for hit in safe_hits],
    }
    if supports_quote(backend):
        for row in result["results"]:
            # Bind to the displayed, sanitized excerpt only. A key never grants access.
            material = json.dumps([query, row["source_id"], row["snippet"]], separators=(",", ":"))
            row.update(citation_key=sha256(material.encode("ascii")).hexdigest(),
                       support_status="needs_review")
    if lead is not None:
        result["related"] = {**lead.to_dict(), "notice": "Related lead only. Verify before citing."}
    return result


def check_quote(root, backend, query, citation_key, quote):
    """Re-read authorized sources. A verbatim match cannot establish entailment."""
    if (type(citation_key) is not str or not re.fullmatch("[a-f0-9]{64}", citation_key)
            or type(quote) is not str or not quote.strip() or len(quote) > 500 or "\0" in quote):
        raise GatewayError("INVALID_ARGUMENT", "Invalid Study quote check")
    if not supports_quote(backend):
        raise GatewayError("STUDY_UNAVAILABLE", "Study quote checks require semantic search")
    # Recompute the full public window so a different client limit cannot hide
    # an otherwise unchanged candidate. Never look up a caller-supplied path.
    results = search(root, backend, query, 20)["results"]
    for row in results:
        if row["citation_key"] == citation_key:
            if row["truncated"] or not any(quote in text for text in row["snippet"].split(PATH_REDACTION)):
                return {"status": "QUOTE_MISMATCH"}
            return {"status": "QUOTE_FOUND", "source_id": row["source_id"],
                    "support_status": "needs_review"}
    return {"status": "CANDIDATE_MISSING"}


def _validated_study_search(root, backend, query: str, limit: int, maximum: int) -> tuple[str, Path]:
    if not isinstance(query, str):
        raise GatewayError("INVALID_ARGUMENT", "Query must be text")
    query = query.strip()
    if not 1 <= len(query) <= 500 or "\x00" in query:
        raise GatewayError("INVALID_ARGUMENT", "Query length or content is invalid")
    if type(limit) is not int or not 1 <= limit <= maximum:
        raise GatewayError("INVALID_ARGUMENT", f"Limit must be an integer from 1 to {maximum}")

    if root is None or not root.is_dir() or not os.access(root, os.R_OK) or backend is None:
        raise GatewayError("STUDY_UNAVAILABLE", "Study search is unavailable")
    return query, root


def diagnostics(root: Path | None, backend: StudyBackend | None, query: str, limit: int) -> dict:
    _validated_study_search(root, backend, query, limit, 3)
    if not isinstance(backend, QmdStudyBackend):
        raise GatewayError("STUDY_UNAVAILABLE", "Study diagnostics are unavailable")
    try:
        return backend.diagnostics(query.strip(), limit)
    except Exception:
        # Never export raw runtime, URI or filesystem exceptions.
        raise GatewayError("INTERNAL_ERROR", "Study diagnostics failed", uuid4().hex) from None


def _safe_hit(root: Path, hit: BackendStudyHit, backend_name: str) -> SafeStudyResult:
    if not isinstance(hit, BackendStudyHit):
        raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
    if not isinstance(hit.title, str) or not isinstance(hit.snippet, str):
        raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
    score = hit.score
    numeric_score = None
    if score is not None:
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
        try:
            numeric_score = float(score)
        except (OverflowError, TypeError, ValueError):
            raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results") from None
        if not math.isfinite(numeric_score):
            raise GatewayError("BACKEND_BAD_OUTPUT", "Study backend returned invalid results")
    relative = safe_relative_source_path(root, hit.source_path)
    title = clean_text(_redact_local_paths(hit.title))[:200]
    snippet = clean_text(_redact_local_paths(hit.snippet))
    truncated = len(snippet) > 500
    return SafeStudyResult(
        title=title,
        snippet=snippet[:500],
        source_id=f"study:{relative}",
        source_path=relative,
        retrieval_backend=backend_name,
        score=numeric_score,
        truncated=truncated,
    )

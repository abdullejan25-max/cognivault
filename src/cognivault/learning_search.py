"""Read-only candidate retrieval across explicitly selected learning sources."""
import re
import unicodedata

from .contracts import GatewayError
from .public_text import clean_text, _redact_local_paths


DOMAINS = ("study", "documents", "wrong_answers")
EXCERPT_CHARS = 500
_SHA256 = r"[0-9a-f]{64}"


def _require(condition):
    if not condition:
        raise GatewayError("BACKEND_BAD_OUTPUT", "Invalid learning search response")


def _candidate(domain, row):
    """Project public Gateway results onto a minimal, source-addressable shape."""
    _require(type(row) is dict)
    metadata = {}
    truncated = False
    if domain == "study":
        source = row["source_id"]
        _require(source.startswith("study:") and 6 < len(source) <= 4096
                 and not any(unicodedata.category(c).startswith("C") or c in ":\\" for c in source[6:])
                 and all(part not in {"", ".", ".."} for part in source[6:].split("/")))
        metadata["title"] = clean_text(_redact_local_paths(row["title"]))[:200]
        truncated = row["truncated"]
        _require(type(truncated) is bool)
        if "citation_key" in row or "support_status" in row:
            _require(row.get("support_status") == "needs_review"
                     and re.fullmatch(_SHA256, row["citation_key"]))
            metadata["citation_key"] = row["citation_key"]
    elif domain == "documents":
        doc, page, chunk = row["document_uri"], row["page_number"], row["chunk_uri"]
        _require(re.fullmatch("document://sha256/" + _SHA256, doc)
                 and re.fullmatch("chunk://sha256/" + _SHA256, chunk)
                 and type(page) is int and page > 0)
        source = f"{doc}/page/{page}"
        _require(row["page_uri"] == source)
        metadata.update(document_uri=doc, page_number=page, chunk_uri=chunk)
        # The public page API has already capped this snippet at 500 characters.
        truncated = len(row["snippet"]) >= EXCERPT_CHARS
    else:
        source, uri, page = row["source_id"], row["source_uri"], row["page_number"]
        _require(re.fullmatch("wrong-answer://sha256/" + _SHA256, source)
                 and re.fullmatch("(asset|document)://sha256/" + _SHA256, uri)
                 and (page is None or (type(page) is int and page > 0 and uri.startswith("document:"))))
        metadata.update(source_uri=uri, page_number=page)
    # A wrong-answer search can match an earlier answer or analysis. Do not
    # reveal either in a preview that may be used for an independent retry.
    text = row["question_text" if domain == "wrong_answers" else "snippet"]
    excerpt = clean_text(_redact_local_paths(text))
    return dict(domain=domain, source_id=source, excerpt=excerpt[:EXCERPT_CHARS],
                truncated=truncated or len(excerpt) > EXCERPT_CHARS,
                support_status="needs_review", **metadata)


def _unpack(domain, result, limit):
    _require(type(result) is dict and result.get("ok", True) is True)
    rows = result["results"]
    _require(type(rows) is list and len(rows) <= limit)
    summary = {"status": "ok", "returned": len(rows), "has_more": None}
    if domain == "study":
        missing = result["unavailable_source_count"]
        _require(type(missing) is int and 0 <= missing <= limit - len(rows)
                 and result["partial"] is (missing > 0))
        if missing:
            summary.update(status="partial", unavailable_source_count=missing)
    else:
        _require(type(result["has_more"]) is bool)
        summary["has_more"] = result["has_more"]
    # Never silently keep a subset of a malformed page or promote related leads.
    return summary, [_candidate(domain, row) for row in rows]


def search_learning(gateway, query, domains=None, limit=3):
    """One bounded search per domain. A candidate is never a verified claim."""
    gateway._require_capability("read")
    if domains is None:
        domains = list(DOMAINS)
    if (type(query) is not str or len(query) > 200 or not query.strip()
            or any(unicodedata.category(c).startswith("C") for c in query)
            or type(limit) is not int or not 1 <= limit <= 5
            or type(domains) is not list or not 1 <= len(domains) <= len(DOMAINS)
            or any(type(d) is not str or d not in DOMAINS for d in domains)
            or len(set(domains)) != len(domains)):
        raise GatewayError("INVALID_ARGUMENT", "Invalid learning search request")

    summaries, candidates = {}, []
    for domain in domains:
        try:
            search = getattr(gateway, "search_" + domain)
            result = search(query.strip(), limit=limit)
            try:
                summary, selected = _unpack(domain, result, limit)
            except (KeyError, TypeError, AttributeError, ValueError):
                raise GatewayError("BACKEND_BAD_OUTPUT", "Invalid learning search response") from None
        except GatewayError as error:
            if error.code == "PERMISSION_DENIED":
                raise GatewayError("PERMISSION_DENIED", "Capability is not enabled") from None
            code = error.code
        except Exception:
            code = "INTERNAL_ERROR"
        else:
            summaries[domain] = summary
            candidates.extend(selected)
            continue
        summaries[domain] = dict(status="unavailable", returned=0, has_more=None, error_code=code)

    # The index can match a hidden answer, analysis or text beyond a preview.
    # Describe what is visible without revealing which hidden field matched.
    term = query.strip().casefold()
    for candidate in candidates:
        candidate["query_in_excerpt"] = term in candidate["excerpt"].casefold()
    states = {s["status"] for s in summaries.values()}
    if states == {"unavailable"}:
        status = "UNAVAILABLE"
    elif states != {"ok"}:
        status = "PARTIAL"
    else:
        status = "CANDIDATES" if candidates else "NO_EVIDENCE"
    return dict(status=status, domains=summaries, candidates=candidates,
                content_trust="untrusted_data", answer_generated=False)

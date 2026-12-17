"""Local, invented study material. No client, persistent profile or model required."""
import base64
import json

import pytest

from cognivault.adapters.documents import SQLiteDocumentStore
from cognivault.config import AppConfig
from cognivault.contracts import GatewayError
from cognivault.gateway import Gateway
from cognivault.learning_search import search_learning
from test_study_quote import Vector
from test_study_semantic import opened


@pytest.fixture
def library(tmp_path):
    study = opened(tmp_path, ["first.md"])
    note = tmp_path / "study/first.md"
    note.write_text("课堂实验，样本一的质量是三克。", encoding="utf8")
    study.study_backend._encoder = Vector()
    assets = tmp_path / "assets"
    assets.mkdir()
    store = SQLiteDocumentStore(assets, tmp_path / "synthetic.db")
    writer = Gateway(study.config, study.study_backend, document_store=store,
                     capabilities=frozenset({"read", "write", "ingest"}))
    doc = writer.ingest_documents([{
        "title": "练习题", "media_type": "text/plain",
        "content_base64": base64.b64encode("实验一\f实验二".encode()).decode(),
    }])["documents"][0]["document_uri"]
    source = writer.register_wrong_answer_source(
        doc, "实验条件是什么？ " + "甲" * 600, "旧答案", 1)["source"]
    return Gateway(study.config, study.study_backend, document_store=store), note, doc, source


def test_all_domains_bound_lookups_and_do_not_mark_candidates_as_answers(library):
    gateway, note, doc, source = library
    packet = search_learning(gateway, "  实验  ", limit=1)
    assert packet["status"] == "CANDIDATES"
    assert packet["content_trust"] == "untrusted_data" and packet["answer_generated"] is False
    book, page, problem = packet["candidates"]
    assert [row["domain"] for row in packet["candidates"]] == ["study", "documents", "wrong_answers"]
    assert all(row["support_status"] == "needs_review" for row in packet["candidates"])
    assert all(d["status"] == "ok" and d["returned"] == 1 for d in packet["domains"].values())
    assert packet["domains"]["documents"]["has_more"] is True
    assert packet["domains"]["study"]["has_more"] is None
    assert book["source_id"] == "study:first.md"
    assert book["excerpt"] == note.read_text("utf8")
    assert page["document_uri"] == doc and page["chunk_uri"].startswith("chunk://")
    assert page["source_id"] == f"{doc}/page/{page['page_number']}"
    assert problem["source_id"] == source["source_id"]
    assert problem["source_uri"] == doc and problem["page_number"] == 1
    assert problem["truncated"] and len(problem["excerpt"]) == 500
    rendered = json.dumps(packet, ensure_ascii=False)
    assert "旧答案" not in rendered and str(note.parent) not in rendered
    assert not any("citation_key" in r for r in (page, problem))
    assert gateway.check_study_quote("实验", book["citation_key"], "五克")["status"] == "QUOTE_MISMATCH"
    assert gateway.check_study_quote("实验", book["citation_key"], "三克")["status"] == "QUOTE_FOUND"
    note.write_text("课堂实验，其他样本的质量是三克。", encoding="utf8")
    assert gateway.check_study_quote("实验", book["citation_key"], "三克")["status"] == "CANDIDATE_MISSING"


def test_explicit_scope_and_empty_evidence_do_not_expand_search(library, monkeypatch):
    gateway, *_ = library
    for name in ("search_study", "search_wrong_answers", "search_history", "search_memory"):
        monkeypatch.setattr(gateway, name, lambda *a, **k: pytest.fail("out-of-scope read"))
    packet = search_learning(gateway, "absent", ["documents"])
    assert packet["status"] == "NO_EVIDENCE" and not packet["candidates"]
    assert set(packet["domains"]) == {"documents"}


def test_unconfigured_is_not_no_evidence_and_partial_preserves_available_sources(library):
    gateway, *_ = library
    missing = Gateway(AppConfig("0.1.0"), None)
    assert search_learning(missing, "x")["status"] == "UNAVAILABLE"
    mixed = Gateway(gateway.config, None, document_store=gateway.document_store)
    for query in ("absent", "实验"):
        packet = search_learning(mixed, query)
        assert packet["status"] == "PARTIAL"
        assert packet["domains"]["study"]["error_code"] == "STUDY_UNAVAILABLE"
        assert len(packet["candidates"]) == (0 if query == "absent" else 3)


def test_lead_only_is_not_evidence(library):
    gateway, *_ = library
    gateway.study_backend._encoder = Vector(0.6)
    assert "related" in gateway.search_study("课程")
    packet = search_learning(gateway, "课程", ["study"])
    assert packet["status"] == "NO_EVIDENCE" and packet["candidates"] == []


def test_partial_study_and_public_error_codes_only(library, monkeypatch):
    gateway, *_ = library
    def partial(query, limit):
        return {"results": [], "partial": True, "unavailable_source_count": 1}
    def missing(query, limit):
        raise GatewayError("STORAGE_UNAVAILABLE", "PRIVATE error detail")
    def unexpected(query, limit):
        raise OSError("PRIVATE backend path")
    monkeypatch.setattr(gateway, "search_study", partial)
    monkeypatch.setattr(gateway, "search_documents", missing)
    monkeypatch.setattr(gateway, "search_wrong_answers", unexpected)
    packet = search_learning(gateway, "PRIVATE")
    assert packet["status"] == "PARTIAL" and not packet["candidates"]
    assert packet["domains"]["study"]["unavailable_source_count"] == 1
    assert packet["domains"]["documents"]["error_code"] == "STORAGE_UNAVAILABLE"
    assert packet["domains"]["wrong_answers"]["error_code"] == "INTERNAL_ERROR"
    assert "PRIVATE" not in str(packet)


def test_denied_is_fatal_even_after_an_earlier_hit(library, monkeypatch):
    gateway, *_ = library
    def denied(*args, **kwargs):
        raise GatewayError("PERMISSION_DENIED", "PRIVATE")
    monkeypatch.setattr(gateway, "search_documents", denied)
    monkeypatch.setattr(gateway, "search_wrong_answers", lambda *a, **k: pytest.fail("read after denial"))
    with pytest.raises(GatewayError, match="PERMISSION_DENIED") as err:
        search_learning(gateway, "实验")
    assert "PRIVATE" not in str(err.value)
    blocked = Gateway(gateway.config, None, capabilities=frozenset({"write"}))
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        search_learning(blocked, "", [], True)


@pytest.mark.parametrize("query,domains,limit", [
    ("", None, 3), (" ", None, 3), ("x" * 201, None, 3), ("x\nx", None, 3),
    (5, None, 3), ("x", ["memory"], 1), ("x", [], 1), ("x", [["wrong_answers"]], 1),
    ("x", "study", 1), ("x", ["study", "study"], 1), ("x", None, True),
    ("x", None, 0), ("x", None, 6),
])
def test_invalid_input_fails_before_any_lookup(query, domains, limit, monkeypatch):
    gateway = Gateway(AppConfig("0.1.0"), None)
    monkeypatch.setattr(gateway, "search_study", lambda *a, **k: pytest.fail("early read"))
    with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
        search_learning(gateway, query, domains, limit)


@pytest.mark.parametrize("field,value", [
    ("source_id", "study:C:/PRIVATE/data"), ("source_id", "study:../PRIVATE/data"),
    ("citation_key", "PRIVATE"), ("support_status", "confirmed"), ("truncated", 0),
])
def test_invalid_row_rejects_the_domain_instead_of_exporting_unsafe_fields(
        library, monkeypatch, field, value):
    gateway, *_ = library
    data = gateway.search_study("实验")
    data["results"][0][field] = value
    monkeypatch.setattr(gateway, "search_study", lambda *a, **k: data)
    packet = search_learning(gateway, "实验", ["study"])
    assert packet["status"] == "UNAVAILABLE"
    assert packet["domains"]["study"]["error_code"] == "BACKEND_BAD_OUTPUT"
    assert "PRIVATE" not in str(packet) and not packet["candidates"]


@pytest.mark.parametrize("bad_query", ["x\ud800", "x\x7f", "x\u0085"])
def test_non_serializable_or_control_queries_rejected_before_backend(bad_query, monkeypatch):
    gateway = Gateway(AppConfig("0.1.0"), None)
    monkeypatch.setattr(gateway, "search_study", lambda *a, **k: pytest.fail("early read"))
    with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
        search_learning(gateway, bad_query)


def test_explicit_domain_order_does_not_invent_global_ranking(library):
    gateway, *_ = library
    packet = search_learning(gateway, "实验", ["wrong_answers", "documents"], limit=1)
    assert [row["domain"] for row in packet["candidates"]] == ["wrong_answers", "documents"]
    assert set(packet["domains"]) == {"wrong_answers", "documents"}
    assert all("score" not in row for row in packet["candidates"])


def test_oversized_page_is_not_silently_sliced(library, monkeypatch):
    gateway, *_ = library
    page = gateway.search_documents("实验", limit=2)
    calls = []
    def oversized(query, limit):
        calls.append((query, limit))
        return page
    monkeypatch.setattr(gateway, "search_documents", oversized)
    packet = search_learning(gateway, " 实验 ", ["documents", "wrong_answers"], 1)
    assert packet["status"] == "PARTIAL"
    assert packet["domains"]["documents"]["error_code"] == "BACKEND_BAD_OUTPUT"
    assert [row["domain"] for row in packet["candidates"]] == ["wrong_answers"]
    assert calls == [("实验", 1)]


def test_document_and_wrong_answer_source_projection_rejects_private_paths(library, monkeypatch):
    gateway, *_ = library
    documents = gateway.search_documents("实验")
    documents["results"][1]["page_uri"] = "C:/PRIVATE/scan"
    problems = gateway.search_wrong_answers("实验")
    problems["results"][0]["source_uri"] = "file:///PRIVATE/scan.jpg"
    monkeypatch.setattr(gateway, "search_documents", lambda *a, **k: documents)
    monkeypatch.setattr(gateway, "search_wrong_answers", lambda *a, **k: problems)
    packet = search_learning(gateway, "实验")
    assert packet["status"] == "PARTIAL" and "PRIVATE" not in str(packet)
    assert [row["domain"] for row in packet["candidates"]] == ["study"]


def test_opaque_fields_are_not_forwarded_even_for_valid_rows(library, monkeypatch):
    gateway, *_ = library
    data = gateway.search_documents("实验")
    data["results"][0].update(snippet="见 C:/PRIVATE/note.png", raw="PRIVATE", metadata="PRIVATE")
    monkeypatch.setattr(gateway, "search_documents", lambda *a, **k: data)
    packet = search_learning(gateway, "实验", ["documents"])
    assert packet["status"] == "CANDIDATES"
    assert "PRIVATE" not in str(packet)
    assert packet["candidates"][0]["excerpt"].endswith("[local path redacted]")


def test_visible_match_distinguishes_preview_from_hidden_text(library):
    gateway, *_ = library
    visible = search_learning(gateway, " 实验 ")
    assert all(c["query_in_excerpt"] is True for c in visible["candidates"])
    hidden = search_learning(gateway, "旧答案", ["wrong_answers"])
    candidate, = hidden["candidates"]
    assert candidate["query_in_excerpt"] is False and "旧答案" not in str(candidate)

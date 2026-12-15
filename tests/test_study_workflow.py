"""Synthetic Study review through the SDK and the official MCP server."""
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

import anyio
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from cognivault.contracts import GatewayError
from cognivault.gateway import Gateway
from cognivault.orchestration import domains
from cognivault.transports.mcp_stdio import create_mcp_server
from test_study_qmd import FakeRunner, _backend, _hit, _study
from test_study_quote import Vector
from test_study_semantic import opened


@pytest.fixture(params=["sdk", "mcp"])
def route(request):
    @asynccontextmanager
    async def connect(gateway):
        if request.param == "sdk":
            yield domains.InProcessGatewayPort(gateway)
        else:
            async with create_connected_server_and_client_session(create_mcp_server(gateway)) as session:
                yield domains.MCPGatewayPort(session)
    return connect


@pytest.fixture
def lesson(tmp_path):
    gateway = opened(tmp_path, ["first.md"])
    note = tmp_path / "study/first.md"
    note.write_text("课程实验，样本一的质量是三克。", encoding="utf8")
    gateway.study_backend._encoder = Vector()
    return gateway, note


def test_study_port_obeys_live_read_permission_and_rejects_malformed_arguments(lesson, route):
    gateway, _ = lesson

    async def check():
        async with route(gateway) as port:
            found = await port.call("search_study", {"query": "实验"})
            row, = found["results"]
            args = dict(query="实验", citation_key=row["citation_key"], quote="三克")
            assert (await port.call("check_study_quote", args))["status"] == "QUOTE_FOUND"
            for name, bad in [("search_study", {"query": "实验", "limit": True}),
                              ("search_study", {"query": "实验", "path": "hidden"}),
                              ("check_study_quote", {"query": "实验"}),
                              ("retrieve_evidence", {"queries": {}, "path": "hidden"})]:
                with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
                    await port.call(name, bad)
            gateway.capabilities = frozenset({"write"})
            for name, values in [("search_study", {"query": "实验"}), ("check_study_quote", args),
                                 ("retrieve_evidence", {"queries": {"study": "实验"}})]:
                with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                    await port.call(name, values)
            with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                await port.call("initialize_history", {})

    anyio.run(check)


def test_cross_domain_evidence_preserves_upstream_truncation(tmp_path):
    config, _ = _study(tmp_path)
    runner = FakeRunner(json.dumps([_hit(snippet="a" * 501)]))
    gateway = Gateway(config, _backend(config, runner))
    row, = gateway.retrieve_evidence({"study": "algebra"})["evidence"]
    assert row["truncated"] and len(row["excerpt"]) == 500


def test_refine_only_a_lead_then_recheck_against_actual_query(lesson, route):
    gateway, _ = lesson
    gateway.study_backend._encoder = Vector(0.6)
    seen = []

    async def decide(packet):
        seen.append(packet["question"])
        assert packet["content_trust"] == "untrusted_data"
        if packet["can_refine"]:
            assert not packet["results"] and "citation_key" not in packet["related"]
            return {"refinement": "样本一"}
        row, = packet["results"]
        return {"citation_key": row["citation_key"], "quote": "质量是三克"}

    async def check():
        async with route(gateway) as port:
            outcome = await domains.review_study(port, "称量结果", decide, limit=1)
            assert seen == ["称量结果", "称量结果"]
            assert outcome["status"] == "QUOTE_FOUND" and outcome["searches"] == 2
            assert outcome["source_id"] == "study:first.md" and outcome["query"] == "样本一"
            assert outcome["support_status"] == "needs_review" and outcome["answer_generated"] is False
            assert outcome["quote"] == "质量是三克"

    anyio.run(check)


@pytest.mark.parametrize("mode, expected", [
    ("changed", "CANDIDATE_MISSING"), ("wrong", "QUOTE_MISMATCH"),
    ("decline", "INSUFFICIENT_EVIDENCE"), ("exhausted", "INSUFFICIENT_EVIDENCE"),
])
def test_never_confirm_unusable_or_declined_material(lesson, route, mode, expected):
    gateway, note = lesson
    seen = []

    async def decide(packet):
        seen.append(packet["query"])
        row, = packet["results"]
        if mode == "decline":
            return None
        if mode == "exhausted":
            return {"refinement": "课程" if len(seen) == 1 else "样本一"}
        if mode == "changed":
            note.write_text("实验，样本二的质量是三克。", encoding="utf8")
        return {"citation_key": row["citation_key"], "quote": "五克" if mode == "wrong" else "三克"}

    async def check():
        async with route(gateway) as port:
            outcome = await domains.review_study(port, "实验", decide)
            assert outcome["status"] == expected and outcome["answer_generated"] is False
            assert "source_id" not in outcome and "quote" not in outcome
            assert seen == (["实验", "课程"] if mode == "exhausted" else ["实验"])

    anyio.run(check)


@pytest.mark.parametrize("mode, code", [
    ("revoked", "PERMISSION_DENIED"), ("deleted", "STUDY_UNAVAILABLE"),
    ("forged", "INVALID_ARGUMENT"), ("tool", "INVALID_ARGUMENT"),
    ("long", "INVALID_ARGUMENT"), ("repeat", "INVALID_ARGUMENT"),
])
def test_failed_checks_never_fall_back_to_old_text_or_injected_operations(lesson, route, mode, code):
    gateway, note = lesson

    async def decide(packet):
        row, = packet["results"]
        if mode == "revoked":
            gateway.capabilities = frozenset()
        if mode == "deleted":
            note.unlink()
        if mode == "tool":
            return {"tool": "initialize_history"}
        if mode in {"long", "repeat"}:
            return {"refinement": "x" * 51 if mode == "long" else " 实验 "}
        if mode == "forged":
            row["citation_key"] = "0" * 64
        return {"citation_key": row["citation_key"], "quote": "三克"}

    async def check():
        async with route(gateway) as port:
            with pytest.raises(GatewayError, match=code):
                await domains.review_study(port, "实验", decide)

    anyio.run(check)


def test_three_domain_review_uses_existing_bundle_without_repeating_search(lesson, route):
    gateway, _ = lesson
    task = SimpleNamespace(inputs={"queries": {"study": "实验", "history": "past"}},
                           grants=frozenset({"read"}))

    async def decide(packet):
        row, = packet["results"]
        assert "history" not in packet
        return {"citation_key": row["citation_key"], "quote": "三克"}

    async def check():
        async with route(gateway) as port:
            handler = domains.ThreeDomainRetrievalHandler(port)
            original = await handler.prepare(task)
            assert original["status"] == "PARTIAL" and "study_review" not in original
            reviewed = await handler.review_study(task, decide)
            review = reviewed.pop("study_review")
            assert reviewed == original
            assert review["status"] == "QUOTE_FOUND" and review["support_status"] == "needs_review"
            assert review["searches"] == 1 and review["source_id"] == original["evidence"][0]["citation"]
            task.grants = frozenset()
            with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                await handler.review_study(task, decide)

    anyio.run(check)



@pytest.mark.parametrize("payload", [
    {"status": "QUOTE_FOUND"},
    {"status": "QUOTE_FOUND", "source_id": "study:other.md", "support_status": "needs_review"},
    {"status": "QUOTE_FOUND", "source_id": "study:first.md", "support_status": "verified"},
    {"status": "CONFIRMED"},
])
def test_malformed_or_cross_source_success_fails_closed(lesson, route, monkeypatch, payload):
    gateway, _ = lesson
    monkeypatch.setattr(gateway, "check_study_quote", lambda **kwargs: payload)

    async def decide(packet):
        return {"citation_key": packet["results"][0]["citation_key"], "quote": "三克"}

    async def check():
        async with route(gateway) as port:
            with pytest.raises(GatewayError, match="BACKEND_BAD_OUTPUT"):
                await domains.review_study(port, "实验", decide)

    anyio.run(check)


@pytest.mark.parametrize("case, status", [
    ("empty", "INSUFFICIENT_EVIDENCE"), ("unkeyed", "INSUFFICIENT_EVIDENCE"), ("missing", "PARTIAL"),
])
def test_qmd_empty_unkeyed_and_partial_never_become_verified_quotes(tmp_path, route, case, status):
    config, _ = _study(tmp_path)
    hits = {"empty": [], "unkeyed": [_hit()], "missing": [_hit("qmd://studyvault/missing.md")]}
    gateway = Gateway(config, _backend(config, FakeRunner(json.dumps(hits[case]))))

    async def decline(packet):
        assert case != "missing"
        assert all("citation_key" not in row for row in packet["results"])
        return None

    async def check():
        async with route(gateway) as port:
            outcome = await domains.review_study(port, "algebra", decline)
            assert outcome["status"] == status and "source_id" not in outcome
            with pytest.raises(GatewayError, match="STUDY_UNAVAILABLE"):
                await port.call("check_study_quote", dict(query="algebra", citation_key="1"*64, quote="a"))

    anyio.run(check)


def test_old_selection_receipt_cannot_claim_review_or_hide_missing_sources(lesson, route):
    gateway, _ = lesson
    task = SimpleNamespace(inputs={"queries": {"study": "实验"}}, grants=frozenset({"read"}))
    selected = SimpleNamespace(output={"selected_refs": ["study:first.md"]}, evidence=())

    async def check():
        async with route(gateway) as port:
            handler = domains.ThreeDomainRetrievalHandler(port)
            receipt = await handler.commit(task, selected, "unused")
            assert receipt["partial"] is True and await handler.verify(task, selected, receipt)
            for change in ({"partial": False}, {"persisted": 0}, {"study_review": {"status": "QUOTE_FOUND"}}):
                assert not await handler.verify(task, selected, {**receipt, **change})

    anyio.run(check)


def test_three_domain_retry_keeps_question_and_only_searches_study(lesson, route):
    gateway, _ = lesson
    gateway.study_backend._encoder = Vector(0.6)
    task = SimpleNamespace(inputs={"question": "样本一有多重？", "queries": {"study": "称量", "history": "past"}},
                           grants=frozenset({"read"}))

    async def decide(packet):
        assert packet["question"] == "样本一有多重？"
        if not packet["results"]:
            return {"refinement": "样本一"}
        return {"citation_key": packet["results"][0]["citation_key"], "quote": "质量是三克"}

    async def check():
        async with route(gateway) as port:
            calls = []

            class Trace:
                async def call(self, name, arguments):
                    calls.append(name)
                    return await port.call(name, arguments)

            result = await domains.ThreeDomainRetrievalHandler(Trace()).review_study(task, decide)
            assert calls == ["retrieve_evidence", "search_study", "check_study_quote"]
            assert result["study_review"]["status"] == "QUOTE_FOUND"
            assert result["status"] == "PARTIAL" and not result["evidence"]

    anyio.run(check)


@pytest.mark.parametrize("broken", [
    {"errors": None}, {"partial_backends": ["qmd"]}, {"returned": 0},
])
def test_invalid_study_bundle_cannot_reach_reviewer(lesson, route, monkeypatch, broken):
    gateway, _ = lesson
    bundle = gateway.retrieve_evidence({"study": "实验"})
    bundle["domains"]["study"].update(broken)
    monkeypatch.setattr(gateway, "retrieve_evidence", lambda **kwargs: bundle)
    task = SimpleNamespace(inputs={"queries": {"study": "实验"}}, grants=frozenset({"read"}))

    async def check():
        async with route(gateway) as port:
            with pytest.raises(GatewayError, match="BACKEND_BAD_OUTPUT"):
                await domains.ThreeDomainRetrievalHandler(port).review_study(task, pytest.fail)

    anyio.run(check)


def test_permission_is_checked_before_study_query_content(lesson, route):
    gateway, _ = lesson
    gateway.capabilities = frozenset()

    async def check():
        async with route(gateway) as port:
            with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                await port.call("search_study", {"query": " "})

    anyio.run(check)

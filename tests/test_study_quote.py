"""Only displayed primary results can be rechecked, through a fresh read."""
import anyio
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from cognivault.config import AppConfig
from cognivault.contracts import GatewayError
from cognivault.gateway import Gateway
from cognivault.transports.mcp_stdio import create_mcp_server
from test_study_semantic import opened


class Vector:
    def __init__(self, value=0.91):
        self.value = value

    def __matmul__(self, other):
        return self.value

    def encode(self, text):
        return self


@pytest.fixture
def study(tmp_path):
    gateway = opened(tmp_path, ["first.md"])
    note = tmp_path / "study/first.md"
    note.write_text("课程实验，样本一的质量是三克。", encoding="utf8")
    gateway.study_backend._encoder = Vector()
    return gateway, note


def test_quote_check_is_bound_to_query_source_and_current_public_excerpt(study):
    gateway, note = study
    query, quote = "实验", "质量是三克"
    row, = gateway.search_study(query)["results"]
    key = row["citation_key"]
    assert row["support_status"] == "needs_review"
    evidence, = gateway.retrieve_evidence({"study": query})["evidence"]
    assert evidence["citation_key"] == key and evidence["support_status"] == "needs_review"
    assert gateway.check_study_quote(query, key, quote) == {
        "status": "QUOTE_FOUND", "support_status": "needs_review", "source_id": "study:first.md"}
    assert gateway.check_study_quote(query, key, "质量是五克")["status"] == "QUOTE_MISMATCH"
    assert gateway.check_study_quote("课程", key, quote)["status"] == "CANDIDATE_MISSING"
    note.write_text("课程实验，样本二的质量是三克。", encoding="utf8")
    assert gateway.check_study_quote(query, key, quote)["status"] == "CANDIDATE_MISSING"
    key = gateway.search_study(query)["results"][0]["citation_key"]
    note.rename(note.with_name("second.md"))
    gateway.study_backend.sources = ("second.md",)
    assert gateway.check_study_quote(query, key, quote)["status"] == "CANDIDATE_MISSING"
    note.with_name("second.md").unlink()
    with pytest.raises(GatewayError, match="STUDY_UNAVAILABLE"):
        gateway.check_study_quote(query, key, quote)


def test_quote_check_rejects_leads_and_does_not_reveal_redacted_input(study):
    gateway, note = study
    note.write_text(r"资料 C:\secret\lesson.md", encoding="utf8")
    key = gateway.search_study("课程")["results"][0]["citation_key"]
    result = gateway.check_study_quote("课程", key, "secret")
    assert result["status"] == "QUOTE_MISMATCH" and "secret" not in str(result)
    assert gateway.check_study_quote("课程", key, "redacted")["status"] == "QUOTE_MISMATCH"
    gateway.study_backend._vectors.clear()
    gateway.study_backend._encoder = Vector(0.6)
    found = gateway.search_study("课程")
    assert "citation_key" not in found["related"]
    assert gateway.check_study_quote("课程", key, "资料")["status"] == "CANDIDATE_MISSING"


@pytest.mark.parametrize("key,quote", [("A" * 64, "text"), ("0" * 63, "text"), (1, "text"),
                                       ("a" * 64, None), ("a" * 64, "\0"), ("a" * 64, "  "),
                                       ("a" * 64, "x" * 501)])
def test_quote_check_invalid_input_precedes_access(study, key, quote):
    gateway, note = study
    note.unlink()
    with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
        gateway.check_study_quote("实验", key, quote)


def test_read_only_mcp_exposes_quote_check_only_for_semantic_study(study):
    gateway, _ = study

    async def check():
        empty = Gateway(AppConfig("0.9.1"), None)
        async with create_connected_server_and_client_session(create_mcp_server(empty)) as client:
            assert "check_study_quote" not in {tool.name for tool in (await client.list_tools()).tools}
        async with create_connected_server_and_client_session(create_mcp_server(gateway)) as client:
            tool, = [t for t in (await client.list_tools()).tools if t.name == "check_study_quote"]
            assert tool.annotations.readOnlyHint and not tool.inputSchema["additionalProperties"]
            result = await client.call_tool("search_study", {"query": "实验"})
            args = {"query": "实验", "quote": "样本一", "citation_key": result.structuredContent["results"][0]["citation_key"]}
            checked = await client.call_tool("check_study_quote", args)
            assert checked.structuredContent["status"] == "QUOTE_FOUND"
            gateway.capabilities = frozenset()
            denied = await client.call_tool("check_study_quote", args)
            assert denied.structuredContent["error"]["code"] == "PERMISSION_DENIED"
    anyio.run(check)

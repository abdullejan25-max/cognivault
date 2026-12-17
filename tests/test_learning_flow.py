"""End-to-end synthetic learning sessions and untrusted client boundaries."""
import json

import anyio
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from cognivault.adapters.memory import SQLiteMemoryStore
from cognivault.contracts import GatewayError
from cognivault.orchestration.ports import InProcessGatewayPort, MCPGatewayPort
from cognivault.transports.mcp_stdio import create_mcp_server
from test_wrong_answers import analysis, gateway_with_sources

DAY = "2025-02-22"


@pytest.fixture
def material(tmp_path):
    g, doc, _, _ = gateway_with_sources(tmp_path)
    g.memory_store = SQLiteMemoryStore(tmp_path / "memory.db")
    g.memory_store.initialize()
    source = g.register_wrong_answer_source(doc, "Add 1/2 and 1/3", "PRIVATE_ANSWER", 1)["source"]
    sid = source["source_id"]
    g.save_wrong_answer_analysis(sid, analysis(), [doc], [], "analysis01")
    return g, sid


def attempt(sid, **fields):
    return {"source_id": sid, "date": DAY, "outcome": "correct",
            "idempotency_key": "session1", "expected_version": 0, **fields}


def test_two_hosts_and_in_process_review(material):
    g, sid = material
    direct = InProcessGatewayPort(g)

    async def run():
        async with create_connected_server_and_client_session(create_mcp_server(g)) as client:
            port = MCPGatewayPort(client)
            opts = dict(query="1/2", domains=["wrong_answers", "documents"])
            found = await port.call("search_learning", opts)
            assert found == await direct.call("search_learning", opts)
            assert [r["domain"] for r in found["candidates"]] == ["wrong_answers", "documents"]
            assert found["candidates"][0]["source_id"] == sid and not found["answer_generated"]
            opts = dict(as_of=DAY, source_ids=[sid])
            plan = await port.call("plan_review", opts)
            assert plan == await direct.call("plan_review", opts)
            assert plan["queue"][0]["source_id"] == sid and plan["due_count"] == 1
            task = plan["next_task"]
            assert task["question_text"] == "Add 1/2 and 1/3" and task["expected_version"] == 0
            assert "PRIVATE_ANSWER" not in json.dumps(plan) and "sixths" not in json.dumps(plan)
            assert set(plan["handoff"]) == {"as_of", "source_ids", "limit"}
            assert plan["week"]["attempt_count"] == 0
            assert g.get_practice(sid)["version"] == 0
        async with create_connected_server_and_client_session(create_mcp_server(g)) as client:
            port = MCPGatewayPort(client)
            assert await port.call("plan_review", plan["handoff"]) == plan
            receipt = await port.call("record_practice", attempt(sid))
            assert receipt["version"] == 1
            assert (await direct.call("record_practice", attempt(sid)))["reused"]
            with pytest.raises(GatewayError, match="Gateway operation failed") as err:
                await port.call("record_practice", attempt(sid, idempotency_key="second-host"))
            assert err.value.code == "CONFLICT"
            read = await port.call("get_practice", {"source_id":sid})
            assert read["attempts"] == [receipt["attempt"]]
            refreshed = await direct.call("plan_review", plan["handoff"])
            assert refreshed["next_task"] is None and refreshed["week"]["attempt_count"] == 1
            assert refreshed["topics"][0]["topic"] == "fraction addition"
            assert refreshed["items"][0]["version"] == 1
            next_week = g.plan_review([sid], "2025-03-02")
            assert next_week["week"]["attempt_count"] == 0
            assert next_week["next_task"]["expected_version"] == 1
    anyio.run(run)


@pytest.mark.parametrize("capabilities", [{"read"}, {"write"}, set(), {"admin"}])
def test_practice_permissions_and_shapes(material, capabilities):
    g, sid = material
    g.capabilities = frozenset(capabilities)

    async def run():
        async with create_connected_server_and_client_session(create_mcp_server(g)) as client:
            tools = {t.name:t for t in (await client.list_tools()).tools}
            for name in ("plan_review","get_practice","search_learning"):
                assert (name in tools) == bool({"read","admin"} & capabilities)
                if name in tools:
                    assert tools[name].annotations.readOnlyHint
            assert ("record_practice" in tools) == ("admin" in capabilities)
            if "record_practice" in tools:
                assert not tools["record_practice"].annotations.readOnlyHint
            else:
                result = await client.call_tool("record_practice", attempt(sid))
                assert result.structuredContent["error"]["code"] == "PERMISSION_DENIED"
            for name, args in [
                ("search_learning", {"query":"x", "domains":None}),
                ("plan_review", {"as_of":DAY, "source_ids":[sid], "private":"PRIVATE"}),
                ("record_practice", attempt(sid, provenance=None)),
            ]:
                result = await client.call_tool(name, args)
                assert result.isError and "PRIVATE" not in str(result.structuredContent)
    anyio.run(run)


@pytest.mark.parametrize("args", [
    {"source_ids":[]}, {"source_ids":["x"]}, {"as_of":"2025-02-29"}, {"limit":False},
    {"as_of": "0001-01-01"}, {"limit":21}, {"as_of":None},
])
def test_reject_invalid_plan_before_any_reads(material, monkeypatch, args):
    g, sid = material
    monkeypatch.setattr(g, "get_practice", lambda *a, **kw: pytest.fail("unexpected read"))
    for opts in [args, {"source_ids":[sid, sid]}, {"source_ids": [sid]*21}]:
        with pytest.raises(GatewayError) as exc:
            g.plan_review(**{"source_ids":[sid],"as_of":DAY,**opts})
        assert exc.value.code == "INVALID_ARGUMENT"


def test_missing_configuration_and_no_read_fail_closed(material):
    g, sid = material
    g.memory_store = None
    with pytest.raises(GatewayError) as exc:
        g.plan_review([sid], DAY)
    assert exc.value.code == "STORAGE_UNAVAILABLE"
    g.capabilities = frozenset()
    for name, args in (("plan_review", ([sid], DAY)), ("search_learning", ("x",)),
                       ("get_practice", (sid,))):
        with pytest.raises(GatewayError) as exc:
            getattr(g, name)(*args)
        assert exc.value.code == "PERMISSION_DENIED"

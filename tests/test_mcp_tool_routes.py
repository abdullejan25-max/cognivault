"""Core MCP contracts with invented inputs and no external processes."""

from itertools import compress, product
import json

import anyio
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from cognivault.config import AppConfig
from cognivault.contracts import GatewayError
from cognivault.gateway import Gateway
from cognivault.transports.core_tools import core_tools
from cognivault.transports.mcp_stdio import create_mcp_server
from test_study_qmd import FakeRunner, _backend, _hit, _study


def _gateway():
    return Gateway(AppConfig("0.1.0"), None, qmd_discoverable=lambda: False)


def test_core_routes_reject_invalid_shapes_before_accessing_unconfigured_backends():
    gateway = _gateway()
    routes = core_tools(gateway)
    for name, arguments in (
        ("search_study", {"query": "topic", "limit": True}),
        ("study_search_diagnostics", {"query": "topic", "path": "hidden"}),
        ("search_history", {"query": "topic", "offset": 1001}),
        ("search_legacy_sources", {"query": "topic", "source_id": None}),
        ("search_documents", {"query": "topic", "source_ids": None}),
        ("search_documents", {"query": "topic", "page_range": None}),
        ("search_wrong_answers", {"limit": 1}),
        ("fetch_history_item", {"item_id": "invalid"}),
        ("projection_snapshot", {"domain": "history", "operation": "begin", "cursor": True}),
        ("register_asset", {"media_type": "image/png", "relative_path": "hidden.png"}),
        ("ingest_document_file", {"relative_path": "example.pdf", "title": None}),
        ("update_wrong_answer_analysis", {
            "source_id": "id", "analysis": {}, "source_refs": [], "study_relations": [],
            "idempotency_key": "synthetic",
        }),
    ):
        with pytest.raises(GatewayError) as error:
            routes[name].call(gateway, arguments)
        assert error.value.code == "INVALID_ARGUMENT", name


def test_search_visibility_and_gateway_authorization_follow_live_capabilities():
    gateway = _gateway()
    capabilities = ("read", "write", "ingest", "projection", "admin")
    names = [
        "study_search_diagnostics", "search_study", "search_legacy_sources",
        "search_history", "search_documents", "search_wrong_answers",
    ]

    async def check():
        async with create_connected_server_and_client_session(create_mcp_server(gateway)) as client:
            for enabled in product((False, True), repeat=len(capabilities)):
                gateway.capabilities = frozenset(compress(capabilities, enabled))
                tools = (await client.list_tools()).tools
                visible = [tool.name for tool in tools if tool.name in names]
                if gateway.capabilities & {"read", "admin"}:
                    assert visible == names
                else:
                    assert visible == []
                    for name in names:
                        result = await client.call_tool(name, {"query": "topic"})
                        assert result.structuredContent["error"]["code"] == "PERMISSION_DENIED", name

    anyio.run(check)


def test_study_search_and_diagnostics_send_distinct_defaults_and_allow_override(tmp_path):
    config, _ = _study(tmp_path)
    runner = FakeRunner(json.dumps([_hit()]))
    gateway = Gateway(config, _backend(config, runner))

    async def check():
        async with create_connected_server_and_client_session(create_mcp_server(gateway)) as client:
            for name, options, limit, field in (
                ("search_study", {}, "5", "results"),
                ("study_search_diagnostics", {}, "1", "hits"),
                ("study_search_diagnostics", {"limit": 2}, "2", "hits"),
            ):
                response = await client.call_tool(name, {"query": "algebra", **options})
                assert response.structuredContent["ok"] is True
                assert len(response.structuredContent[field]) == 1
                argv, _ = runner.calls[-1]
                assert argv[argv.index("-n") + 1] == limit

    anyio.run(check)

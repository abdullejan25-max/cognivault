"""Isolated user-install and stdio permission regressions."""
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import anyio
import pytest
from jsonschema import validate
from mcp.shared.memory import create_connected_server_and_client_session

from cognivault.runtime import load_gateway_from_config
from cognivault.transports.mcp_stdio import create_mcp_server

ROOT = Path(__file__).resolve().parents[1]


def profile(path, permissions):
    path.write_text(
        '[gateway]\nversion="0.1.0"\n[study]\nbackend="not_configured"\n'
        '[history]\nbackend="not_configured"\n[assets]\nbackend="not_configured"\n'
        '[permissions]\ncapabilities=' + json.dumps(permissions) + '\n', encoding="utf8")
    return path


def test_reader_ceiling_blocks_admin_and_write_without_changing_profile(tmp_path):
    config = profile(tmp_path / "profile.toml", ["read", "admin", "write", "ingest", "projection"])
    reader = load_gateway_from_config(config, read_only=True)
    assert reader.capabilities == {"read"}
    from cognivault.contracts import GatewayError
    with pytest.raises(GatewayError) as exc:
        reader.register_asset("image/png", "ignored")
    assert exc.value.code == "PERMISSION_DENIED"
    assert "admin" in load_gateway_from_config(config).capabilities
    no_read = profile(tmp_path / "none.toml", ["write"])
    with pytest.raises(ValueError):
        load_gateway_from_config(no_read, read_only=True)


def test_health_distinguishes_stale_config_version_from_installed_build(tmp_path):
    gateway = load_gateway_from_config(profile(tmp_path / "old.toml", ["read"]))
    health = gateway.health_report()
    assert health["gateway_version"] == "0.1.0"
    assert health["runtime"]["package_version"] == version("cognivault")


def test_search_schemas_allow_large_offsets_but_keep_bounded_pages(tmp_path):
    server = create_mcp_server(load_gateway_from_config(profile(tmp_path / "blank.toml", ["read"])))

    async def verify():
        async with create_connected_server_and_client_session(server) as client:
            tools = {tool.name: tool.inputSchema for tool in (await client.list_tools()).tools}
            from jsonschema import ValidationError
            for name in ("search_documents", "search_wrong_answers"):
                validate({"query": "test", "limit": 1, "offset": 2048}, tools[name])
                for bad in ({"offset": 100001}, {"limit": 21}):
                    with pytest.raises(ValidationError):
                        validate({"query": "test", **bad}, tools[name])
    anyio.run(verify)

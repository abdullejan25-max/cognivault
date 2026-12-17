"""Isolated native Codex checks. No account, trust override, persisted thread or model turn."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import tomllib
from uuid import uuid4

import pytest


_NOTE = "全等三角形判定方法有边边边、边角边、角边角等。"


@pytest.mark.parametrize("fault", [None, "partial", "stale", "wrong_id", "lead", "wrong_backend", "error",
                                  "missing_key", "wrong_quote", "wrong_quote_id", "overclaim"])
def test_shared_readback_requires_the_current_primary_note(fault):
    calls = []
    source_id = "study:shared.md"

    async def call(tool, arguments):
        calls.append(tool)
        if tool == "health_report":
            return False, {"ok": True, "study": {"configured": True, "root_exists": True, "readable": True},
                           "history": {"backend": "not_configured"}, "memory": {"configured": False},
                           "runtime": {"package_version": "0.9.1", "startup_source_sha256": "a" * 64,
                                       "instance_id": "1" * 32}}
        if tool == "check_study_quote":
            assert arguments == {"query": "怎样判断两个三角形完全一样？", "citation_key": "example",
                                 "quote": "边边边、边角边、角边角"}
            return False, {"ok": True, "status": "NOT_FOUND" if fault == "wrong_quote" else "QUOTE_FOUND",
                           "source_id": "study:other.md" if fault == "wrong_quote_id" else source_id,
                           "support_status": "supported" if fault == "overclaim" else "needs_review"}
        assert tool == "search_study" and arguments == {"query": "怎样判断两个三角形完全一样？", "limit": 1}
        hit = {"source_id": "study:other.md" if fault == "wrong_id" else source_id,
               "citation_key": "" if fault == "missing_key" else "example",
               "support_status": "needs_review", "snippet": "旧内容" if fault == "stale" else _NOTE}
        return fault == "error", {"ok": True, "backend": "qmd" if fault == "wrong_backend" else "local-bge",
                                  "partial": fault == "partial", "results": [] if fault == "lead" else [hit],
                                  "related": hit if fault == "lead" else None}

    if fault:
        with pytest.raises(ValueError):
            asyncio.run(_checked_calls(call, "0.9.1", "a" * 64, _study_health, source_id))
    else:
        assert asyncio.run(_checked_calls(call, "0.9.1", "a" * 64, _study_health, source_id)) == "1" * 32
        assert calls == ["health_report", "search_study", "check_study_quote", "health_report"]


@pytest.mark.parametrize("fault", [
    None, "persistent", "wrong_sandbox", "writable", "tool_error", "stale", "restarted",
])
def test_ephemeral_probe_rejects_invalid_readback(tmp_path, monkeypatch, fault):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from verify_user_hosts import blank_health

    calls = []
    names = ["health_report", "search_documents", "search_study"]

    async def send(method, params, request_id):
        calls.append(method)
        if method == "thread/start":
            assert params == {"ephemeral": True, "cwd": str(tmp_path), "sandbox": "read-only"}
            return {"sandbox": {"type": "workspaceWrite" if fault == "wrong_sandbox" else "readOnly"},
                    "thread": {"id": "temporary", "ephemeral": fault != "persistent",
                               "turns": [], "cwd": str(tmp_path)}}
        assert params["threadId"] == "temporary"
        if method == "mcpServerStatus/list":
            tools = {n: {"annotations": {"readOnlyHint": fault != "writable"}} for n in names}
            return {"data": [{"name": "cognivault", "tools": tools}]}
        assert method == "mcpServer/tool/call"
        assert params == {"threadId": "temporary", "server": "cognivault",
                          "tool": "health_report", "arguments": {}}
        changed = fault == "restarted" and calls.count(method) > 1
        runtime = {"instance_id": ("2" if changed else "1") * 32, "package_version": "0.9.1",
                   "startup_source_sha256": ("b" if fault == "stale" else "a") * 64}
        return {"isError": fault == "tool_error", "structuredContent": {
            "ok": True, "runtime": runtime, "study": {"configured": False},
            "memory": {"configured": False}, "history": {"backend": "not_configured"}}}

    if fault:
        with pytest.raises(ValueError):
            asyncio.run(_ephemeral_probe(send, tmp_path, "0.9.1", "a" * 64, blank_health))
        if fault in {"writable", "persistent", "wrong_sandbox"}:
            assert "mcpServer/tool/call" not in calls
    else:
        tools, instance = asyncio.run(_ephemeral_probe(send, tmp_path, "0.9.1", "a" * 64, blank_health))
        assert tools == sorted(names) and instance == "1" * 32
        assert calls == ["thread/start", "mcpServerStatus/list", "mcpServer/tool/call", "mcpServer/tool/call"]


async def _tool_names(send, request_id, **scope):
    result = await send("mcpServerStatus/list", {"serverName": "cognivault", **scope}, request_id)
    servers = [s for s in result["data"] if s["name"] == "cognivault"]
    if len(servers) != 1 or result.get("nextCursor"):
        raise ValueError("Incomplete CogniVault discovery")
    tools = servers[0]["tools"]
    if (not {"health_report", "search_study", "search_documents"} <= tools.keys()
            or {"create_memory", "initialize_history", "projection_snapshot"} & tools.keys()
            or any((t.get("annotations") or {}).get("readOnlyHint") is not True for t in tools.values())):
        raise ValueError("Unexpected read-only tool list")
    return sorted(tools)


def _study_health(health, version):
    return (health and health.get("ok") is True
            and health.get("study") == {"configured": True, "root_exists": True, "readable": True}
            and health.get("history", {}).get("backend") == "not_configured"
            and health.get("memory", {}).get("configured") is False
            and health.get("runtime", {}).get("package_version") == version)


async def _checked_calls(call, version, expected, valid_health, source_id=None):
    instances = set()
    for attempt in range(2):
        failed, health = await call("health_report", {})
        if failed or not valid_health(health, version):
            raise ValueError("Unexpected health report")
        runtime = health["runtime"]
        if (runtime["startup_source_sha256"] != expected
                or not re.fullmatch("[0-9a-f]{32}", runtime.get("instance_id") or "")):
            raise ValueError("Unexpected installed source or instance ID")
        instances.add(runtime["instance_id"])
        if source_id is not None and attempt == 0:
            query = "怎样判断两个三角形完全一样？"
            failed, search = await call("search_study", {"query": query, "limit": 1})
            if (failed or not search or search.get("ok") is not True or search.get("backend") != "local-bge"
                    or search.get("partial") is not False or len(search.get("results", [])) != 1):
                raise ValueError("Expected one complete semantic result")
            hit = search["results"][0]
            if (hit.get("source_id") != source_id or hit.get("snippet") != _NOTE
                    or not hit.get("citation_key") or hit.get("support_status") != "needs_review"):
                raise ValueError("Expected the current synthetic note and citation key")
            failed, check = await call("check_study_quote", {
                "query": query, "citation_key": hit["citation_key"], "quote": "边边边、边角边、角边角"})
            if (failed or not check or check.get("ok") is not True or check.get("status") != "QUOTE_FOUND"
                    or check.get("source_id") != source_id or check.get("support_status") != "needs_review"):
                raise ValueError("Expected a matched quotation pending support review")
    if len(instances) != 1:
        raise ValueError("Gateway changed within one session")
    return instances.pop()


async def _ephemeral_probe(send, cwd, version, expected, valid_health, source_id=None):
    result = await send("thread/start", {"ephemeral": True, "cwd": str(cwd), "sandbox": "read-only"}, 2)
    thread = result["thread"]
    if (result["sandbox"]["type"] != "readOnly" or thread.get("ephemeral") is not True
            or thread["turns"] or not thread["id"]
            or Path(thread["cwd"]).resolve() != cwd.resolve()):
        raise ValueError("Expected a fresh ephemeral thread in the isolated directory")
    names = await _tool_names(send, 3, threadId=thread["id"])
    if source_id is not None and "check_study_quote" not in names:
        raise ValueError("Semantic citation tool not discovered")
    ids = iter(range(4, 8))

    async def call(tool, arguments):
        result = await send("mcpServer/tool/call", {"threadId": thread["id"], "server": "cognivault",
                                                   "tool": tool, "arguments": arguments}, next(ids))
        return result.get("isError"), result.get("structuredContent")

    return names, await _checked_calls(call, version, expected, valid_health, source_id)


async def _discover(codex, cwd, env, *, health=None, probe=None):
    process = await asyncio.create_subprocess_exec(
        codex, "app-server", cwd=cwd, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=2 * 1024 * 1024)

    async def send(method, params, request_id=None):
        message = {"method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()
        if request_id is not None:
            while line := await process.stdout.readline():
                reply = json.loads(line)
                if "method" in reply and "id" in reply:
                    raise RuntimeError("Unexpected server request")
                if reply.get("id") == request_id:
                    if "error" in reply:
                        raise RuntimeError(f"{method} failed (code {reply['error'].get('code')})")
                    return reply["result"]
            raise RuntimeError("Codex exited before responding")

    try:
        async with asyncio.timeout(120):
            await send("initialize", {"clientInfo": {"name": "cv_acceptance", "version": "1.0"}}, 1)
            await send("initialized", {})
            if probe is not None:
                return await probe(send)
            if health is not None:
                return await _ephemeral_probe(send, cwd, *health)
            return await _tool_names(send, 2)
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await process.wait()


async def _sdk_study(entry, cwd, env, health, names):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=cwd, env=env)
    async with asyncio.timeout(120), stdio_client(params) as streams, ClientSession(*streams) as client:
        info = await client.initialize()
        listing = await client.list_tools()
        assert info.serverInfo.name == "cognivault" and not listing.nextCursor
        assert sorted(t.name for t in listing.tools) == names
        assert all(t.annotations and t.annotations.readOnlyHint is True for t in listing.tools)
        workflows = Path(__file__).resolve().parents[1] / "src/cognivault/workflows"
        for name in ("personal_answer", "wrong_answer"):
            resource = await client.read_resource("study-workflow://" + name.replace("_", "-"))
            content, = resource.contents
            assert content.text == (workflows / f"{name}.md").read_text(encoding="utf8")

        async def call(tool, arguments):
            result = await client.call_tool(tool, arguments)
            return result.isError, result.structuredContent

        return await _checked_calls(call, *health)


def _setup_study(home, model):
    # prepare() already required an empty, newly generated read-only profile.
    profile = home / "profile.toml"
    original = profile.read_text(encoding="utf8")
    directory = home / "合成 study"
    directory.mkdir()
    # Keep the encoder inputs deterministic. The random filename detects stale profiles.
    filename = f"shared-{uuid4().hex}.md"
    (directory / filename).write_text(_NOTE, encoding="utf8")
    (directory / "other.md").write_text("生物体主要由细胞构成。", encoding="utf8")
    study = (f'[study]\nbackend = "semantic"\nroot = {json.dumps(directory.as_posix())}\n'
             f'model_dir = {json.dumps(model.as_posix())}\nsources = ["{filename}", "other.md"]')
    blank = '[study]\nbackend = "not_configured"'
    assert original.count(blank) == 1
    profile.write_text(original.replace(blank, study), encoding="utf8")
    return "study:" + filename


def _run_pair(tmp_path, monkeypatch, mode):
    runtime = os.environ.get("CV_HOST_TEST_PYTHON")
    flag = {"discover": "CV_CODEX_DISCOVERY", "health": "CV_CODEX_NATIVE_HEALTH",
            "study": "CV_CODEX_NATIVE_STUDY"}[mode]
    if not runtime or os.environ.get(flag) != "1":
        pytest.skip(f"Needs explicit {flag} and CV_HOST_TEST_PYTHON")
    codex = shutil.which("codex")
    assert codex and Path(runtime).is_absolute() and Path(runtime).is_file()
    repo = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(repo / "scripts"))
    from verify_user_hosts import blank_health, prepare, source_fingerprint

    version = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    home = tmp_path / "home"
    env, entries = prepare(home, Path(runtime), version)
    health = None
    if mode != "discover":
        fingerprint = source_fingerprint(repo / "src/cognivault")
        assert fingerprint
        health = (version, fingerprint, blank_health)
        if mode == "study":
            model = Path(os.environ["CV_BGE_MODEL_DIR"])
            assert model.is_absolute() and model.is_dir()
            health = (version, fingerprint, _study_health, _setup_study(home, model))
    checks = []
    for folder in ("first", "second 中文"):
        cwd = tmp_path / folder
        cwd.mkdir()
        checks.append(asyncio.run(_discover(codex, cwd, env, health=health)))
    if health:
        print(f"Codex ephemeral health: package={version}, source={fingerprint}")
    if mode == "study":
        seen = {check[1] for check in checks}
        for host in ("hermes", "workbuddy"):
            cwd = tmp_path / host
            cwd.mkdir()
            instance = asyncio.run(_sdk_study(entries[host], cwd, env, health, checks[0][0]))
            assert instance not in seen
            seen.add(instance)
            print(f"{host} launcher via MCP SDK: matched note and quote")
    return checks


def test_two_codex_processes_discover_the_same_read_only_tools(tmp_path, monkeypatch):
    names = _run_pair(tmp_path, monkeypatch, "discover")
    assert names[0] == names[1]
    print(f"Codex app-server: {len(names[0])} read-only tools in each of two directories")


def test_ephemeral_codex_processes_call_health_after_restart(tmp_path, monkeypatch):
    (names, first), (again, second) = _run_pair(tmp_path, monkeypatch, "health")
    assert names == again
    assert first != second
    print(f"Codex app-server: {len(names)} read-only tools, two stable health calls per instance, "
          f"instance IDs {first} and {second}")


def test_shared_study_after_restart_and_via_two_sdk_launchers(tmp_path, monkeypatch):
    (names, first), (again, second) = _run_pair(tmp_path, monkeypatch, "study")
    assert names == again and first != second
    print(f"Codex app-server: {len(names)} read-only tools, matched note and quote across two processes")

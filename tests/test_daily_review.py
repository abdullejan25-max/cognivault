"""Two real stdio sessions on a private synthetic profile, plus failed readbacks."""
import json
import os
from pathlib import Path
import sys

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from cognivault.contracts import GatewayError
from cognivault.orchestration.daily_review import review_from_query, save_and_refresh
from cognivault.orchestration.ports import MCPGatewayPort, InProcessGatewayPort
from test_learning_flow import DAY, material


def _test_profile(tmp_path, *, read_only):
    capabilities = '["read"]' if read_only else '["read","write"]'
    return (
        '[gateway]\nversion="0.8.0"\n[study]\nbackend="not_configured"\n'
        '[history]\nbackend="not_configured"\n[assets]\nbackend="sqlite"\n'
        f'root={json.dumps((tmp_path/"assets").as_posix())}\n'
        f'database={json.dumps((tmp_path/"private.db").as_posix())}\n'
        f'[memory]\nbackend="sqlite"\ndatabase={json.dumps((tmp_path/"memory.db").as_posix())}\n'
        f'[permissions]\ncapabilities={capabilities}\n')


def test_client_handoff_survives_independent_processes(tmp_path, material):
    _, sid = material
    profile = tmp_path/"study.toml"
    profile.write_text(_test_profile(tmp_path, read_only=False), encoding="utf8")

    async def invoke(operation, read_only):
        installed = os.getenv("CV_REVIEW_INSTALLED_PYTHON")
        src = Path(__file__).resolve().parents[1]/"src"
        params = StdioServerParameters(command=installed or sys.executable,
            args=["-I" if installed else "-P", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio",
                  "--config", str(profile), *(["--read-only"] if read_only else [])],
            cwd=tmp_path, env={} if installed else {"PYTHONPATH":str(src)})
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert {"plan_review", "get_practice", "search_learning"} <= tools
            assert ("record_practice" in tools) is not read_only
            return await operation(MCPGatewayPort(session))

    async def open_task(port):
        found = await review_from_query(port, "1/2", DAY)
        assert found["status"] == "READY" and found["plan"]["next_task"]["source_id"] == sid
        assert "PRIVATE_ANSWER" not in json.dumps(found)
        return found["plan"]

    async def main():
        first = await invoke(open_task, True)
        async def save(port):
            assert await port.call("plan_review", first["handoff"]) == first
            result = await save_and_refresh(port, first, outcome="assisted",
                                            idempotency_key="retry-01", confirmed=True)
            assert result["status"] == "RECORDED" and not result["receipt"]["reused"]
            assert result["plan"]["due_count"] == 0
            return result["plan"]
        refreshed = await invoke(save, False)
        async def verify(port):
            assert await port.call("plan_review", first["handoff"]) == refreshed
            assert refreshed["week"]["by_outcome"]["assisted"] == 1
            with pytest.raises(GatewayError, match="CONFLICT"):
                await save_and_refresh(port, first, outcome="correct",
                                       idempotency_key="stale", confirmed=True)
            tomorrow = await port.call("plan_review", {**first["handoff"], "as_of": "2025-02-23"})
            with pytest.raises(GatewayError) as denied:
                await save_and_refresh(port, tomorrow, outcome="correct",
                                       idempotency_key="retry-02", confirmed=True)
            assert denied.value.code == "PERMISSION_DENIED"
            assert (await port.call("get_practice", {"source_id": sid}))["version"] == 1
        await invoke(verify, True)
    anyio.run(main)


def test_automation_never_writes_from_search_results_or_untrusted_handoff(material):
    g, sid = material
    port = InProcessGatewayPort(g)
    async def main():
        assert (await review_from_query(port, "never-seen", DAY))["status"] == "NO_EVIDENCE"
        plan = (await review_from_query(port, "1/2", DAY))["plan"]
        for confirm in (False, 1, "yes", None):
            with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                await save_and_refresh(port, plan, outcome="correct", idempotency_key="once", confirmed=confirm)
        for bad in ({**plan["handoff"], "write": True}, {**plan["handoff"], "source_ids": []}):
            with pytest.raises(GatewayError):
                await save_and_refresh(port, {**plan, "handoff":bad}, outcome="correct",
                                       idempotency_key="once", confirmed=True)
        assert g.get_practice(sid)["version"] == 0
    anyio.run(main)


@pytest.mark.parametrize("failure", ["unavailable", "wrong", "refresh"])
def test_write_receipt_survives_readback_or_refresh_failure(material, failure):
    g, sid = material
    actual = InProcessGatewayPort(g)
    plan = g.plan_review([sid], DAY)
    class Port:
        writes = 0
        async def call(self, name, args):
            if name == "record_practice":
                self.writes += 1
            if self.writes and ((name == "get_practice" and failure == "unavailable") or
                                (name == "plan_review" and failure == "refresh")):
                raise GatewayError("STORAGE_UNAVAILABLE", "PRIVATE")
            result = await actual.call(name, args)
            if self.writes and failure == "wrong" and name == "get_practice":
                result["attempts"][0]["outcome"] = "assisted"
            return result
    port = Port()
    async def main():
        result = await save_and_refresh(port, plan, outcome="correct", idempotency_key="once", confirmed=True)
        assert result["status"] == ("REFRESH_PENDING" if failure == "refresh" else "READBACK_PENDING")
        assert "PRIVATE" not in json.dumps(result)
        assert result["receipt"]["version"] == 1 and port.writes == 1
        assert g.get_practice(sid)["version"] == 1
    anyio.run(main)


def test_skipping_the_only_task_stops_auto_selection_for_the_day(material):
    g, sid = material
    port = InProcessGatewayPort(g)

    async def run():
        first = await review_from_query(port, "1/2", DAY)
        result = await save_and_refresh(port, first["plan"], outcome="skipped",
                                        idempotency_key="skip-first", confirmed=True)
        assert result["status"] == "RECORDED"
        assert result["plan"]["due_count"] == 1 and result["plan"]["next_task"] is None
        assert (await review_from_query(port, "1/2", DAY))["status"] == "PAUSED"
        assert (await review_from_query(port, "1/2", "2025-02-23"))["status"] == "READY"
        assert g.get_practice(sid)["version"] == 1

    anyio.run(run)


def test_displayed_day_and_selected_source_must_match_the_handoff(material):
    g, sid = material
    plan = g.plan_review([sid], DAY)
    port = InProcessGatewayPort(g)

    async def run():
        changed = {**plan, "handoff": {**plan["handoff"], "as_of": "2025-02-01"}}
        with pytest.raises(GatewayError, match="CONFLICT"):
            await save_and_refresh(port, changed, outcome="correct", idempotency_key="moved", confirmed=True)
        assert g.get_practice(sid)["version"] == 0

    anyio.run(run)


def test_lost_receipt_can_be_reconciled_by_read_only_client_without_retrying_write(material):
    g, sid = material
    plan = g.plan_review([sid], DAY)
    g.record_practice(sid, DAY, "correct", "lost", 0)
    g.capabilities = frozenset({"read"})
    port = InProcessGatewayPort(g)

    async def run():
        saved = await save_and_refresh(port, plan, outcome="correct", idempotency_key="lost", confirmed=True)
        assert saved["status"] == "ALREADY_RECORDED" and saved["receipt"] is None
        assert saved["attempt"] == g.get_practice(sid)["attempts"][0]
        for outcome, key in (("incorrect", "lost"), ("correct", "another")):
            with pytest.raises(GatewayError, match="CONFLICT"):
                await save_and_refresh(port, plan, outcome=outcome, idempotency_key=key, confirmed=True)
        assert g.get_practice(sid)["version"] == 1

    anyio.run(run)


@pytest.mark.skipif(os.getenv("CV_LIVE_REVIEW") != "1", reason="Opt in to a synthetic DSH to Codex task")
def test_installed_dsh_to_codex_handoff(tmp_path, monkeypatch, material):
    """Read-only native clients share a synthetic question. Only the test writer may save."""
    import asyncio
    import shutil
    import tomllib

    from test_codex_native_discovery import _discover, _tool_names
    repo = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(repo / "scripts"))
    from dsh_probe import run_headless
    from verify_user_hosts import prepare

    writer, sid = material
    version = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    runtime = Path(os.environ["CV_HOST_TEST_PYTHON"])
    assert runtime.is_absolute() and runtime.is_file()
    codex = shutil.which("codex")
    assert codex
    home = tmp_path / "client"
    env, _ = prepare(home, runtime, version)
    config = _test_profile(tmp_path, read_only=True)
    (home / "profile.toml").write_text(config, encoding="utf8")
    probe = tmp_path / "probe"
    probe.mkdir()
    profile = probe / "profile.toml"
    profile.write_text(config, encoding="utf8")
    events = run_headless(Path(os.environ["CV_DSH_TEST_INSTALLATION"]),
                          Path(os.environ["CV_DSH_TEST_CREDENTIAL"]), runtime, profile, probe,
                          f"只使用 cognivault 只读工具。先用 search_learning 在 wrong_answers 搜索 1/2，"
                          f"再把命中的一道题交给 plan_review，日期 {DAY}，limit 为 1。"
                          "只显示下一题题干，不提供答案，不调用其他工具。")
    calls = {e["callId"]: e for e in events if e["type"] == "tool_call"}
    results = {e["callId"]: e for e in events if e["type"] == "tool_result"}
    assert calls.keys() == results.keys() and "PRIVATE_ANSWER" not in json.dumps(events)
    found = False
    handoff = None
    for key, call in calls.items():
        assert results[key]["status"] == "completed"
        if call["tool"] in {"list_mcp_resources", "read_mcp_resource"}:
            continue
        data = json.loads(results[key]["result"])
        assert data["ok"] is True
        if call["tool"] == "mcp__cognivault__search_learning":
            assert call["input"]["domains"] == ["wrong_answers"]
            found = data["candidates"][0]["source_id"] == sid
        else:
            assert found and call["tool"] == "mcp__cognivault__plan_review"
            assert data["next_task"]["source_id"] == sid and data["next_task"]["expected_version"] == 0
            handoff = data["handoff"]
    assert handoff == {"source_ids": [sid], "as_of": DAY, "limit": 1}
    assert "1/2" in events[-1]["text"] and "1/3" in events[-1]["text"]
    assert writer.get_practice(sid)["version"] == 0
    writer.record_practice(sid, DAY, "assisted", "handoff", 0)
    cwd = tmp_path / "codex-work"
    cwd.mkdir()

    async def resume(send):
        thread = await send("thread/start", {"ephemeral": True, "cwd": str(cwd), "sandbox": "read-only"}, 2)
        assert thread["sandbox"]["type"] == "readOnly" and thread["thread"]["ephemeral"]
        tid = thread["thread"]["id"]
        names = await _tool_names(send, 3, threadId=tid)
        assert "plan_review" in names and "record_practice" not in names
        result = await send("mcpServer/tool/call", {"threadId": tid, "server": "cognivault",
                                                    "tool": "plan_review", "arguments": handoff}, 4)
        assert not result.get("isError")
        return result["structuredContent"]

    current = asyncio.run(_discover(codex, cwd, env, probe=resume))
    assert current == {"ok": True, **writer.plan_review(**handoff)}
    assert current["next_task"] is None and current["week"]["by_outcome"]["assisted"] == 1


@pytest.mark.parametrize("query", ["denominator", "PRIVATE_ANSWER"])
def test_matches_outside_question_need_selection_before_scheduling(material, monkeypatch, query):
    g, sid = material
    monkeypatch.setattr(g, "plan_review", lambda *a, **kw: pytest.fail("question not selected"))

    async def run():
        pending = await review_from_query(InProcessGatewayPort(g), query, DAY)
        assert pending["status"] == "SELECTION_REQUIRED" and pending["plan"] is None
        assert pending["candidates"][0]["source_id"] == sid
        assert pending["candidates"][0]["query_in_excerpt"] is False
        assert query not in json.dumps(pending)
        assert g.get_practice(sid)["version"] == 0

    anyio.run(run)

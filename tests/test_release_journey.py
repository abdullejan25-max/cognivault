"""Opt-in artifact checks. All service state belongs to one synthetic tmp_path."""
import base64
from hashlib import sha256
import json
from contextlib import asynccontextmanager
import os
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest


DAY = "2026-01-12"
QUESTION = "Compute 1/2 + 1/3"
ORIGINAL = QUESTION + "\nStudent: 2/5"


def setup_profile(root):
    for folder in ("assets", "inbox", "recovery", "first", "第二个 目录"):
        (root / folder).mkdir(mode=0o700)
    path = root.as_posix()
    profile = root / "synthetic.toml"
    profile.write_text(f'''[gateway]
version="0.14.0"
[study]
backend="not_configured"
[history]
backend="sqlite"
database="{path}/history.db"
migration_inbox="{path}/inbox"
[assets]
backend="sqlite"
database="{path}/documents.db"
root="{path}/assets"
[memory]
backend="sqlite"
database="{path}/memory.db"
[recovery]
root="{path}/recovery"
include_study=false
[permissions]
capabilities=["read","write","admin","ingest"]
''', encoding="utf8")
    return profile


@asynccontextmanager
async def connect(exe, profile, version, *, reader=False):
    args = ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio", "--config", str(profile)]
    if reader:
        args.append("--read-only")
    params = StdioServerParameters(command=str(exe), args=args,
                                   cwd=profile.parent / ("第二个 目录" if reader else "first"))
    with anyio.fail_after(120):
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            assert (await client.initialize()).serverInfo.version == version
            assert (await client.read_resource("study-workflow://wrong-answer")).contents
            assert (await call(client, "health_report"))["runtime"]["package_version"] == version
            yield client


async def call(client, name, **args):
    response = await client.call_tool(name, args)
    value = response.structuredContent
    assert not response.isError and value["ok"], (name, value)
    return value


async def prepare_history(client, inbox):
    await call(client, "initialize_history")
    raw = (b'{"type":"session_meta","payload":{"id":"invented"}}\n'
           b'{"type":"response_item","payload":{"type":"message","role":"user",'
           b'"content":[{"type":"input_text","text":"Synthetic algebra"}]}}\n')
    (inbox / "source.jsonl").write_bytes(raw)
    entry = dict(source_system="codex", source_format="jsonl", record_kind="raw_session",
                 relative_path="source.jsonl", sha256=sha256(raw).hexdigest(), byte_count=len(raw))
    manifest = json.dumps(dict(schema_version=1, entries=[entry])).encode()
    (inbox / "manifest.json").write_bytes(manifest)
    result = await call(client, "ingest_history_sources", relative_manifest="manifest.json",
                        expected_manifest_sha256=sha256(manifest).hexdigest())
    assert result["imported"] == 1
    snapshot = await call(client, "history_normalization_snapshot")
    await call(client, "normalize_history_sources", source_set_sha256=snapshot["source_set_sha256"])
    assert (await call(client, "verify_canonical_history"))["verified"]


async def seed(client):
    await call(client, "initialize_memory")
    document = await call(client, "ingest_documents", documents=[{
        "title": "Fraction drill", "media_type": "text/plain",
        "content_base64": base64.b64encode(ORIGINAL.encode()).decode("ascii")}])
    uri = document["documents"][0]["document_uri"]
    assert (await call(client, "search_documents", query="Compute"))["total"] == 1
    assert (await client.read_resource(uri + "/page/1")).contents[0].text == ORIGINAL
    source = (await call(client, "register_wrong_answer_source", source_uri=uri,
                         question_text=QUESTION, student_answer="2/5", page_number=1))["source"]
    sid = source["source_id"]
    analysis = (await call(client, "save_wrong_answer_analysis", source_id=sid,
                           analysis=dict(error_type="denominator", knowledge_points=["fractions"],
                                         reasoning="Added denominators.", correct_solution="5/6",
                                         review_advice="Use sixths."),
                           source_refs=[uri], study_relations=[], idempotency_key="analysis"))["analysis"]
    bundle = (await call(client, "get_wrong_answer_bundle", source_id=sid))["bundle"]
    assert bundle["source"] == source and bundle["analyses"][0] == analysis
    plan = await call(client, "plan_review", source_ids=[sid], as_of=DAY, limit=1)
    assert plan["next_task"]["question_text"] == QUESTION
    assert "2/5" not in str(plan) and "5/6" not in str(plan)
    assert (await call(client, "get_practice", source_id=sid))["version"] == 0
    # The synthetic learner explicitly requests saving an independent correct attempt.
    args = dict(source_id=sid, date=DAY, outcome="correct", expected_version=0, idempotency_key="try1")
    saved = await call(client, "record_practice", **args)
    assert saved["version"] == 1
    assert (await call(client, "get_practice", source_id=sid))["attempts"] == [saved["attempt"]]
    return plan["handoff"], args, saved["attempt"], bundle


@pytest.mark.parametrize("upgrade", [False, True])
def test_released_wheels(tmp_path, upgrade):
    current = os.environ.get("CV_HOST_TEST_PYTHON")
    prior = os.environ.get("CV_PREVIOUS_PYTHON")
    if not current or (upgrade and not prior):
        pytest.skip("Requires isolated installed release interpreters")
    profile = setup_profile(tmp_path)

    async def journey():
        async with connect(prior if upgrade else current, profile, "0.14.0" if upgrade else "1.0.0") as writer:
            await prepare_history(writer, tmp_path / "inbox")
            handoff, args, attempt, bundle = await seed(writer)
            await call(writer, "create_recovery_snapshot", snapshot_key="before")
        async with connect(current, profile, "1.0.0", reader=True) as reader:
            assert (await reader.call_tool("record_practice", args)).isError
            assert (await call(reader, "plan_review", **handoff))["next_task"] is None
            sid = args["source_id"]
            assert (await call(reader, "get_wrong_answer_bundle", source_id=sid))["bundle"] == bundle
            assert (await call(reader, "get_practice", source_id=sid))["attempts"] == [attempt]
        async with connect(current, profile, "1.0.0") as writer:
            assert (await call(writer, "record_practice", **args))["reused"]
            restored = await call(writer, "verify_recovery_snapshot", snapshot_key="before", restore=True)
            assert restored["isolated_restore_verified"]
            proof = restored["domain_readback"]
            assert proof["memory"]["integrity_verified"]
            assert proof["wrong_answers"]["analysis_version_readback_verified"]
            second = await call(writer, "record_practice", **dict(args, date="2026-01-14",
                                expected_version=1, outcome="assisted", idempotency_key="try2"))
        async with connect(prior if upgrade else current, profile, "0.14.0" if upgrade else "1.0.0",
                           reader=True) as reader:
            now = await call(reader, "get_practice", source_id=sid)
            assert now["version"] == 2 and now["attempts"] == [second["attempt"], attempt]

    anyio.run(journey)


def test_native_restart_and_progress(tmp_path, monkeypatch):
    """Native connection checks plus independent SDK readback of exported launchers."""
    import asyncio
    import shutil
    from test_codex_native_discovery import _discover, _tool_names

    if os.environ.get("CV_NATIVE_RESTART") != "1":
        pytest.skip("Opt in with isolated CLI binaries and a release interpreter")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from verify_user_hosts import native, prepare

    runtime = Path(os.environ["CV_HOST_TEST_PYTHON"])
    codex = shutil.which("codex")
    commands = {
        "codex": [codex, "mcp", "get", "cognivault", "--json"],
        "hermes": [os.environ["CV_HERMES_CLI"], "mcp", "test", "cognivault"],
        "workbuddy": [shutil.which("node"), os.environ["CV_WORKBUDDY_CLI"], "mcp", "get", "cognivault"],
    }
    home = tmp_path / "home"
    env, entries = prepare(home, runtime, "1.0.0")
    profile = setup_profile(tmp_path)
    shutil.copyfile(profile, home / "profile.toml")
    instances = set()

    async def start():
        async with connect(runtime, profile, "1.0.0") as client:
            return await seed(client)

    handoff, args, _, _ = anyio.run(start)

    async def codex_read(send):
        thread = await send("thread/start", {"ephemeral": True, "cwd": str(cwd), "sandbox": "read-only"}, 2)
        tid = thread["thread"]["id"]
        assert thread["thread"]["ephemeral"] and thread["sandbox"]["type"] == "readOnly"
        assert "plan_review" in await _tool_names(send, 3, threadId=tid)
        values = []
        for n, (tool, arguments) in enumerate([("health_report", {}), ("plan_review", handoff)], 4):
            result = await send("mcpServer/tool/call", {"threadId": tid, "server": "cognivault",
                                                       "tool": tool, "arguments": arguments}, n)
            assert not result.get("isError")
            values.append(result["structuredContent"])
        return values

    async def sdk_read(entry):
        params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=cwd, env=env)
        with anyio.fail_after(120):
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                assert "record_practice" not in {t.name for t in (await client.list_tools()).tools}
                return await call(client, "health_report"), await call(client, "plan_review", **handoff)

    async def advance():
        async with connect(runtime, profile, "1.0.0") as writer:
            second = dict(args, expected_version=1, outcome="assisted", idempotency_key="try2")
            saved = await call(writer, "record_practice", **second)
            assert (await call(writer, "get_practice", source_id=args["source_id"]))["attempts"][0] == saved["attempt"]

    for count, name in enumerate(("first", "第二个 目录"), 1):
        cwd = tmp_path / name
        for host, command in commands.items():
            assert native(host, command, entries[host], cwd, env, 120)["status"] == "PASS", host
            if host == "codex":
                health, plan = asyncio.run(_discover(codex, cwd, env, probe=codex_read))
            else:
                health, plan = anyio.run(sdk_read, entries[host])
            instance = health["runtime"]["instance_id"]
            assert health["runtime"]["package_version"] == "1.0.0" and instance not in instances
            instances.add(instance)
            assert plan["items"][0]["version"] == plan["week"]["attempt_count"] == count
            print(host, "native connection/config; plan via",
                  "app-server" if host == "codex" else "SDK", count, flush=True)
        if count == 1:
            anyio.run(advance)

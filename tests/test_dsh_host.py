"""DSH acceptance. Ordinary tests use no client, account or network."""
import asyncio
import os
from pathlib import Path

import pytest

from cognivault.orchestration.harness_no_tools import HarnessNoToolsAdapter
from cognivault.orchestration.models import AdapterError, Task


def test_installed_runtime_reaches_provider_with_empty_auth(tmp_path):
    root = os.getenv("CV_DSH_TEST_INSTALLATION")
    if not root:
        pytest.skip("Requires an explicit installed DSH runtime")
    empty = tmp_path / "absent.yaml"
    adapter = HarnessNoToolsAdapter(installation_root=Path(root), credential_path=empty)
    task = Task("offline-probe", "no-credentials", "study.analyze", {},
                frozenset({"read"}), external_allowed=True, timeout_s=25)
    with pytest.raises(AdapterError, match="^AUTH_REQUIRED$"):
        asyncio.run(adapter.execute(task, {"question": "Synthetic arithmetic"}))
    assert not empty.exists()


def test_engine_keeps_installed_version_separate_from_adapter_version():
    from cognivault.orchestration.engine import Engine

    evidence = dict(request_sha256="a"*64, response_sha256="b"*64,
                    adapter_version="1", harness_version="0.3.0-rc.2", prompt="not audited")
    safe = Engine._execution_evidence(evidence)
    assert safe.get("harness_version") == "0.3.0-rc.2" and safe["adapter_version"] == "1"
    assert "prompt" not in safe
    with pytest.raises(ValueError):
        Engine._execution_evidence({**evidence, "harness_version": "/private/file"})


def test_unrecognized_client_stops_before_loading_plugins(tmp_path):
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node required to run the standalone guard")
    module = tmp_path / "modules" / "@deepseek-ai" / "dsh"
    module.mkdir(parents=True)
    (module / "package.json").write_text('{"version":"999.0.0"}', encoding="utf8")
    plugin = module.parent / "cordis" / "lib"
    plugin.mkdir(parents=True)
    (plugin / "index.js").write_text("require('fs').writeFileSync('loaded','yes')", encoding="utf8")
    runtime = Path(__file__).resolve().parents[1] / "src/cognivault/orchestration/harness_runtime.mjs"
    result = subprocess.run([node, str(runtime)], cwd=tmp_path, timeout=15,
        env={**{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
             "COGNIVAULT_HARNESS_MODULES": str(tmp_path / "modules"),
             "COGNIVAULT_HARNESS_CREDENTIAL_PATH": str(tmp_path / "absent.yaml")},
        input='{"model":"deepseek-flash","provider":"deepseek-account"}',
        capture_output=True, text=True)
    assert result.stdout, result.stderr
    assert result.returncode != 0 and json.loads(result.stdout)["error_code"] == "EXECUTOR_BLOCKED"
    assert not (tmp_path / "loaded").exists()


def test_native_headless_reads_synthetic_problem(tmp_path, monkeypatch):
    """Explicit opt-in only. The real client must select MCP, never a file or shell."""
    if os.getenv("CV_DSH_LIVE_TEST") != "1":
        pytest.skip("Opt in to the external DSH model with synthetic data only")
    import base64
    import json
    import secrets
    import sys

    from cognivault.runtime import load_gateway_from_config
    from cognivault.runtime_identity import startup_identity
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from dsh_probe import run_headless

    root = Path(os.environ["CV_DSH_TEST_INSTALLATION"])
    auth = Path(os.environ["CV_DSH_TEST_CREDENTIAL"])
    assert root.is_absolute() and auth.is_absolute() and auth.is_file()
    assets = tmp_path / "assets"
    assets.mkdir()
    profile = tmp_path / "read.toml"
    config = (
        '[gateway]\nversion="0.9.1"\n[study]\nbackend="not_configured"\n'
        '[history]\nbackend="not_configured"\n[assets]\nbackend="sqlite"\n'
        f'root="{assets.as_posix()}"\ndatabase="{(tmp_path / "test.db").as_posix()}"\n'
        '[permissions]\n'
    )
    profile.write_text(config + 'capabilities=["read","write","ingest"]\n', encoding="utf8")
    gateway = load_gateway_from_config(profile)
    question = f"合成练习 {secrets.token_hex(6)}：蓝色小车行驶 80 米用了 10 秒，平均速度是多少？"
    uri = gateway.ingest_documents([dict(
        title="Synthetic exercise", media_type="text/plain",
        content_base64=base64.b64encode(question.encode()).decode(),
    )])["documents"][0]["document_uri"]
    source = gateway.register_wrong_answer_source(uri, question, "80 m/s", page_number=1)["source"]
    profile.write_text(config + 'capabilities=["read"]\n', encoding="utf8")
    task = ("先通过 cognivault 查看服务健康，再用错题搜索查找蓝色小车的平均速度题，"
            "根据命中编号获取这道错题的完整记录。最后只输出完整错题来源编号和正确答案。"
            "仅使用 cognivault 只读工具，不查历史、记忆，不使用其他工具。")
    events = run_headless(root, auth, Path(sys.executable), profile, tmp_path, task)
    calls = {e["callId"]: e for e in events if e["type"] == "tool_call"}
    results = {e["callId"]: e for e in events if e["type"] == "tool_result"}
    assert calls.keys() == results.keys()
    verified = set()
    for key, call in calls.items():
        tool = call["tool"]
        assert results[key]["status"] == "completed"
        if tool in {"read_mcp_resource", "list_mcp_resources"}:
            continue
        assert tool.startswith("mcp__cognivault__")
        data = json.loads(results[key]["result"])
        assert data["ok"] is True
        if tool == "mcp__cognivault__health_report":
            digest = startup_identity()["startup_source_sha256"]
            assert digest and data["runtime"]["startup_source_sha256"] == digest
            verified.add("runtime")
        if tool == "mcp__cognivault__search_wrong_answers" and data["results"]:
            assert data["results"][0]["source_id"] == source["source_id"]
            verified.add("search")
        if tool == "mcp__cognivault__get_wrong_answer_bundle":
            assert "search" in verified
            assert call["input"]["source_id"] == source["source_id"]
            assert data["bundle"]["source"]["question_text"] == question
            verified.add("bundle")
    assert verified == {"runtime", "search", "bundle"}
    assert source["source_id"] in events[-1]["text"]

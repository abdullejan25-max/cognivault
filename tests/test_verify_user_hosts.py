"""Disposable client acceptance only. Never run a real CLI from ordinary tests."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_user_hosts.py"


def test_cli_requires_absolute_runtime_before_starting_hosts(tmp_path):
    done = subprocess.run([sys.executable, str(SCRIPT), "--python", "relative/python"],
                          cwd=tmp_path, capture_output=True, timeout=30)
    assert done.returncode != 0
    assert b"absolute" in done.stderr


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    return importlib.import_module("verify_user_hosts")


def test_isolation_replaces_paths_and_drops_credentials(lab, tmp_path, monkeypatch):
    for key in ("HOME", "CODEX_HOME", "HERMES_HOME", "WORKBUDDY_CONFIG_DIR", "CODEBUDDY_CONFIG_DIR",
                "OPENAI_API_KEY", "HERMES_PROFILE", "PYTHONPATH", "NODE_OPTIONS", "CODEBUDDY_MCP_CONFIG"):
        monkeypatch.setenv(key, "real-profile")
    env = lab.isolated_env(tmp_path)
    assert "real-profile" not in env.values()
    for key in ("HOME", "USERPROFILE", "TEMP", "APPDATA", "LOCALAPPDATA",
                "CODEX_HOME", "HERMES_HOME", "WORKBUDDY_CONFIG_DIR", "CODEBUDDY_CONFIG_DIR"):
        assert Path(env[key]).is_relative_to(tmp_path)
    assert env["TEMP"] != env["CODEX_HOME"]
    assert os.environ["CODEX_HOME"] == "real-profile"


def test_installer_outputs_launch_only_disposable_blank_profile(lab, tmp_path):
    home = tmp_path / "临时 用户"
    python = Path(sys.executable)
    env, entries = lab.prepare(home, python, "0.9.1")
    assert set(entries) == {"codex", "hermes", "workbuddy"}
    for entry in entries.values():
        assert entry["command"] == python.as_posix()
        assert entry["args"][:6] == [
            "-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio", "--config"]
        profile = Path(entry["args"][6])
        assert profile.is_relative_to(home)
        assert entry["args"][7:] == ["--read-only"]
        data = tomllib.loads(profile.read_text(encoding="utf8"))
        assert data["permissions"] == {"capabilities": ["read"]}
        for domain in ("study", "history", "assets"):
            assert data[domain] == {"backend": "not_configured"}
    assert (Path(env["CODEX_HOME"]) / "config.toml").is_file()
    assert (Path(env["HERMES_HOME"]) / "config.yaml").is_file()
    assert (Path(env["WORKBUDDY_CONFIG_DIR"]) / "mcp.json").is_file()
    with pytest.raises(FileExistsError):
        lab.prepare(home, python, "0.9.1")


@pytest.mark.parametrize("target", ["profile", "launcher"])
def test_rejects_nonblank_or_redirected_installer_output(lab, tmp_path, monkeypatch, target):
    if target == "profile":
        original = lab.install_user.resolve_profile

        def unexpected(*args):
            path = original(*args)
            with path.open("a") as stream:
                stream.write('\n[memory]\nbackend = "sqlite"\n')
            return path

        monkeypatch.setattr(lab.install_user, "resolve_profile", unexpected)
    else:
        original = lab.install_user.export_hosts

        def redirected(home, launcher):
            original(home, {**launcher, "args": ["--config", "outside.toml"]})

        monkeypatch.setattr(lab.install_user, "export_hosts", redirected)
    with pytest.raises(ValueError):
        lab.prepare(tmp_path / "new", Path(sys.executable), "0.9.1")


def test_codex_requires_enabled_matching_stdio(lab):
    entry = {"command": "/p", "args": ["--config", "/empty", "--read-only"]}
    transport = {"type": "stdio", **entry}
    result = {"name": "cognivault", "enabled": True, "transport": transport}
    assert lab.matches("codex", json.dumps(result), entry)
    for change in ({"enabled": False}, {"name": "other"},
                   {"transport": {**transport, "args": ["--config", "/real"]}},
                   {"transport": {**transport, "env": {"PYTHONPATH": "/real"}}}):
        assert not lab.matches("codex", json.dumps({**result, **change}), entry)


def test_workbuddy_requires_own_connection_even_on_exit_zero(lab):
    entry = {"command": "/p", "args": ["--config", "/empty", "--read-only"]}
    output = ("cognivault:\n  Scope: user\n  Status: ✓ Connected\n  Type: stdio\n"
              "  Command: /p\n  Args: --config /empty --read-only\n  Env:\n")
    assert lab.matches("workbuddy", output, entry)
    for bad in ("Disconnected", "Not Connected", "Pending", "Failed"):
        assert not lab.matches("workbuddy", output.replace("✓ Connected", bad), entry)
    assert not lab.matches("workbuddy", output.replace("/empty", "/real"), entry)
    assert not lab.matches("workbuddy", output.replace("user", "project"), entry)
    assert not lab.matches("workbuddy", output.replace("cognivault:", "other:"), entry)


def test_hermes_needs_discovered_gateway_tools(lab):
    entry = {"command": "/python"}
    output = ("Testing 'cognivault'...\nTransport: stdio → /python\n"
              "Connected (1200ms)\nTools discovered: 2\n  health_report\n  search_documents\n")
    assert lab.matches("hermes", output, entry)
    for bad in (output.replace("/python", "/other"), output.replace("Connected", "Connection failed"),
                output.replace("discovered: 2", "discovered: 0"), output.replace("health_report", "")):
        assert not lab.matches("hermes", bad, entry)


def test_unavailable_cli_and_failed_cli_are_distinct_and_redacted(lab, tmp_path):
    assert lab.native("codex", None, {}, tmp_path, {}, 10)["status"] == "BLOCKED"
    result = lab.native("codex", [sys.executable, "-I", "-c",
                                 "print('sensitive'); raise SystemExit(3)"],
                        {}, tmp_path, lab.isolated_env(tmp_path), 10)
    assert result["status"] == "FAIL"
    assert "sensitive" not in json.dumps(result)


@pytest.mark.parametrize("field,value", [
    ("study", {"configured": True}),
    ("history", {"backend": "sqlite"}),
    ("memory", {"configured": True}),
    ("runtime", {"package_version": "0.9.0", "startup_source_sha256": "a" * 64}),
    ("runtime", {"package_version": "0.9.1", "startup_source_sha256": None}),
    ("ok", False),
])
def test_sdk_rejects_nonblank_or_stale_health(lab, field, value):
    health = {"ok": True, "study": {"configured": False}, "history": {"backend": "not_configured"},
              "memory": {"configured": False}, "runtime": {"package_version": "0.9.1",
                                                         "startup_source_sha256": "b" * 64}}
    assert lab.blank_health(health, "0.9.1")
    assert not lab.blank_health({**health, field: value}, "0.9.1")


def test_cli_rejects_stale_build_with_same_version(lab, monkeypatch, capsys):
    from cognivault.runtime_identity import code_fingerprint, source_fingerprint

    expected = source_fingerprint(lab.install_user.PROJECT / "src/cognivault")
    assert expected and expected != "0" * 64
    portable = code_fingerprint(lab.install_user.PROJECT / "src/cognivault")
    observed = iter((expected, "0" * 64, expected))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--python", sys.executable])
    monkeypatch.setattr(lab.shutil, "which", lambda name: None)
    monkeypatch.setattr(lab, "native", lambda *args: {"status": "PASS"})
    monkeypatch.setattr(lab.anyio, "run", lambda *args: {
        "status": "PASS", "startup_code_sha256": portable, "startup_source_sha256": next(observed)})
    assert lab.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["expected_source_sha256"] == expected
    assert report["sdk"]["codex"]["status"] == "PASS"
    assert report["sdk"]["hermes"]["status"] == "FAIL"
    assert report["sdk"]["hermes"]["startup_source_sha256"] == "0" * 64
    assert report["sdk"]["workbuddy"]["status"] == "PASS"


def test_installed_runtime_without_native_clients(lab, tmp_path):
    runtime = os.environ.get("CV_HOST_TEST_PYTHON")
    if not runtime:
        pytest.skip("opt in with an absolute installed CV_HOST_TEST_PYTHON")
    done = subprocess.run([sys.executable, str(Path(lab.__file__)), "--python", runtime],
                          env=lab.isolated_env(tmp_path), cwd=tmp_path,
                          capture_output=True, timeout=420)
    report = json.loads(done.stdout)
    assert done.returncode == 2, report
    assert report["desktop"] == "NOT_TESTED"
    assert {item["status"] for item in report["native"].values()} == {"BLOCKED"}
    assert set(report["sdk"]) == {"codex", "hermes", "workbuddy"}
    for sdk in report["sdk"].values():
        assert sdk["status"] == "PASS" and sdk["read_only_tools"] > 0
        assert len(sdk["startup_source_sha256"]) == 64
    assert str(tmp_path) not in done.stdout.decode("utf8")


def test_cli_requires_workflow_and_harness_match_even_when_python_matches(lab, monkeypatch, capsys):
    from cognivault.runtime_identity import code_fingerprint, source_fingerprint

    source = lab.install_user.PROJECT / "src/cognivault"
    exact, portable = source_fingerprint(source), code_fingerprint(source)
    assert exact and portable
    observed = iter([portable, "0" * 64, None])
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--python", sys.executable])
    monkeypatch.setattr(lab.shutil, "which", lambda name: None)
    monkeypatch.setattr(lab, "native", lambda *args: {"status": "PASS"})
    monkeypatch.setattr(lab.anyio, "run", lambda *args: {
        "status": "PASS", "startup_source_sha256": exact, "startup_code_sha256": next(observed)})
    assert lab.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert [row["status"] for row in report["sdk"].values()] == ["PASS", "FAIL", "FAIL"]

"""Offline checks consume a Host report, never a private transport or profile."""
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from cognivault import runtime_identity as identity

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT/"pyproject.toml").read_text("utf8"))["project"]["version"]


def test_portable_code_hash_covers_runtime_assets_and_ignores_line_endings(tmp_path):
    module = tmp_path / "source.py"
    module.write_bytes(b"x=1\n")
    raw = identity.source_fingerprint(tmp_path)
    digest = identity.code_fingerprint(tmp_path)
    assert digest
    module.write_bytes(b"x=1\r\n")
    assert identity.source_fingerprint(tmp_path) != raw
    assert identity.code_fingerprint(tmp_path) == digest
    (tmp_path / "private.md").write_bytes(b"excluded")
    assert identity.code_fingerprint(tmp_path) == digest
    for name in ("workflows/wrong_answer.md", "workflows/personal_answer.md",
                 "orchestration/harness_runtime.mjs"):
        file = tmp_path / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"v1\n")
        assert identity.code_fingerprint(tmp_path) != digest
        digest = identity.code_fingerprint(tmp_path)
        file.write_bytes(b"v1\r\n")
        assert identity.code_fingerprint(tmp_path) == digest
        file.write_bytes(b"v2\n")
        assert identity.code_fingerprint(tmp_path) != digest
        digest = identity.code_fingerprint(tmp_path)
    assert identity.source_fingerprint(tmp_path) != raw
    module.write_bytes(b"x=1\n")
    assert identity.source_fingerprint(tmp_path) == raw


@pytest.mark.parametrize("kind,status,rc", [
    ("current", "MATCH", 0), ("legacy", "UNVERIFIED", 2),
    ("version", "VERSION_MISMATCH", 1), ("same_version", "CODE_MISMATCH", 1),
    ("invalid", "UNVERIFIED", 2), ("failed", "UNVERIFIED", 2),
    ("newlines", "MATCH", 0), ("missing_code", "UNVERIFIED", 2),
])
def test_runtime_report_is_checked_without_echoing_input(tmp_path, kind, status, rc):
    runtime = identity.startup_identity()
    runtime["package_version"] = VERSION
    report = {"ok": True, "runtime": runtime, "gateway_version": "0.1.0", "secret": "PRIVATE"}
    if kind == "legacy":
        runtime.pop("package_version")
    elif kind == "invalid":
        runtime["package_version"] = "PRIVATE"
    elif kind == "version":
        runtime["package_version"] = "0.1.0"
    elif kind == "same_version":
        runtime["startup_code_sha256"] = "0"*64
    elif kind == "failed":
        report["ok"] = False
    elif kind == "newlines":
        runtime["startup_source_sha256"] = "b"*64
    elif kind == "missing_code":
        runtime.pop("startup_code_sha256", None)
    result = subprocess.run([sys.executable, "-I", str(ROOT/"scripts/check_runtime.py")],
        input=json.dumps(report), cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert "PRIVATE" not in result.stdout + result.stderr
    assert result.returncode == rc, result.stderr
    data = json.loads(result.stdout)
    assert data["status"] == status and data["expected_version"] == VERSION


@pytest.mark.parametrize("case,scope", [
    ("old", "PROJECT_MATCHES_RUNNING_PYTHON"),
    ("changed", "PROJECT_DIFFERS_FROM_RUNNING_PYTHON"),
    ("custom", "UNVERIFIED"),
    ("disabled", "UNVERIFIED"),
])
def test_legacy_project_check_never_runs_registered_code(tmp_path, case, scope):
    root = tmp_path / "PRIVATE"
    package = root / "src/cognivault"
    package.mkdir(parents=True)
    (package/"__init__.py").write_text("raise SystemExit('PRIVATE')", encoding="utf8")
    runtime = {"startup_source_sha256": identity.source_fingerprint(package)}
    server = root / ".codex/config.toml"
    server.parent.mkdir()
    q = lambda p: json.dumps(p.as_posix())
    server.write_text(
        '[mcp_servers.cognivault]\ncommand="uv"\n'
        f'cwd={q(root)}\nenabled={"false" if case == "disabled" else "true"}\n'
        f'args=["run","--no-sync","--project",{q(root)},"python","-m",'
        f'"cognivault.transports.mcp_stdio","--config",{q(root/"config.local.toml")}]\n'
        f'env={{PYTHONPATH={q(root / ("other" if case == "custom" else "src"))}}}\n', encoding="utf8")
    (root/"pyproject.toml").write_text('[project]\nname="cognivault"\nversion="0.9.1"\n', encoding="utf8")
    if case == "changed":
        (package/"changed.py").touch()
    output = subprocess.run([sys.executable, "-I", str(ROOT/"scripts/check_runtime.py"),
                             "--project", str(root)], input=json.dumps({"ok": True, "runtime": runtime}),
                            capture_output=True, text=True, timeout=20)
    data = json.loads(output.stdout)
    assert "PRIVATE" not in output.stdout + output.stderr
    assert data["project_status"] == scope
    assert output.returncode == 2 and data["status"] == "UNVERIFIED"
    if case == "old":
        assert data["project_version"] == "0.9.1" and "running_version" not in data

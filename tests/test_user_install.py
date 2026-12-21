"""Host files and test data live only under pytest's disposable directory."""
from pathlib import Path
import importlib.util
import json
import os
import tomllib

import pytest


@pytest.fixture
def installer():
    path = Path(__file__).resolve().parents[1] / "scripts" / "install_user.py"
    spec = importlib.util.spec_from_file_location("install_user", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_register_upgrade_uninstall_preserve_other_hosts_and_user_edits(tmp_path, installer):
    config = tmp_path / "codex" / "config.toml"
    config.parent.mkdir()
    original = b'# user comment\r\n[mcp_servers.other]\r\ncommand = "unchanged"\r\n'
    config.write_bytes(original)
    root = tmp_path / "固定 工具"
    root.mkdir()
    profile = root / "profile.toml"
    first = installer.launch(root / "r1" / "python.exe", profile)
    installer.register_codex(config, first)
    new = config.read_bytes()
    assert new.startswith(original)
    assert any(p.read_bytes() == original for p in config.parent.glob("*.bak"))
    entry = tomllib.loads(new.decode())["mcp_servers"]["cognivault"]
    assert Path(entry["command"]) == root / "r1" / "python.exe"
    assert entry["args"] == ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio",
                             "--config", profile.as_posix(), "--read-only"]
    assert not entry["required"]
    installer.register_codex(config, first)
    assert new == config.read_bytes()
    assert len(list(config.parent.glob("*.bak"))) == 1
    second = installer.launch(root / "r2" / "python.exe", profile)
    installer.register_codex(config, second)
    updated = config.read_bytes()
    assert updated != new and b"r2/python.exe" in updated
    customized = updated.replace(b"r2/python.exe", b"custom/python.exe")
    config.write_bytes(customized)
    with pytest.raises(ValueError):
        installer.register_codex(config, second)
    assert config.read_bytes() == customized
    config.write_bytes(updated)
    installer.register_codex(config, None)
    assert config.read_bytes() == original


@pytest.mark.parametrize("custom", [
    '[mcp_servers.cognivault]\ncommand="custom"\n',
    '[mcp_servers.study_system]\ncommand="legacy"\n',
    '[invalid',
])
def test_conflict_leaves_unmanaged_codex_untouched(tmp_path, installer, custom):
    config = tmp_path / "config.toml"
    config.write_text(custom, encoding="utf8")
    with pytest.raises(ValueError):
        installer.register_codex(config, installer.launch(tmp_path/"python", tmp_path/"profile"))
    assert config.read_text(encoding="utf8") == custom


def test_blank_profile_repeat_and_other_host_fragments(tmp_path, installer):
    root = tmp_path / "中文 runtime"
    root.mkdir()
    py = root / "version" / "python.exe"
    profile = installer.resolve_profile(root, None, "0.9.1")
    assert tomllib.loads(profile.read_text(encoding="utf8"))["permissions"] == {"capabilities": ["read"]}
    assert tomllib.loads(profile.read_text(encoding="utf8"))["study"]["backend"] == "not_configured"
    profile.write_text('# user setting\n[permissions]\ncapabilities=["read", "write"]\n', encoding="utf8")
    before = profile.read_bytes()
    assert installer.resolve_profile(root, None, "0.9.2") == profile
    assert before == profile.read_bytes()
    launcher = installer.launch(py, profile)
    installer.export_hosts(root, launcher)
    for filename, field in [("hermes.yaml", "mcp_servers"), ("workbuddy.json", "mcpServers")]:
        config = json.loads((root / filename).read_text(encoding="utf8"))
        server = config[field]["cognivault"]
        assert server["command"] == py.as_posix()
        assert "--read-only" in server["args"]
        assert not any("PYTHONPATH" in arg for arg in server["args"])
    assert not (root / "config.toml").exists()


def test_no_silent_read_elevation_or_new_external_profile(tmp_path, installer):
    other = tmp_path / "absent.toml"
    with pytest.raises((OSError, ValueError)):
        installer.resolve_profile(tmp_path, other, "0.9.1")
    assert not other.exists()
    other.write_text('[permissions]\ncapabilities=["write"]\n', encoding="utf8")
    with pytest.raises(ValueError):
        installer.resolve_profile(tmp_path, other, "0.9.1")


def test_optional_semantic_dependencies_use_a_separate_build(installer):
    assert installer.build_id(semantic=True) != installer.build_id()


def test_long_windows_dependency_path_fails_before_sync(tmp_path, installer, monkeypatch):
    monkeypatch.setattr(installer, "_windows_path_limit", lambda: 260)
    with pytest.raises(ValueError, match="路径过长"):
        installer.prepare_runtime(tmp_path / ("x" * 150), "no-such-uv", "0.9.1")


def test_windows_user_install_starts_in_an_unrelated_directory(tmp_path):
    """Use a real offline uv runtime only on opt-in, with a dedicated CODEX_HOME."""
    if os.name != "nt" or os.environ.get("CV_INSTALL_SMOKE") != "1":
        pytest.skip("opt-in Windows installation using local uv cache")
    import shutil
    import subprocess

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, CODEX_HOME=str(tmp_path / "codex"), LOCALAPPDATA=str(tmp_path / "local 应用"),
               UV_OFFLINE="1", UV_CACHE_DIR=subprocess.check_output(["uv", "cache", "dir"], text=True).strip())
    config = Path(env["CODEX_HOME"]) / "config.toml"
    args = [shutil.which("pwsh"), "-NoProfile", "-File", str(root / "scripts/install.ps1"),
            "-NonInteractive", "-UserInstall"]
    data = tmp_path / "private.toml"
    from test_user_runtime import profile
    profile(data, ["read", "write", "projection", "admin"])
    args.extend(["-ProfilePath", str(data)])
    for _ in range(2):
        subprocess.run(args, env=env, cwd=tmp_path, check=True, timeout=1200)
        server = tomllib.loads(config.read_text(encoding="utf8"))["mcp_servers"]["cognivault"]
        assert Path(server["command"]).is_relative_to(tmp_path)
        assert not list(config.parent.glob("*.bak"))
        assert "--read-only" in server["args"]
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    import anyio

    async def probe():
        parameters = StdioServerParameters(command=server["command"], args=server["args"], cwd=tmp_path)
        async with stdio_client(parameters) as streams:
            async with ClientSession(*streams) as client:
                info = await client.initialize()
                health = (await client.call_tool("health_report", {})).structuredContent
                assert health["runtime"]["package_version"] == info.serverInfo.version
                assert health["runtime"]["startup_source_sha256"]
                names = {item.name for item in (await client.list_tools()).tools}
                assert "search_documents" in names
                assert not names.intersection({"initialize_history", "create_memory", "projection_snapshot"})
                return health["runtime"]["instance_id"]
    assert anyio.run(probe) != anyio.run(probe)


@pytest.mark.parametrize("scenario", ["upgrade", "missing", "changed", "explicit", "none"])
def test_upgrade_keeps_managed_profile_or_stops(tmp_path, installer, monkeypatch, scenario):
    import sys
    codex = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    config = codex / "config.toml"
    old = tmp_path / "shared 中文.toml"
    old.write_text('[study]\nbackend="semantic"\n[permissions]\ncapabilities=["read","write"]\n', encoding="utf8")
    new = tmp_path / "new.toml"
    new.write_text('[permissions]\ncapabilities=["read"]\n', encoding="utf8")
    installer.register_codex(config, installer.launch(tmp_path / "previous", old))
    original = config.read_bytes()
    seen = []
    def prepare(home, uv, version, *, semantic):
        seen.append(semantic)
        if scenario == "changed":
            config.write_bytes(original + b"# concurrent change\n")
        return tmp_path / "updated"
    monkeypatch.setattr(installer, "prepare_runtime", prepare)
    monkeypatch.setattr(installer, "validate_profile", lambda python, profile: None)
    flags = {"explicit": ["--profile", str(new)], "none": ["--host", "none"]}
    monkeypatch.setattr(sys, "argv", ["install_user.py", *flags.get(scenario, [])])
    if scenario == "missing":
        old.unlink()
        with pytest.raises((ValueError, OSError)):
            installer.main()
        assert config.read_bytes() == original and not seen and not old.exists()
    elif scenario == "changed":
        with pytest.raises(ValueError):
            installer.main()
        assert config.read_bytes() == original + b"# concurrent change\n"
    elif scenario == "none":
        installer.main()
        assert config.read_bytes() == original and seen == [False]
    else:
        installer.main()
        entry = tomllib.loads(config.read_text("utf8"))["mcp_servers"]["cognivault"]
        assert entry["args"][-2:] == [(new if scenario == "explicit" else old).as_posix(), "--read-only"]
        assert seen == [scenario == "upgrade"]


def test_ready_runtime_with_same_version_but_wrong_code_is_not_selected(tmp_path, installer, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(installer, "_windows_path_limit", lambda: None)
    def wrong_code(cmd, **kwargs):
        return SimpleNamespace(stdout=json.dumps({"package_version": "0.10.1",
            "startup_source_sha256": "b"*64, "startup_code_sha256": "c"*64}))
    monkeypatch.setattr(installer.subprocess, "run", wrong_code)
    with pytest.raises(ValueError, match="代码"):
        installer.prepare_runtime(tmp_path, "uv", "0.10.1")
    assert not list(tmp_path.rglob("cognivault.ready"))


def test_invalid_backend_cannot_replace_managed_host(tmp_path, installer, monkeypatch):
    import sys
    home = tmp_path / "client"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    config = home / "config.toml"
    profile = tmp_path / "previous.toml"
    profile.write_text('[gateway]\nversion="0.14.0"\n[study]\nbackend="unknown"\n'
                       '[history]\nbackend="not_configured"\n', encoding="utf8")
    installer.register_codex(config, installer.launch(tmp_path / "previous", profile))
    before = config.read_bytes()
    monkeypatch.setattr(installer, "prepare_runtime", lambda *a, **kw: Path(sys.executable))
    monkeypatch.setattr(sys, "argv", ["install_user.py"])
    with pytest.raises(ValueError, match="原注册未切换"):
        installer.main()
    assert config.read_bytes() == before
    assert not list(tmp_path.rglob("workbuddy.json"))

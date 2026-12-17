"""Check disposable installer output with native CLIs and, separately, the MCP SDK."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import install_user
from cognivault.runtime_identity import code_fingerprint, source_fingerprint


def isolated_env(home):
    # Do not inherit credentials, interpreter overrides, or profile selectors.
    keys = ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "WINDIR", "PROCESSOR_ARCHITECTURE")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    workbuddy = str(home / ".workbuddy")
    env.update(
        HOME=str(home), USERPROFILE=str(home), HOMEDRIVE=home.drive,
        HOMEPATH=str(home)[len(home.drive):], USER="test", USERNAME="test", LOGNAME="test",
        PATH=str(Path(env["SYSTEMROOT"]) / "System32") if os.name == "nt" else os.defpath,
        TEMP=str(home / "tmp"), TMP=str(home / "tmp"), TMPDIR=str(home / "tmp"),
        APPDATA=str(home / "roaming"), LOCALAPPDATA=str(home / "local"),
        CODEX_HOME=str(home / ".codex"), HERMES_HOME=str(home / ".hermes"),
        WORKBUDDY_CONFIG_DIR=workbuddy, CODEBUDDY_CONFIG_DIR=workbuddy,
        CODEBUDDY_FORCE_HEADLESS_BUNDLE="1", CODEBUDDY_REMOTE_CONFIG_DISABLED="1",
        CODEBUDDY_DISABLE_IDE="1", CODEBUDDY_DISABLE_PLUGIN_INSTALLS="1",
        CODEBUDDY_CREDENTIALS_IN_MEMORY="1", CODEBUDDY_API_KEY_DISABLED="1",
        CODEBUDDY_API_KEY_HELPER_DISABLED="1", CODEBUDDY_SKIP_GIT_BASH_CHECK="1",
        DISABLE_TELEMETRY="1", DO_NOT_TRACK="1", DISABLE_AUTOUPDATER="1",
        NO_COLOR="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1",
        HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
    )
    return env


def prepare(home, python, version):
    home.mkdir(mode=0o700)  # Never reuse an existing directory or profile.
    env = isolated_env(home)
    for key in ("TEMP", "APPDATA", "LOCALAPPDATA", "HERMES_HOME", "WORKBUDDY_CONFIG_DIR"):
        Path(env[key]).mkdir()
    profile = install_user.resolve_profile(home, None, version)
    blank = {key: {"backend": "not_configured"} for key in ("study", "history", "assets")}
    blank.update(gateway={"version": version}, permissions={"capabilities": ["read"]})
    if profile != home / "profile.toml" or tomllib.loads(profile.read_text(encoding="utf8")) != blank:
        raise ValueError("expected an unconfigured profile")
    launcher = install_user.launch(python, profile)
    codex = Path(env["CODEX_HOME"]) / "config.toml"
    install_user.register_codex(codex, launcher)
    install_user.export_hosts(home, launcher)
    hermes = Path(env["HERMES_HOME"]) / "config.yaml"
    workbuddy = Path(env["WORKBUDDY_CONFIG_DIR"]) / "mcp.json"
    shutil.copyfile(home / "hermes.yaml", hermes)
    shutil.copyfile(home / "workbuddy.json", workbuddy)
    # Installer YAML is the JSON subset. Exercise the files the CLIs will read.
    configs = {
        "codex": tomllib.loads(codex.read_text(encoding="utf8"))["mcp_servers"],
        "hermes": json.loads(hermes.read_text(encoding="utf8"))["mcp_servers"],
        "workbuddy": json.loads(workbuddy.read_text(encoding="utf8"))["mcpServers"],
    }
    args = ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio",
            "--config", profile.as_posix(), "--read-only"]
    for servers in configs.values():
        entry = servers.get("cognivault", {})
        if (set(servers) != {"cognivault"} or entry.get("command") != python.as_posix()
                or entry.get("args") != args or entry.get("enabled", True) is not True
                or set(entry).intersection({"env", "cwd", "url"})):
            raise ValueError("unexpected launch configuration")
    return env, {name: servers["cognivault"] for name, servers in configs.items()}


def matches(host, output, entry):
    if host == "codex":
        data = json.loads(output)
        transport = data["transport"]
        return (data["name"] == "cognivault" and data["enabled"] is True
                and transport["type"] == "stdio" and transport["command"] == entry["command"]
                and transport["args"] == entry["args"]
                and not any(transport.get(k) for k in ("cwd", "env", "env_vars")))
    if host == "hermes":
        return ("Testing 'cognivault'" in output
                and any(line.endswith("Transport: stdio → " + entry["command"])
                        for line in output.splitlines())
                and "Connected (" in output and bool(re.search(r"Tools discovered: [1-9]\d*", output))
                and "health_report" in output and "search_documents" in output)
    lines = {line.strip() for line in output.splitlines()}
    return {"cognivault:", "Scope: user", "Status: ✓ Connected", "Type: stdio",
            "Command: " + entry["command"], "Args: " + " ".join(entry["args"])} <= lines


def native(host, command, entry, cwd, env, timeout):
    if not command:
        return {"status": "BLOCKED", "reason": "CLI unavailable or not specified"}
    try:
        done = subprocess.run(command, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf8", errors="replace")
        if done.returncode == 0 and matches(host, done.stdout, entry):
            return {"status": "PASS"}
        return {"status": "FAIL", "reason": "unexpected CLI result", "exit": done.returncode}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        return {"status": "FAIL", "reason": type(exc).__name__}


def blank_health(health, version):
    if not health or health.get("ok") is not True:
        return False
    runtime = health.get("runtime", {})
    fingerprint = runtime.get("startup_source_sha256")
    return (health.get("study", {}).get("configured") is False
            and health.get("history", {}).get("backend") == "not_configured"
            and health.get("memory", {}).get("configured") is False
            and runtime.get("package_version") == version
            and isinstance(fingerprint, str) and bool(re.fullmatch("[0-9a-f]{64}", fingerprint)))


async def probe(entry, cwd, env, timeout, version):
    params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=cwd, env=env)
    with anyio.fail_after(timeout), open(os.devnull, "w") as errlog:
        async with stdio_client(params, errlog=errlog) as streams:
            async with ClientSession(*streams) as client:
                info = await client.initialize()
                listing = await client.list_tools()
                names = {tool.name for tool in listing.tools}
                if (info.serverInfo.name != "cognivault" or info.serverInfo.version != version
                        or listing.nextCursor or not {"health_report", "search_documents"} <= names
                        or names.intersection({"initialize_history", "create_memory", "projection_snapshot"})
                        or any(not t.annotations or t.annotations.readOnlyHint is not True
                               for t in listing.tools)):
                    raise ValueError("unexpected server or tool list")
                result = await client.call_tool("health_report", {})
                health = result.structuredContent
                if result.isError or not blank_health(health, version):
                    raise ValueError("unexpected health")
                return {"status": "PASS", "package_version": version, "read_only_tools": len(names),
                        "startup_source_sha256": health["runtime"]["startup_source_sha256"],
                        "startup_code_sha256": health["runtime"].get("startup_code_sha256")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", required=True, type=Path, help="Absolute installed Python executable")
    parser.add_argument("--codex-cli", type=Path, default=shutil.which("codex"))
    parser.add_argument("--hermes-cli", type=Path, help="Absolute Hermes CLI executable")
    parser.add_argument("--workbuddy-cli", type=Path, help="Absolute bundled cli/bin/codebuddy Node script")
    parser.add_argument("--timeout", type=int, default=120, help="Timeout per check in seconds")
    opts = parser.parse_args()
    if opts.timeout <= 0:
        parser.error("expected a positive timeout")
    for path in (opts.python, opts.codex_cli, opts.hermes_cli, opts.workbuddy_cli):
        if path and (not path.is_absolute() or not path.is_file()):
            parser.error("expected an existing absolute file")
    if opts.workbuddy_cli and opts.workbuddy_cli.name != "codebuddy":
        parser.error("expected the bundled bin/codebuddy Node script")
    node = shutil.which("node")
    commands = {
        "codex": ("codex mcp get / config", opts.codex_cli and
                  [opts.codex_cli, "mcp", "get", "cognivault", "--json"]),
        "hermes": ("hermes mcp test / tool discovery", opts.hermes_cli and
                   [opts.hermes_cli, "mcp", "test", "cognivault"]),
        "workbuddy": ("bundled CodeBuddy mcp get / connected", opts.workbuddy_cli and node and
                      [node, opts.workbuddy_cli, "mcp", "get", "cognivault"]),
    }
    version = tomllib.loads((install_user.PROJECT / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    expected = source_fingerprint(install_user.PROJECT / "src/cognivault")
    expected_code = code_fingerprint(install_user.PROJECT / "src/cognivault")
    if not expected or not expected_code:
        parser.error("cannot verify the current project's Python sources")
    report = {"expected_source_sha256": expected, "expected_code_sha256": expected_code,
              "native": {}, "sdk": {},
              "desktop": "NOT_TESTED", "agent": "NOT_TESTED"}
    for host, (check, command) in commands.items():
        with tempfile.TemporaryDirectory(prefix="cv-host-") as tmp:
            cwd = Path(tmp) / "empty"
            cwd.mkdir()
            env, entries = prepare(Path(tmp) / "home", opts.python, version)
            entry = entries[host]
            try:
                sdk = anyio.run(probe, entry, cwd, env, opts.timeout, version)
                if sdk["startup_source_sha256"] != expected:
                    sdk.update(status="FAIL", reason="installed Python sources differ from checkout")
                elif sdk.get("startup_code_sha256") != expected_code:
                    sdk.update(status="FAIL", reason="runtime code or workflow mismatch")
            except Exception as exc:
                sdk = {"status": "FAIL", "reason": type(exc).__name__}
            report["sdk"][host] = sdk
            report["native"][host] = {"check": check, **native(host, command, entry, cwd, env, opts.timeout)}
    print(json.dumps(report, indent=2))
    statuses = {item["status"] for group in ("sdk", "native") for item in report[group].values()}
    return 1 if "FAIL" in statuses else 2 if "BLOCKED" in statuses else 0


if __name__ == "__main__":
    raise SystemExit(main())

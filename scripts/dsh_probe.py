"""Opt-in Windows DSH client probe, restricted to a disposable read-only Gateway."""
import json
import os
from pathlib import Path
import re
import subprocess

from verify_user_hosts import isolated_env


def run_headless(root: Path, auth: Path, python: Path, profile: Path, home: Path, task: str):
    """Run the installed CLI entry point without cmd.exe or a desktop profile."""
    if not all(path.is_absolute() for path in (root, auth, python, profile, home)):
        raise ValueError("Absolute paths required")
    if profile.resolve().parent != home.resolve():
        raise ValueError("Only an isolated profile is allowed")
    app = root / "DeepSeek Harness.exe"
    cli = root / "resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
    cwd, dsh = home / "empty", home / "dsh"
    env = isolated_env(home)
    # The user explicitly opts into a model request for this test only.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env.pop(key, None)
    for path in (cwd, dsh, Path(env["TEMP"]), Path(env["APPDATA"]), Path(env["LOCALAPPDATA"])):
        path.mkdir()
    env.update(ELECTRON_RUN_AS_NODE="1", DSH_HOME=str(dsh), DSH_PERMISSION_MODE="read-only")

    def invoke(*args, prompt="", timeout=30):
        completed = subprocess.run(
            [str(app), "--expose-internals", str(cli), *args], input=prompt, cwd=cwd, env=env,
            capture_output=True, encoding="utf8", errors="replace", timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if completed.returncode:
            # The client's diagnostics and events can contain account or source data.
            raise RuntimeError(f"DSH probe failed with exit {completed.returncode}")
        return completed.stdout

    if invoke("--version").strip() != "0.3.0-rc.2":
        raise RuntimeError("Unreviewed DSH client version")
    default = invoke("headless", "--dump-default-config")
    names = set(re.findall(r"^- id: (.+)$", default, re.M))
    disabled = {"agent-instructions", "skill-filesystem", "upstream-skills", "plan-mode",
                "session-title-llm", "plugin-manager", "config-editor", "settings",
                "session-telemetry-otel", "web-search-deepseek", "web-fetch-http"}
    disabled.update(name for name in names if name.startswith("tool-")
                    and name not in {"tool-registry-native", "tool-result-pruner"})
    if not {"tool-fs", "tool-pwsh", "tool-web", "tool-subagent"} <= disabled <= names:
        raise RuntimeError("Unexpected DSH profile")
    patches = [dict(id=name, disabled=True) for name in sorted(disabled)]
    patches.extend([
        dict(id="agent-default-model", config=dict(provider="deepseek-account", model="deepseek-flash")),
        dict(id="credentials", disabled=False, config=dict(path=str(auth), watch=False)),
        dict(id="authorization", disabled=False),
        dict(id="deepseek-account", disabled=False, config=dict(
            desktopPlatform="win32", platformOrigin="https://platform.deepseek.com",
            inferenceOrigin="https://api.deepseek.com")),
        dict(insert=[dict(id="mcp-cognivault", name="@deepseek-ai/dsh-mcp-client", config=dict(
            serverName="cognivault", transport="stdio", command=str(python), cwd=str(cwd),
            args=["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio",
                  "--config", str(profile), "--read-only"],
            failOnStartupError=True, reconnect=dict(enabled=False)))]),
    ])
    overlay = home / "probe.yml"
    with overlay.open("x", encoding="utf8") as stream:
        json.dump(patches, stream)
    args = ("headless", "--patch", str(overlay))
    dump = invoke(*args, "--dump-config")
    blocks = re.split(r"(?m)^- id: ", dump)[1:]
    inactive = {b.splitlines()[0] for b in blocks if re.search(r"(?m)^  disabled: true$", b)}
    if not disabled <= inactive or "mcp-cognivault" not in dump:
        raise RuntimeError("DSH tool isolation check failed")
    output = invoke(*args, "--json", "--permission-mode", "read-only", "--approval-policy",
                    "never", "-", prompt=task, timeout=150)
    events = []
    for line in output.splitlines():
        item = json.loads(line)
        if item["type"] in {"tool_call", "tool_result", "final"}:
            events.append(item)
    if not events or events[-1]["type"] != "final" or events[-1]["reason"]["kind"] != "completed":
        raise RuntimeError("Incomplete DSH task")
    return events

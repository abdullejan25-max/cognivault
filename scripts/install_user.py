"""Install a private non-editable runtime, optionally registering Codex for this user.

Only the installer needs a checkout or uv. The MCP host starts the installed
interpreter directly. All user-wide registrations enforce a read-only ceiling.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
BEGIN = "# CogniVault user install "
END = "# End CogniVault user install"


def launch(python, profile):
    return {"command": python.as_posix(),
            "args": ["-I", "-X", "utf8", "-m", "cognivault.transports.mcp_stdio",
                     "--config", profile.as_posix(), "--read-only"]}


def atomic(path, content, *, previous=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(content)
    try:
        if previous is not None:
            if path.is_symlink() or (path.read_bytes() if path.exists() else b"") != previous:
                raise ValueError("客户端配置已变化，请重新运行。")
            if previous:
                backup = path.with_name(path.name + "." + uuid4().hex + ".bak")
                with backup.open("xb") as f:
                    if os.name != "nt":
                        os.fchmod(f.fileno(), 0o600)
                    f.write(previous)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _registration(original):
    """Validate ownership before consulting or replacing a managed entry."""
    text = original.decode("utf-8")
    config = tomllib.loads(text)
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict) or "study_system" in servers:
        raise ValueError("Codex 已有其他注册方式，请先检查原有配置。")
    # The newline before the marker belongs to us, including on uninstall.
    match = re.search(r"\n" + re.escape(BEGIN) + r"([0-9a-f]{64})\n(.*?)" + re.escape(END) + r"\n", text, re.S)
    if match:
        body = match[2]
        if (hashlib.sha256(body.encode()).hexdigest() != match[1]
                or tomllib.loads(body) != {"mcp_servers": {"cognivault": servers.get("cognivault")}}):
            raise ValueError("已修改的 CogniVault 配置已保留。")
        text = text[:match.start()] + text[match.end():]
    elif "cognivault" in servers or BEGIN in text or END in text:
        raise ValueError("已有自定义 CogniVault 配置，未覆盖。")
    return text, config, servers.get("cognivault")


def _managed_profile(entry):
    args = entry.get("args")
    if isinstance(args, list) and len(args) == 8 and isinstance(args[-2], str):
        profile = Path(args[-2])
        if profile.is_absolute() and args == launch(Path("python"), profile)["args"]:
            return profile
    raise ValueError("无法确认原有只读配置，未切换接入。")


def register_codex(path, launcher, *, snapshot=None):
    """Only replace our unchanged section. Never rewrite users' TOML from a dict."""
    original = path.read_bytes() if path.exists() else b""
    if snapshot is not None and original != snapshot:
        raise ValueError("安装期间客户端配置已变化，请重新运行。")
    text, config, _ = _registration(original)
    expected = dict(config.get("mcp_servers", {}))
    expected.pop("cognivault", None)
    if launcher:
        entry = {**launcher, "enabled": True, "required": False, "startup_timeout_sec": 120,
                 "tool_timeout_sec": 90, "default_tools_approval_mode": "writes"}
        body = "[mcp_servers.cognivault]\n" + "".join(
            f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in entry.items())
        text += "\n" + BEGIN + hashlib.sha256(body.encode()).hexdigest() + "\n" + body + END + "\n"
        expected["cognivault"] = entry
    candidate = tomllib.loads(text)
    if candidate.get("mcp_servers", {}) != expected or (
            {k:v for k,v in config.items() if k != "mcp_servers"} !=
            {k:v for k,v in candidate.items() if k != "mcp_servers"}):
        raise ValueError("Codex 配置冲突，未修改。")
    if text.encode() != original:
        atomic(path, text.encode(), previous=original)


def resolve_profile(home, requested, version):
    path = requested if requested is not None else home / "profile.toml"
    if not path.is_absolute():
        raise ValueError("请使用配置文件的绝对路径。")
    if requested is None and not path.exists():
        with path.open("x", encoding="utf8") as f:
            f.write(f'[gateway]\nversion = "{version}"\n\n'
                    '[study]\nbackend = "not_configured"\n\n'
                    '[history]\nbackend = "not_configured"\n\n'
                    '[assets]\nbackend = "not_configured"\n\n'
                    '[permissions]\ncapabilities = ["read"]\n')
    with path.open("rb") as f:
        config = tomllib.load(f)
    capabilities = config.get("permissions", {}).get("capabilities", ["read"])
    if not isinstance(capabilities, list) or "read" not in capabilities:
        raise ValueError("指定配置未授予读取能力。")
    return path


def export_hosts(home, launcher):
    # JSON is also a YAML document. Fragments never include the profile contents.
    hermes = dict(launcher, enabled=True, timeout=90, connect_timeout=120, sampling={"enabled": False})
    for name, section, entry in (("hermes.yaml", "mcp_servers", hermes),
                                 ("workbuddy.json", "mcpServers", launcher)):
        text = json.dumps({section: {"cognivault": entry}}, ensure_ascii=False, indent=2)
        atomic(home / name, (text + "\n").encode())


def build_id(*, semantic=False):
    digest = hashlib.sha256()
    if semantic:
        digest.update(b"extra:semantic\0")
    for p in [PROJECT / "uv.lock", PROJECT / "pyproject.toml", *sorted((PROJECT / "src").rglob("*"))]:
        if p.suffix not in {".py", ".md", ".mjs", ".lock", ".toml"} or not p.is_file():
            continue
        digest.update(p.relative_to(PROJECT).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(p.read_bytes()).digest())
    return digest.hexdigest()[:20]


def _windows_path_limit():
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            if winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1:
                return None
    except OSError:
        pass
    return 260


def prepare_runtime(home, uv, version, *, semantic=False):
    # Keep the last working environment until a new build passes its import probe.
    key = build_id(semantic=semantic)
    env_dir = home / "versions" / key
    # jsonschema scans this subtree on MCP import, even before starting a server.
    schema = env_dir / "Lib/site-packages/jsonschema_specifications/schemas/draft202012/vocabularies/unevaluated"
    limit = _windows_path_limit()
    if limit and len(str(schema).encode("utf-16-le")) // 2 >= limit:
        raise ValueError("用户安装路径过长，请使用较短的本地应用目录，或在短路径下用 install.cmd 安装项目版。")
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    marker = env_dir / "cognivault.ready"
    if not marker.is_file() or not python.is_file():
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(env_dir), UV_LINK_MODE="copy")
        env.pop("VIRTUAL_ENV", None)
        subprocess.run([uv, "sync", "--project", str(PROJECT), "--python", "3.11",
                        "--locked", "--no-editable", "--reinstall-package", "cognivault",
                        *(["--extra", "semantic"] if semantic else [])],
                       env=env, cwd=PROJECT, check=True, timeout=1200)
    # The first import can populate many bytecode caches on Windows. Complete
    # it before registering a host, which has a much shorter startup budget.
    try:
        probe = subprocess.run([
            str(python), "-I", "-X", "utf8", "-c",
            "import json; from cognivault.transports.mcp_stdio import create_mcp_server; "
            "from cognivault.runtime_identity import startup_identity; "
            + ("import numpy, onnxruntime, tokenizers; " if semantic else "")
            + "print(json.dumps(startup_identity()))"],
            check=True, cwd=home, timeout=240, stdout=subprocess.PIPE, encoding="utf8")
    except subprocess.TimeoutExpired:
        raise ValueError("运行环境首次启动自检超时，未切换客户端注册。请在系统负载降低后重试。") from None
    # Compare with the source selected by the installer, not the installed interpreter.
    import runpy
    expected = runpy.run_path(str(PROJECT / "src/cognivault/runtime_identity.py"))
    code = expected["startup_identity"]()["startup_code_sha256"]
    observed = json.loads(probe.stdout)
    if (not code or not isinstance(observed, dict)
            or observed.get("package_version") != version
            or observed.get("startup_code_sha256") != code):
        raise ValueError("安装包版本或运行代码与源码不一致，未切换客户端注册。")
    if build_id(semantic=semantic) != key:
        raise ValueError("安装期间源码发生变化，请重新运行。")
    if not marker.is_file():
        atomic(marker, key.encode())
    return python


def validate_profile(python, profile):
    """Use the selected runtime's parser before switching any registrations."""
    try:
        subprocess.run([
            str(python), "-I", "-X", "utf8", "-c",
            "import sys; from pathlib import Path; "
            "from cognivault.runtime import load_gateway_from_config; "
            "load_gateway_from_config(Path(sys.argv[1]), read_only=True)",
            str(profile),
        ], check=True, timeout=60, cwd=profile.parent, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("新运行环境无法加载只读配置。请检查后端、绝对路径和权限，原注册未切换。") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--host", choices=["codex", "none"], default="codex")
    parser.add_argument("--profile", type=Path, help="Existing, explicitly shared local TOML profile")
    parser.add_argument("--semantic", action="store_true", help="Include optional local inference libraries")
    parser.add_argument("--disconnect-codex", action="store_true")
    opt = parser.parse_args()
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    if not codex.is_absolute():
        raise ValueError("CODEX_HOME 必须是绝对路径。")
    if opt.disconnect_codex:
        register_codex(codex, None)
        print("已断开安装器管理的 Codex 用户级接入。")
        return
    base = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path.home() / ".local" / "share"
    home = base / "CogniVault" / "user"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    version = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf8"))["project"]["version"]
    snapshot = None
    requested = opt.profile
    if opt.host == "codex":
        snapshot = codex.read_bytes() if codex.exists() else b""
        _, _, entry = _registration(snapshot)
        if entry is not None and requested is None:
            requested = _managed_profile(entry)
    profile = resolve_profile(home, requested, version)
    with profile.open("rb") as stream:
        use_semantic = opt.semantic or tomllib.load(stream).get("study", {}).get("backend") == "semantic"
    python = prepare_runtime(home, opt.uv, version, semantic=use_semantic)
    validate_profile(python, profile)
    entry = launch(python, profile)
    if opt.host == "codex":
        register_codex(codex, entry, snapshot=snapshot)
        print("Codex 用户级只读接入已配置。请在新会话调用 health_report 核验实际版本。")
    export_hosts(home, entry)
    print(f"CogniVault {version} 已安装。Hermes 与 WorkBuddy 接入片段位于 {home}")
    if requested is None:
        print("使用独立 profile.toml，首次安装默认未连接个人资料。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, AttributeError, subprocess.SubprocessError) as exc:
        print("用户安装未完成，请检查依赖、权限、配置格式和已有同名注册。", file=sys.stderr)
        if type(exc) is ValueError:
            print(str(exc), file=sys.stderr)
        sys.exit(1)

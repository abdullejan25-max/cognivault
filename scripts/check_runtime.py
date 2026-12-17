"""Compare the active Host's health_report on stdin to this checkout, offline."""
import argparse
import json
from pathlib import Path
import re
import sys
import tomllib

PROJECT = Path(__file__).resolve().parents[1]


VERSION = re.compile(r"[0-9]{1,8}(\.[0-9]{1,8}){2}")


def project_check(root, health):
    """Inspect only the explicitly named checkout. Never run a configured command."""
    from cognivault.runtime_identity import source_fingerprint

    unknown = {"project_status": "UNVERIFIED"}
    try:
        if health["ok"] is not True:
            return unknown
        observed = health["runtime"]["startup_source_sha256"]
        if not re.fullmatch("[0-9a-f]{64}", observed):
            return unknown
        root = root.resolve(strict=True)
        config = tomllib.loads((root / ".codex/config.toml").read_text("utf8"))
        server = config["mcp_servers"]["cognivault"]
        if (server["enabled"] is not True or Path(server["command"]).name.lower() not in {"uv", "uv.exe"}
                or Path(server["cwd"]) != root or Path(server["env"]["PYTHONPATH"]) != root / "src"
                or server["args"] != ["run", "--no-sync", "--project", root.as_posix(), "python",
                                     "-m", "cognivault.transports.mcp_stdio", "--config",
                                     (root / "config.local.toml").as_posix()]):
            return unknown
        project = tomllib.loads((root / "pyproject.toml").read_text("utf8"))["project"]
        if project["name"] != "cognivault" or not VERSION.fullmatch(project["version"]):
            return unknown
        fingerprint = source_fingerprint(root / "src/cognivault")
        if not fingerprint:
            return unknown
        status = ("PROJECT_MATCHES_RUNNING_PYTHON" if observed == fingerprint
                  else "PROJECT_DIFFERS_FROM_RUNNING_PYTHON")
        return {"project_status": status, "project_version": project["version"]}
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return unknown


def compare(health, version, expected_code):
    """Never echo untrusted fields, local paths or arbitrary version text."""
    result = {"status": "UNVERIFIED", "expected_version": version}
    if not isinstance(health, dict) or health.get("ok") is not True:
        return result
    runtime = health.get("runtime")
    if not isinstance(runtime, dict):
        return result
    actual = runtime.get("package_version")
    if not isinstance(actual, str) or not VERSION.fullmatch(actual):
        return result
    result["running_version"] = actual
    observed = runtime.get("startup_code_sha256")
    if version != actual:
        result["status"] = "VERSION_MISMATCH"
    elif (expected_code and isinstance(observed, str)
          and re.fullmatch("[0-9a-f]{64}", observed)):
        result["status"] = "MATCH" if expected_code == observed else "CODE_MISMATCH"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="Check the project opened in Codex")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(PROJECT / "src"))
    from cognivault.runtime_identity import startup_identity

    version = tomllib.loads((PROJECT / "pyproject.toml").read_text("utf8"))["project"]["version"]
    try:
        raw = sys.stdin.buffer.read(65537)
        health = json.loads(raw) if len(raw) <= 65536 else None
    except (ValueError, RecursionError):
        health = None
    report = compare(health, version, startup_identity()["startup_code_sha256"])
    if args.project:
        report.update(project_check(args.project, health))
    print(json.dumps(report))
    return {"MATCH": 0, "UNVERIFIED": 2}.get(report["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())

"""Freeze the public wire shapes from the released 0.14 wheel, not SDK prose."""
from hashlib import sha256
import json
from pathlib import Path

import anyio
from mcp.shared.memory import create_connected_server_and_client_session

from cognivault.runtime import load_gateway_from_config
from cognivault.transports.mcp_stdio import create_mcp_server


def canonical(value):
    # Required lists can be generated from sets. Do not normalize other lists
    # (in particular, the order in a tuple schema may be significant).
    if isinstance(value, dict):
        return {k: sorted(v) if k == "required" and isinstance(v, list) else canonical(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


async def manifest(root):
    profile = root / "previous.toml"
    path = root.as_posix()
    profile.write_text(f'''[gateway]
version="0.14.0"
[study]
backend="semantic"
root="{path}"
model_dir="{path}/model"
sources=["lesson.md"]
[history]
backend="sqlite"
database="{path}/history.db"
migration_inbox="{path}/inbox"
[assets]
backend="sqlite"
root="{path}/assets"
database="{path}/documents.db"
ingest_root="{path}/input"
[memory]
backend="sqlite"
database="{path}/memory.db"
[recovery]
root="{path}/recovery"
[permissions]
capabilities=["admin","read","write","ingest","projection"]
''', encoding="utf8")
    result = {}
    for mode in ("admin", "read_only"):
        gateway = load_gateway_from_config(profile, read_only=mode == "read_only")
        server = create_mcp_server(gateway)
        async with create_connected_server_and_client_session(server) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == len({t.name for t in tools})
            result[mode] = {}
            for t in tools:
                shape = [t.inputSchema, t.outputSchema, t.annotations.readOnlyHint,
                         t.annotations.destructiveHint, t.annotations.openWorldHint]
                data = json.dumps(canonical(shape), sort_keys=True, separators=(",", ":"))
                result[mode][t.name] = sha256(data.encode()).hexdigest()
                if mode == "read_only":
                    assert t.annotations.readOnlyHint is True
            resources = (await client.list_resources()).resources
            templates = (await client.list_resource_templates()).resourceTemplates
            prompts = (await client.list_prompts()).prompts
            result[mode + "_resources"] = {str(r.uri): r.mimeType for r in resources}
            result[mode + "_templates"] = {t.uriTemplate: t.mimeType for t in templates}
            result[mode + "_prompts"] = {p.name: [a.name for a in p.arguments or []] for p in prompts}
    return result


def test_public_contract_matches_previous_wheel(tmp_path):
    baseline = Path(__file__).parent / "fixtures" / "public-mcp-0.14.json"
    assert anyio.run(manifest, tmp_path) == json.loads(baseline.read_text(encoding="utf8"))

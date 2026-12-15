"""Compose the local Gateway only from an explicitly supplied TOML file."""

from pathlib import Path
from dataclasses import replace
import re
import shutil
import tomllib

from .adapters.history import NotConfiguredHistoryBackend, SQLiteHistoryBackend
from .adapters.documents import SQLiteDocumentStore
from .adapters.qmd_snapshot import QmdSnapshotSources, create_disposable_qmd_runtime
from .adapters.study_qmd import QmdStudyBackend
from .config import AppConfig
from .gateway import Gateway
from .adapters.memory import SQLiteMemoryStore


def load_gateway_from_config(config_file: Path, *, read_only: bool = False) -> Gateway:
    """Read local configuration without creating any runtime state or running QMD."""
    with Path(config_file).open("rb") as stream:
        raw = tomllib.load(stream)
    try:
        version = raw["gateway"]["version"]
        study = raw["study"]
        history_config = raw["history"]
        history = history_config["backend"]
    except (KeyError, TypeError):
        raise ValueError("Invalid local configuration") from None
    if (type(version) is not str or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is None
            or type(study) is not dict or history not in {"not_configured", "sqlite"}):
        raise ValueError("Invalid local configuration")
    if study.get("backend") == "semantic":
        if (set(study) != {"backend", "root", "model_dir", "sources"}
                or type(study["root"]) is not str or type(study["model_dir"]) is not str):
            raise ValueError("Invalid semantic Study configuration")
        root, collection, qmd_version = study["root"], "studyvault", "2.8.3"
    elif study == {"backend": "not_configured"}:
        root, collection, qmd_version = None, "studyvault", "2.8.3"
    else:
        root = study.get("root")
        collection = study.get("qmd_collection")
        qmd_version = study.get("qmd_version")
        if (study.get("backend") not in (None, "qmd")
                or any(type(value) is not str or not value for value in (root, collection, qmd_version))
                or not Path(root).is_absolute() or collection != "studyvault" or qmd_version != "2.8.3"):
            raise ValueError("Invalid local configuration")

    if history == "sqlite":
        database = history_config.get("database")
        migration_inbox = history_config.get("migration_inbox")
        if set(history_config) - {"backend", "database", "migration_inbox"} \
                or not {"backend", "database"} <= set(history_config) \
                or type(database) is not str or not database or not Path(database).is_absolute():
            raise ValueError("Invalid local configuration")
        if migration_inbox is not None and (type(migration_inbox) is not str or not migration_inbox
                                            or not Path(migration_inbox).is_absolute()):
            raise ValueError("Invalid local configuration")
        history_backend = SQLiteHistoryBackend(Path(database))
        history_database = Path(database)
    else:
        if set(history_config) != {"backend"}:
            raise ValueError("Invalid local configuration")
        history_backend = NotConfiguredHistoryBackend()
        history_database = None
        migration_inbox = None

    assets_config = raw.get("assets", {"backend": "not_configured"})
    if type(assets_config) is not dict:
        raise ValueError("Invalid local configuration")
    if assets_config.get("backend") == "sqlite":
        asset_root = assets_config.get("root")
        asset_database = assets_config.get("database")
        ingest_root = assets_config.get("ingest_root")
        if set(assets_config) - {"backend", "root", "database", "ingest_root"} \
                or not {"backend", "root", "database"} <= set(assets_config) \
                or type(asset_root) is not str or type(asset_database) is not str \
                or not asset_root or not asset_database \
                or not Path(asset_root).is_absolute() or not Path(asset_database).is_absolute():
            raise ValueError("Invalid local configuration")
        if ingest_root is not None and (type(ingest_root) is not str or not ingest_root
                                        or not Path(ingest_root).is_absolute()):
            raise ValueError("Invalid local configuration")
        document_store = SQLiteDocumentStore(Path(asset_root), Path(asset_database))
    elif assets_config == {"backend": "not_configured"}:
        asset_root = None
        asset_database = None
        ingest_root = None
        document_store = None
    else:
        raise ValueError("Invalid local configuration")

    memory_cfg = raw.get("memory", {"backend": "not_configured"})
    if type(memory_cfg) is not dict:
        raise ValueError("Invalid local configuration")
    if memory_cfg == {"backend": "not_configured"}:
        memory_database = None
    elif set(memory_cfg) == {"backend", "database"} and memory_cfg.get("backend") == "sqlite" \
            and type(memory_cfg.get("database")) is str and Path(memory_cfg["database"]).is_absolute():
        memory_database = Path(memory_cfg["database"])
    else:
        raise ValueError("Invalid local configuration")

    if memory_database is not None:
        # Validate before returning a runtime; never share schema/audit files across stores.
        memory_store = SQLiteMemoryStore(memory_database)
        memory_store._validate_path()
        if any(memory_database.resolve() == Path(other).resolve() for other in (history_database, asset_database) if other is not None):
            raise ValueError("Memory database must be separate from other stores")

    permissions = raw.get("permissions", {"capabilities": ["read"]})
    if type(permissions) is not dict or set(permissions) != {"capabilities"}:
        raise ValueError("Invalid local configuration")
    configured_capabilities = permissions["capabilities"]
    if type(configured_capabilities) is not list or any(type(item) is not str for item in configured_capabilities) \
            or len(set(configured_capabilities)) != len(configured_capabilities) \
            or not set(configured_capabilities) <= {"read", "write", "ingest", "projection", "admin"}:
        raise ValueError("Invalid local configuration")

    # A shared user registration may only narrow a project's existing grant.
    if read_only:
        if "read" not in configured_capabilities:
            raise ValueError("This profile does not grant read access")
        configured_capabilities = ["read"]

    config = AppConfig(version, Path(root) if root else None, collection, qmd_version, history_database,
                       Path(asset_root) if asset_root else None,
                       Path(asset_database) if asset_database else None,
                       Path(ingest_root) if ingest_root else None,
                       Path(migration_inbox) if migration_inbox else None)
    config = replace(config, memory_database=memory_database)
    recovery = raw.get("recovery")
    if recovery is not None:
        if type(recovery) is not dict or "root" not in recovery \
                or set(recovery)-{"root","sidecar_root","exclude_sidecar_paths","include_study"}:
            raise ValueError("Invalid local configuration")
        paths=[recovery.get(k) for k in ("root","sidecar_root")]
        exclusions=recovery.get("exclude_sidecar_paths",[])
        include_study=recovery.get("include_study",True)
        if type(include_study) is not bool:
            raise ValueError("Invalid local configuration")
        if any(p is not None and (type(p) is not str or not p or not Path(p).is_absolute()) for p in paths) \
                or paths[0] is None or type(exclusions) is not list \
                or any(type(p) is not str or not p or len(p)>500 or "\\" in p or ":" in p
                       or any(ord(c)<32 for c in p) or any(c in {"",".",".."} for c in p.split("/")) for p in exclusions):
            raise ValueError("Invalid local configuration")
        config=replace(config,recovery_root=Path(paths[0]),recovery_sidecar_root=Path(paths[1]) if paths[1] else None,
                       recovery_sidecar_exclusions=tuple(exclusions),gateway_config_file=Path(config_file).resolve(),
                       recovery_include_study=include_study)
    runtime_raw = study.get("qmd_runtime")
    if study.get("backend") == "semantic":
        from .adapters.study_semantic import SemanticStudyBackend
        study_backend = SemanticStudyBackend(Path(root), Path(study["model_dir"]), study["sources"])
        qmd_discoverable = lambda: False
    elif root is None:
        study_backend = None
        qmd_discoverable = lambda: False
    elif runtime_raw is None:
        executable = study.get("qmd_executable")
        if type(executable) is not str or not executable:
            raise ValueError("Invalid local configuration")
        study_backend = QmdStudyBackend(
            config, qmd_executable=executable, approved_qmd_version=qmd_version
        )
        qmd_discoverable = lambda: shutil.which(executable) is not None
    else:
        if not isinstance(runtime_raw, dict):
            raise ValueError("Invalid local configuration")
        try:
            sources = QmdSnapshotSources(
                node_executable=Path(runtime_raw["node_executable"]),
                cli_entrypoint=Path(runtime_raw["cli_entrypoint"]),
                source_config=Path(runtime_raw["config"]),
                source_index=Path(runtime_raw["index"]),
            )
        except (KeyError, TypeError):
            raise ValueError("Invalid local configuration") from None
        if any(not path.is_absolute() for path in (
            sources.node_executable, sources.cli_entrypoint, sources.source_config, sources.source_index,
        )):
            raise ValueError("Invalid local configuration")
        config=replace(config,qmd_snapshot_config=sources.source_config,qmd_snapshot_index=sources.source_index)
        study_backend = QmdStudyBackend(
            config,
            runtime_provider=lambda: create_disposable_qmd_runtime(sources),
        )
        qmd_discoverable = lambda: (
            sources.node_executable.is_file() and sources.cli_entrypoint.is_file()
        )
    if memory_database is not None:
        # SQLite owns auxiliary file names as well as the main database name.
        protected_databases = [history_database, asset_database, config.qmd_snapshot_index]
        if config.recovery_sidecar_root is not None:
            protected_databases.append(config.recovery_sidecar_root / "ledger.sqlite3")
        def sqlite_paths(path):
            return {Path(str(path) + suffix).resolve() for suffix in ("", "-journal", "-wal", "-shm")}
        memory_paths = sqlite_paths(memory_database)
        if any(memory_paths & sqlite_paths(other) for other in protected_databases if other is not None):
            raise ValueError("Memory database overlaps another SQLite store")
    return Gateway(
        config,
        study_backend,
        history_backend,
        qmd_discoverable=qmd_discoverable,
        document_store=document_store,
        memory_store=SQLiteMemoryStore(memory_database) if memory_database else None,
        capabilities=frozenset(configured_capabilities),
    )

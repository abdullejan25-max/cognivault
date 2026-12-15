"""Memory initialization and offline verification work without proposal services."""
from pathlib import Path
import subprocess
import sys

from cognivault.adapters.memory import SQLiteMemoryStore


def test_first_deployment_does_not_require_candidate_or_gateway_services(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "cognivault.memory_candidates", None)
    monkeypatch.setitem(sys.modules, "cognivault.memory_service", None)
    store = SQLiteMemoryStore(tmp_path / "synthetic.db")
    assert store.initialize()["initialized"]
    report = store.verify_integrity()
    assert report["verified"] and report["candidate_schema"] == "present"


def test_offline_integrity_can_validate_approved_candidate_without_services(tmp_path, monkeypatch):
    from test_evidence_bundle import scenario
    from test_memory_candidates import propose

    gateway, ref, *_ = scenario(tmp_path)
    candidate = propose(gateway, ref, predicate="long_term_goal")
    gateway.capabilities |= {"admin"}
    gateway.review_memory_candidate(candidate["candidate_id"], "approve", "Checked the synthetic original")
    gateway.commit_memory_candidate(candidate["candidate_id"])
    monkeypatch.setitem(sys.modules, "cognivault.memory_candidates", None)
    monkeypatch.setitem(sys.modules, "cognivault.memory_service", None)
    report = gateway.memory_store.verify_integrity()
    assert report["verified"] and report["candidate_schema"] == "present"
    assert report["checked_versions"] == report["versions"] >= 2


def test_candidate_reader_and_integrity_do_not_import_concrete_store(tmp_path):
    # A cold interpreter exposes imports hidden by other tests' module caches.
    code = """
import sqlite3, sys
from contextlib import closing
sys.path.insert(0, sys.argv[1])
sys.modules["cognivault.adapters.memory"] = None
from cognivault.adapters import memory_integrity
from cognivault import memory_candidates, memory_service
from cognivault.contracts import GatewayError

with closing(sqlite3.connect(":memory:")) as con:
    memory_candidates.schema(con)
    try:
        memory_candidates.read(con, "candidate:" + "a" * 32)
    except GatewayError as exc:
        assert exc.code == "RESOURCE_NOT_FOUND"
    else:
        raise AssertionError("candidate unexpectedly present")
"""
    src = Path(__file__).resolve().parents[1] / "src"
    result = subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", code, str(src)],
                            capture_output=True, cwd=tmp_path, timeout=30)
    assert result.returncode == 0, result.stderr.decode("utf8", errors="replace")

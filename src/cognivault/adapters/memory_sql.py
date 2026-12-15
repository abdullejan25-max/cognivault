"""Schema and record projection shared by Memory writes and offline integrity checks."""
import json
import sqlite3

from ..memory_contracts import target_guard
from ..provenance import ensure_provenance_schema, get_provenance


def ensure_memory_schema(con: sqlite3.Connection) -> None:
    con.executescript("""
            CREATE TABLE IF NOT EXISTS memory_facts(
                memory_id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                predicate TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_versions(
                memory_id TEXT NOT NULL REFERENCES memory_facts(memory_id),
                version INTEGER NOT NULL CHECK(version > 0),
                value TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('active', 'retired')),
                source_refs TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                PRIMARY KEY(memory_id, version)
            );
            CREATE TABLE IF NOT EXISTS memory_assessments(
                memory_id TEXT NOT NULL, version INTEGER NOT NULL,
                epistemic_status TEXT NOT NULL CHECK(epistemic_status IN ('unverified','verified','inference')),
                verification_note TEXT, PRIMARY KEY(memory_id, version),
                FOREIGN KEY(memory_id, version) REFERENCES memory_versions(memory_id, version)
            );
            CREATE TRIGGER IF NOT EXISTS memory_assessments_no_update
                BEFORE UPDATE ON memory_assessments BEGIN SELECT RAISE(ABORT,'immutable assessment'); END;
            CREATE TRIGGER IF NOT EXISTS memory_assessments_no_delete
                BEFORE DELETE ON memory_assessments BEGIN SELECT RAISE(ABORT,'immutable assessment'); END;
            CREATE INDEX IF NOT EXISTS memory_fact_slot ON memory_facts(subject, predicate);
            CREATE TABLE IF NOT EXISTS memory_requests(
                idempotency_key TEXT PRIMARY KEY,
                request_sha256 TEXT NOT NULL,
                memory_id TEXT NOT NULL,
                version INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS operation_audit(
                audit_id INTEGER PRIMARY KEY,
                operation TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                outcome TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS memory_facts_no_update
                BEFORE UPDATE ON memory_facts BEGIN SELECT RAISE(ABORT,'immutable memory identity'); END;
            CREATE TRIGGER IF NOT EXISTS memory_facts_no_delete
                BEFORE DELETE ON memory_facts BEGIN SELECT RAISE(ABORT,'immutable memory identity'); END;
            CREATE TRIGGER IF NOT EXISTS memory_versions_no_update
                BEFORE UPDATE ON memory_versions BEGIN SELECT RAISE(ABORT,'immutable memory evidence'); END;
            CREATE TRIGGER IF NOT EXISTS memory_versions_no_delete
                BEFORE DELETE ON memory_versions BEGIN SELECT RAISE(ABORT,'immutable memory evidence'); END;
        """)
    ensure_provenance_schema(con, "memory", backfill=False)

def ensure_candidate_schema(con: sqlite3.Connection) -> None:
    con.executescript("""
        CREATE TABLE IF NOT EXISTS memory_candidates(
            candidate_id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL,
            payload TEXT NOT NULL, proposed_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS memory_candidate_reviews(
            candidate_id TEXT PRIMARY KEY REFERENCES memory_candidates(candidate_id),
            decision TEXT NOT NULL, note TEXT NOT NULL, resolution TEXT NOT NULL,
            reviewed_at TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS candidates_no_update BEFORE UPDATE ON memory_candidates
            BEGIN SELECT RAISE(ABORT,'immutable candidate'); END;
        CREATE TRIGGER IF NOT EXISTS candidates_no_delete BEFORE DELETE ON memory_candidates
            BEGIN SELECT RAISE(ABORT,'immutable candidate'); END;
        CREATE TRIGGER IF NOT EXISTS candidate_reviews_no_update BEFORE UPDATE ON memory_candidate_reviews
            BEGIN SELECT RAISE(ABORT,'immutable review'); END;
        CREATE TRIGGER IF NOT EXISTS candidate_reviews_no_delete BEFORE DELETE ON memory_candidate_reviews
            BEGIN SELECT RAISE(ABORT,'immutable review'); END;
    """)


def read_record(con: sqlite3.Connection, memory_id: str, version: int | None = None) -> dict | None:
    query = (
        "SELECT f.memory_id, f.subject, f.predicate, f.created_at, "
        "v.version, v.value, v.state, v.source_refs, v.recorded_at "
        "FROM memory_facts f JOIN memory_versions v USING(memory_id) "
        "WHERE f.memory_id=? "
    )
    if version is None:
        query += "AND v.version=(SELECT MAX(version) FROM memory_versions WHERE memory_id=f.memory_id)"
        args = (memory_id,)
    else:
        query += "AND v.version=?"
        args = (memory_id, version)
    row = con.execute(query, args).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["source_refs"] = json.loads(result["source_refs"])
    # Read old PR 10 databases without migration or modifying schema.
    assessment = None
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='memory_assessments'").fetchone():
        assessment = con.execute("SELECT epistemic_status,verification_note FROM memory_assessments "
                                 "WHERE memory_id=? AND version=?", (memory_id, result["version"])).fetchone()
    result["epistemic_status"] = assessment[0] if assessment else "unverified"
    result["verification_note"] = assessment[1] if assessment else None
    result["verification_trust"] = "reported" if result["epistemic_status"] == "verified" else "unavailable"
    result["evidence_verified"] = False
    result["write_provenance"] = get_provenance(con, "memory", memory_id, result["version"])
    result["target_guard"] = target_guard(result)
    return result

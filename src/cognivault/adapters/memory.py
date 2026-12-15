"""Append-only durable assertions; the Gateway resolves evidence and permissions."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4

from ..contracts import GatewayError
# Retain the historical adapter exports for existing callers and old receipts.
from ..memory_contracts import (
    MEMORY_ID, REQUEST_KEY, EVIDENCE_ID as EVIDENCE_ID, RECORD_HASH as RECORD_HASH,
    invalid_memory as _invalid, normalized, payload_digest as _digest,
    target_guard as target_guard, validate_assessment, validate_references as _references,
    validate_target_guard, validate_text as _text,
)
from ..provenance import ReportedIdentity, insert_provenance, utc_now
from .documents import _path_has_reparse_point
from .memory_integrity import verify_integrity
from .memory_sql import ensure_candidate_schema, ensure_memory_schema, read_record


class SQLiteMemoryStore:
    """No automatic extraction. Only explicit writes with versioned source claims.

    Syntactically valid source references are stored as unverified claims; callers
    must not present them as independently validated evidence until a later
    cross-domain resolver verifies them.
    """

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)
        if not self.database_path.is_absolute() or ".." in self.database_path.parts \
                or any(":" in part for part in self.database_path.parts[1:]):
            raise ValueError("Memory database path must be absolute")

    def _connect(self, *, write: bool = False) -> sqlite3.Connection:
        self._validate_path()
        path = self.database_path
        try:
            # Even mode=ro can create WAL/shm files on its first SELECT. Memory
            # uses the default DELETE journal mode; reject externally converted
            # WAL files before opening SQLite, including on write operations.
            # SQLite header offsets 18/19 identify WAL read/write format (2).
            if path.exists():
                with path.open("rb") as stream:
                    header = stream.read(20)
                if len(header) >= 20 and 2 in header[18:20]:
                    raise GatewayError("STORAGE_UNAVAILABLE", "WAL Memory storage is unsupported")
            if write:
                con = sqlite3.connect(path, timeout=5)
            else:
                con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
            con.create_function("cv_normalized", 1, normalized, deterministic=True)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
            return con
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def initialize(self) -> dict:
        """Reserve a new namespace exclusively; never adopt an existing database.

        Failed creation deliberately leaves owned partial files for inspection.
        Authorization belongs to the Gateway, not this storage adapter.
        """
        self._validate_path()
        paths = [self.database_path, *(Path(str(self.database_path) + suffix)
                                      for suffix in ("-wal", "-shm", "-journal"))]
        descriptors = []
        owned = {}
        try:
            if any(os.path.lexists(path) for path in paths):
                raise GatewayError("CONFLICT", "Memory initialization requires an absent namespace")
            for path in paths:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR
                             | getattr(os, "O_BINARY", 0), 0o600)
                descriptors.append(fd)
                info = os.fstat(fd)
                owned[path] = (info.st_dev, info.st_ino)
            def check_owned(database_size=0):
                self._validate_path()
                for path, fd in zip(paths, descriptors):
                    expected_size = database_size if path == self.database_path else 0
                    for info in (os.fstat(fd), path.lstat()):
                        if ((info.st_dev, info.st_ino) != owned[path]
                                or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                                or info.st_size != expected_size):
                            raise GatewayError("STORAGE_UNAVAILABLE", "Memory initialization namespace changed")

            check_owned()
            # SQLite never opens the final namespace: even its first schema
            # statement could consume/delete a foreign journal swapped after a
            # path check. Keep all four O_EXCL descriptors through publication.
            with closing(sqlite3.connect(":memory:")) as con:
                self._schema(con)
                ensure_candidate_schema(con)
                con.commit()
                serialize = getattr(con, "serialize", None)
                if not callable(serialize):
                    raise GatewayError("STORAGE_UNAVAILABLE", "SQLite serialization is unavailable")
                data = serialize()
            if type(data) is not bytes or not data.startswith(b"SQLite format 3\x00"):
                raise GatewayError("STORAGE_UNAVAILABLE", "Memory initialization serialization failed")
            check_owned()
            remaining, published = memoryview(data), 0
            while remaining:
                check_owned(published)
                written = os.write(descriptors[0], remaining)
                if not 0 < written <= len(remaining):
                    raise GatewayError("STORAGE_UNAVAILABLE", "Memory initialization write failed")
                published += written
                remaining = remaining[written:]
                check_owned(published)
            os.fsync(descriptors[0])
            check_owned(len(data))
            # Never unlink reservations or failed partials by path: a raced
            # replacement belongs to somebody else and must remain untouched.
            return {"initialized": True, "deployment_kind": "first_deployment", "facts": 0, "versions": 0}
        except FileExistsError:
            raise GatewayError("CONFLICT", "Memory initialization requires an absent namespace") from None
        except (sqlite3.Error, OSError, NotImplementedError, AttributeError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory initialization failed; partial storage may remain") from None
        finally:
            for fd in descriptors:
                os.close(fd)

    def verify_integrity(self) -> dict:
        return verify_integrity(self)

    _schema = staticmethod(ensure_memory_schema)
    _record = staticmethod(read_record)
    _assessment = staticmethod(validate_assessment)

    @staticmethod
    def _audit(con: sqlite3.Connection, operation: str, memory_id: str) -> None:
        con.execute("INSERT INTO operation_audit(operation,resource_type,resource_id,occurred_at,outcome) "
                    "VALUES (?,'memory',?,?,'success')", (operation, memory_id, utc_now()))

    @staticmethod
    def _check_request(con: sqlite3.Connection, key: str, digest: str) -> dict | None:
        row = con.execute("SELECT request_sha256,memory_id,version FROM memory_requests "
                          "WHERE idempotency_key=?", (key,)).fetchone()
        if row is None:
            return None
        if row["request_sha256"] != digest:
            raise GatewayError("CONFLICT", "Memory request key conflicts")
        result = SQLiteMemoryStore._record(con, row["memory_id"], row["version"])
        if result is None:
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory record is unavailable")
        return {"memory": result, "reused": True}

    def create(self, subject: str, predicate: str, value: str,
               source_refs: list[str], idempotency_key: str,
               identity: ReportedIdentity | None = None, *,
               epistemic_status: str = "unverified", verification_note: str | None = None) -> dict:
        self._assessment(epistemic_status, verification_note)
        subject = _text(subject, 200)
        predicate = _text(predicate, 120)
        value = _text(value, 4000)
        refs = _references(source_refs)
        if type(idempotency_key) is not str or REQUEST_KEY.fullmatch(idempotency_key) is None:
            raise _invalid()
        payload = {"op": "create", "subject": subject, "predicate": predicate, "value": value, "source_refs": refs}
        if epistemic_status != "unverified" or verification_note is not None:
            payload.update(epistemic_status=epistemic_status, verification_note=verification_note)
        digest = _digest(payload)
        try:
            with closing(self._connect(write=True)) as con:
                self._schema(con)
                con.commit()  # Schema metadata must finish before the atomic fact transaction.
                with con:
                    con.execute("BEGIN IMMEDIATE")
                    existing = self._check_request(con, idempotency_key, digest)
                    if existing is not None:
                        return existing
                    rows = con.execute("SELECT f.memory_id FROM memory_facts f JOIN memory_versions v USING(memory_id) "
                                       "WHERE cv_normalized(f.subject)=cv_normalized(?) AND cv_normalized(f.predicate)=cv_normalized(?) AND v.state='active' AND v.version="
                                       "(SELECT MAX(version) FROM memory_versions WHERE memory_id=f.memory_id)",
                                       (subject, predicate)).fetchall()
                    if rows:
                        previous = self._record(con, rows[0]["memory_id"])
                        if len(rows) != 1 or not self._same(previous, value, refs, "active", epistemic_status, verification_note):
                            raise GatewayError("CONFLICT", "Memory assertion conflicts; revise the existing fact")
                        con.execute("INSERT INTO memory_requests VALUES (?,?,?,?)",
                                    (idempotency_key, digest, previous["memory_id"], previous["version"]))
                        return {"memory": previous, "reused": True}
                    mid = "memory:" + uuid4().hex
                    now = utc_now()
                    con.execute("INSERT INTO memory_facts VALUES (?,?,?,?)",
                                (mid, subject, predicate, now))
                    con.execute("INSERT INTO memory_versions VALUES (?,?,?,?,?,?)",
                                (mid, 1, value, "active", json.dumps(refs), now))
                    con.execute("INSERT INTO memory_assessments VALUES (?,?,?,?)", (mid, 1, epistemic_status, verification_note))
                    insert_provenance(con, record_type="memory", record_id=mid, version=1,
                                      data_origin="agent_generated", actor_type="external_client",
                                      source_refs=refs, identity=identity)
                    con.execute("INSERT INTO memory_requests VALUES (?,?,?,?)",
                                (idempotency_key, digest, mid, 1))
                    self._audit(con, "create_memory", mid)
                    return {"memory": self._record(con, mid, 1), "reused": False}
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def revise(self, memory_id: str, value: str, source_refs: list[str],
               expected_version: int, idempotency_key: str, *,
               retire: bool = False, identity: ReportedIdentity | None = None,
               epistemic_status: str = "unverified", verification_note: str | None = None,
               target_guard: dict | None = None) -> dict:
        self._assessment(epistemic_status, verification_note)
        if type(memory_id) is not str or MEMORY_ID.fullmatch(memory_id) is None \
                or type(expected_version) is not int or not 1 <= expected_version <= 1000000 \
                or type(retire) is not bool \
                or type(idempotency_key) is not str or REQUEST_KEY.fullmatch(idempotency_key) is None:
            raise _invalid()
        value = _text(value, 4000)  # For retirement, value is the reason, not a new active fact.
        refs = _references(source_refs)
        state = "retired" if retire else "active"
        payload = {"op": "revise", "memory_id": memory_id, "value": value, "source_refs": refs, "expected_version": expected_version, "state": state}
        # Legacy low-level callers remain readable/replayable. Gateway mutations
        # always require a guard; it is validated again inside the transaction.
        if target_guard is not None:
            target_guard = validate_target_guard(target_guard)
            if target_guard["memory_id"] != memory_id or target_guard["version"] != expected_version:
                raise GatewayError("CONFLICT", "Memory target binding conflicts")
            payload["target_guard"] = target_guard
        if epistemic_status != "unverified" or verification_note is not None:
            payload.update(epistemic_status=epistemic_status, verification_note=verification_note)
        digest = _digest(payload)
        try:
            with closing(self._connect(write=True)) as con:
                self._schema(con)
                con.commit()  # Schema metadata must finish before the atomic fact transaction.
                with con:
                    con.execute("BEGIN IMMEDIATE")
                    existing = self._check_request(con, idempotency_key, digest)
                    if existing is not None:
                        return existing
                    previous = self._record(con, memory_id)
                    if previous is None:
                        raise GatewayError("RESOURCE_NOT_FOUND", "Memory was not found")
                    if previous["version"] != expected_version or previous["state"] == "retired":
                        raise GatewayError("CONFLICT", "Memory version conflicts")
                    if target_guard is not None and previous["target_guard"] != target_guard:
                        raise GatewayError("CONFLICT", "Memory target binding conflicts")
                    if self._same(previous, value, refs, state, epistemic_status, verification_note):
                        con.execute("INSERT INTO memory_requests VALUES (?,?,?,?)", (idempotency_key, digest, memory_id, expected_version))
                        return {"memory": previous, "reused": True}
                    version = expected_version + 1
                    con.execute("INSERT INTO memory_versions VALUES (?,?,?,?,?,?)",
                                (memory_id, version, value, state, json.dumps(refs), utc_now()))
                    con.execute("INSERT INTO memory_assessments VALUES (?,?,?,?)", (memory_id, version, epistemic_status, verification_note))
                    provenance = previous["write_provenance"]
                    insert_provenance(con, record_type="memory", record_id=memory_id,
                                      version=version, data_origin="agent_generated",
                                      actor_type="external_client", source_refs=refs,
                                      identity=identity,
                                      supersedes_provenance_id=(provenance or {}).get("provenance_id"))
                    con.execute("INSERT INTO memory_requests VALUES (?,?,?,?)",
                                (idempotency_key, digest, memory_id, version))
                    self._audit(con, "retire_memory" if retire else "revise_memory", memory_id)
                    return {"memory": self._record(con, memory_id, version), "reused": False}
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def request(self, idempotency_key: str) -> dict:
        """Inspect the committed binding without replay, migration or audit writes."""
        if type(idempotency_key) is not str or REQUEST_KEY.fullmatch(idempotency_key) is None:
            raise _invalid()
        self._validate_path()
        if not self.database_path.exists():
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        try:
            with closing(self._connect()) as con:
                con.execute("BEGIN")
                if not con.execute("SELECT 1 FROM sqlite_master WHERE name='memory_requests'").fetchone():
                    raise GatewayError("RESOURCE_NOT_FOUND", "Memory request was not found")
                row = con.execute("SELECT idempotency_key,request_sha256,memory_id,version "
                                  "FROM memory_requests WHERE idempotency_key=?", (idempotency_key,)).fetchone()
                if row is None:
                    raise GatewayError("RESOURCE_NOT_FOUND", "Memory request was not found")
                memory = self._record(con, row["memory_id"], row["version"])
                if memory is None:
                    raise GatewayError("STORAGE_UNAVAILABLE", "Memory request record is unavailable")
                return {"request": dict(row), "memory": memory}
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def fetch(self, memory_id: str, version: int | None = None) -> dict:
        if type(memory_id) is not str or MEMORY_ID.fullmatch(memory_id) is None:
            raise _invalid()
        if version is not None and (type(version) is not int or not 1 <= version <= 1000000):
            raise _invalid()
        self._validate_path()
        if not self.database_path.exists():
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        try:
            with closing(self._connect()) as con:
                record = self._record(con, memory_id, version)
                if record is None:
                    raise GatewayError("RESOURCE_NOT_FOUND", "Memory was not found")
                return {"memory": record}
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def search(self, query: str, limit: int = 5, offset: int = 0) -> dict:
        query = _text(query, 500)
        if type(limit) is not int or not 1 <= limit <= 20 \
                or type(offset) is not int or not 0 <= offset <= 1000:
            raise _invalid()
        self._validate_path()
        if not self.database_path.exists():
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        try:
            with closing(self._connect()) as con:
                con.execute("BEGIN")  # Pin count, matches and records to one read snapshot.
                where = ("FROM memory_facts f JOIN memory_versions v USING(memory_id) "
                         "WHERE v.version=(SELECT MAX(version) FROM memory_versions "
                         "WHERE memory_id=f.memory_id) AND v.state='active' "
                         "AND (instr(lower(f.subject),lower(?))>0 OR "
                         "instr(lower(f.predicate),lower(?))>0 OR "
                         "instr(lower(v.value),lower(?))>0 OR instr(v.source_refs,?)>0)")
                params = (query, query, query, query)
                total = con.execute("SELECT COUNT(*) " + where, params).fetchone()[0]
                rows = con.execute("SELECT f.memory_id " + where +
                                   " ORDER BY v.recorded_at DESC, f.memory_id LIMIT ? OFFSET ?",
                                   (*params, limit, offset)).fetchall()
                return {"memories": [self._record(con, r["memory_id"]) for r in rows],
                        "total": total}
        except (sqlite3.Error, OSError):
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    @staticmethod
    def _same(record, value, refs, state, status, note):
        return (record["value"], sorted(record["source_refs"]), record["state"], record["epistemic_status"], record["verification_note"]) == (value, refs, state, status, note)

    def matching_slot(self, subject, predicate):
        """Bounded exact normalized slot lookup; no lexical prefilter."""
        self._validate_path()
        if not self.database_path.exists():
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        try:
            with closing(self._connect()) as con:
                con.execute("BEGIN")
                query = "FROM memory_facts f JOIN memory_versions v USING(memory_id) WHERE cv_normalized(f.subject)=cv_normalized(?) AND cv_normalized(f.predicate)=cv_normalized(?) AND v.state='active' AND v.version=(SELECT MAX(version) FROM memory_versions WHERE memory_id=f.memory_id)"
                total = con.execute("SELECT COUNT(*) " + query,(subject,predicate)).fetchone()[0]
                rows = con.execute("SELECT f.memory_id " + query + " ORDER BY f.memory_id LIMIT 20",(subject,predicate)).fetchall()
                return {"memories":[self._record(con,r[0]) for r in rows], "total":total}
        except sqlite3.Error:
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def versions(self, memory_id: str, limit: int = 5, offset: int = 0) -> dict:
        if type(memory_id) is not str or MEMORY_ID.fullmatch(memory_id) is None or type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or not 0 <= offset <= 1000:
            raise _invalid()
        self._validate_path()
        if not self.database_path.exists():
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        try:
            with closing(self._connect()) as con:
                con.execute("BEGIN")
                total = con.execute("SELECT COUNT(*) FROM memory_versions WHERE memory_id=?", (memory_id,)).fetchone()[0]
                if not total:
                    raise GatewayError("RESOURCE_NOT_FOUND", "Memory was not found")
                rows = con.execute("SELECT version FROM memory_versions WHERE memory_id=? ORDER BY version DESC LIMIT ? OFFSET ?", (memory_id, limit, offset)).fetchall()
                return {"versions": [self._record(con, memory_id, row[0]) for row in rows], "total": total, "has_more": offset + len(rows) < total}
        except sqlite3.Error:
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

    def _validate_path(self):
        path = self.database_path
        try:
            for candidate in (path, *(Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal"))):
                if _path_has_reparse_point(candidate.parent):
                    raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
                try:
                    info = candidate.lstat()
                except FileNotFoundError:
                    continue
                # DELETE journals may disappear while another connection commits.
                # Judge the leaf from one no-follow snapshot, not exists/is_file/stat.
                if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 \
                        or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
            if not path.parent.is_dir():
                raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable")
        except OSError:
            raise GatewayError("STORAGE_UNAVAILABLE", "Memory storage is unavailable") from None

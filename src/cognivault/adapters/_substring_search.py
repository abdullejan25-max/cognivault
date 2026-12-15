"""Bounded SQLite substring matching shared by Documents and Wrong Answers."""

from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
from time import monotonic

from ..contracts import GatewayError


MAX_SEARCH_OFFSET = 100_000
_MAX_TEXT_BYTES = 64 * 1024 * 1024
_MAX_VM_STEPS = 20_000_000
_TIMEOUT_SECONDS = 3
_REFRESH_BATCH_ROWS = 128


@dataclass(frozen=True)
class SubstringIndex:
    """An optional trigram prefilter. Identifiers/SQL here are adapter constants.

    Stable integer keys decouple FTS from the rowids of the original tables.
    Ordinary triggers mark changes even for older writers without Python UDFs.
    The read path includes pending keys and always rechecks the original text.
    """

    name: str
    table: str
    key: str
    text: str
    related: str | None = None

    @staticmethod
    def _supported(con: sqlite3.Connection) -> bool:
        return sqlite3.sqlite_version_info >= (3, 34, 0) and bool(con.execute(
            "SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0])

    def _state(self, con: sqlite3.Connection) -> str:
        """Only a complete set of change triggers can keep a prefilter current."""
        name = self.name
        objects = {tuple(row) for row in con.execute(
            "SELECT type, name, tbl_name FROM sqlite_master WHERE name GLOB ?", (name + "_*",))}
        if not objects:
            return "absent"
        required = {
            ("table", f"{name}_fts", f"{name}_fts"),
            ("table", f"{name}_keys", f"{name}_keys"),
            ("index", f"{name}_pending", f"{name}_keys"),
            ("trigger", f"{name}_{self.table}_insert", self.table),
        }
        if self.related:
            required.add(("trigger", f"{name}_{self.related}_insert", self.related))
        else:
            required.add(("trigger", f"{name}_delete", self.table))
            required.add(("trigger", f"{name}_update", self.table))
        return "ready" if required <= objects else "incomplete"

    def _install(self, con: sqlite3.Connection) -> None:
        # Use individual statements to keep schema, backfill and data atomic.
        name = self.name
        con.execute(f"CREATE VIRTUAL TABLE {name}_fts USING fts5("
                    "text, tokenize='trigram case_sensitive 1', columnsize=0)")
        con.execute(f"CREATE TABLE {name}_keys(id INTEGER PRIMARY KEY, "
                    "owner TEXT UNIQUE NOT NULL, pending TEXT DEFAULT 'upsert')")
        con.execute(f"CREATE INDEX {name}_pending ON {name}_keys(pending) WHERE pending IS NOT NULL")
        con.execute(f"INSERT INTO {name}_keys(owner) SELECT {self.key} FROM {self.table}")
        mark_changed = f"""
            INSERT INTO {name}_keys(owner) VALUES (new.{self.key})
            ON CONFLICT(owner) DO UPDATE SET pending='upsert';
        """
        for table in (self.table, self.related):
            if table:
                con.execute(f"""
                    CREATE TRIGGER {name}_{table}_insert AFTER INSERT ON {table}
                    BEGIN {mark_changed} END
                """)
        # OCR replaces chunks by deleting and then reinserting them. Wrong-answer
        # sources and analyses are immutable and only receive new rows.
        if not self.related:
            mark_deleted = f"UPDATE {name}_keys SET pending='delete' WHERE owner=old.{self.key};"
            con.execute(f"CREATE TRIGGER {name}_delete AFTER DELETE ON {self.table} "
                        f"BEGIN {mark_deleted} END")
            con.execute(f"CREATE TRIGGER {name}_update AFTER UPDATE ON {self.table} "
                        f"BEGIN {mark_deleted} {mark_changed} END")

    def refresh(self, con: sqlite3.Connection) -> None:
        """Called inside a regular write transaction, never from a search."""
        if not self._supported(con):
            return
        state = self._state(con)
        if state == "incomplete":
            # A missing trigger may already have lost changes. Never patch it
            # in place and accidentally start trusting stale entries again.
            return
        if state == "absent":
            self._install(con)
        name = self.name
        con.create_function("cv_fold", 1, str.casefold)
        con.execute(f"DELETE FROM {name}_fts WHERE rowid IN "
                    f"(SELECT id FROM {name}_keys WHERE pending='delete')")
        con.execute(f"DELETE FROM {name}_keys WHERE pending='delete'")
        # First use seeds all keys, but only fold and tokenize one batch per
        # write. Searches still check the original text for every pending key.
        ids = [row[0] for row in con.execute(f"""
            SELECT k.id FROM {name}_keys k JOIN {self.table} s ON s.{self.key} = k.owner
            WHERE k.pending='upsert' ORDER BY k.id LIMIT ?
        """, (_REFRESH_BATCH_ROWS,))]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        con.execute(f"""
            INSERT OR REPLACE INTO {name}_fts(rowid, text)
            SELECT k.id, cv_fold({self.text})
            FROM {name}_keys k JOIN {self.table} s ON s.{self.key} = k.owner
            WHERE k.id IN ({placeholders})
        """, ids)
        con.execute(f"UPDATE {name}_keys SET pending=NULL WHERE id IN ({placeholders})", ids)

    def candidates(self, con: sqlite3.Connection, words: list[str], params: list) -> str:
        phrases = [word for word in words if len(word) >= 3]
        if not phrases or not self._supported(con) or self._state(con) != "ready":
            return ""
        # Quoted phrases are literal, including punctuation and FTS operators.
        params.append(" AND ".join('"' + word.replace('"', '""') + '"' for word in phrases))
        return f""" IN (
            SELECT k.owner FROM {self.name}_fts(?) f JOIN {self.name}_keys k ON k.id=f.rowid
            UNION ALL SELECT owner FROM {self.name}_keys WHERE pending IS NOT NULL
        )"""


@contextmanager
def search_snapshot(con: sqlite3.Connection, words: list[str]):
    """Use one read snapshot and fail closed if an exact count exceeds budget."""
    deadline = monotonic() + _TIMEOUT_SECONDS
    steps = 0
    remaining = _MAX_TEXT_BYTES
    terms = sorted(set(words), key=len, reverse=True)

    def interrupted():
        nonlocal steps
        steps += 1000
        return steps > _MAX_VM_STEPS or remaining < 0 or monotonic() >= deadline

    def matches(text):
        nonlocal remaining
        remaining -= len(text.encode("utf-8"))
        if remaining < 0:
            return False
        folded = text.casefold()
        return all(word in folded for word in terms)

    try:
        # Limits are connection-local. The caller owns and closes this connection.
        con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 512 * 1024)
        con.set_progress_handler(interrupted, 1000)
        con.create_function("cv_matches", 1, matches)
        con.execute("BEGIN")
        yield
        if remaining >= 0 and monotonic() < deadline:
            return
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_INTERRUPT,
                                                          sqlite3.SQLITE_TOOBIG):
            raise GatewayError("STORAGE_UNAVAILABLE", "Local storage is unavailable") from None
    raise GatewayError("PAYLOAD_TOO_LARGE", "Search exceeds resource budget")


def search_page(con: sqlite3.Connection, hits: str, params: list, limit: int, offset: int,
                fetch: str) -> tuple[list[sqlite3.Row], int]:
    """Rank only integer row IDs, retaining the total even beyond the last hit.

    Both SQL fragments are internal. All user input is bound separately.
    """
    rows = con.execute(f"""
        WITH hits(id, position) AS ({hits})
        SELECT totals.n, page.id FROM (SELECT count(*) AS n FROM hits) AS totals
        LEFT JOIN hits AS page ON page.position BETWEEN ? AND ?
        ORDER BY page.position
    """, (*params, offset + 1, offset + limit)).fetchall()
    total = rows[0][0]
    ids = [row[1] for row in rows if row[1] is not None]
    if not ids:
        return [], total
    placeholders = ",".join("?" for _ in ids)
    return con.execute(fetch.format(ids=placeholders), ids).fetchall(), total

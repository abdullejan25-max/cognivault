"""Capacity and read-only upgrade behavior on invented local stores."""

from contextlib import closing
import sqlite3

import pytest

from cognivault.adapters import _substring_search as search
from cognivault.adapters.documents import DocumentInput, SQLiteDocumentStore
from cognivault.adapters.wrong_answers import SQLiteWrongAnswerStore
from cognivault.contracts import GatewayError


@pytest.fixture
def stores(tmp_path):
    docs = SQLiteDocumentStore(tmp_path, tmp_path / "search.sqlite")
    book, = docs.ingest_documents([DocumentInput(
        "Invented", "text/plain", 'Straße %"函_D\f填充内容'.encode())])
    wrong = SQLiteWrongAnswerStore(docs)
    wrong.register_source(book.uri, 'Straße %"函_D', "B", 1)
    wrong.register_source(book.uri, "填充内容", "B", 2)
    return docs, wrong


def test_page_past_end_retains_exact_total_and_offset_guard(stores):
    for store in stores:
        page = store.search('strasse %"函_ 函', offset=100_000)
        if isinstance(store, SQLiteDocumentStore):
            assert page.total == 1 and not page.items and not page.has_more
        else:
            assert page == ([], 1)
        for offset in (100_001, True, -1):
            with pytest.raises(GatewayError) as raised:
                store.search("函", offset=offset)
            assert raised.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("index", [0, 1])
def test_selective_substrings_use_index_before_text_budget(stores, monkeypatch, index):
    with closing(sqlite3.connect(":memory:")) as con:
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(text, tokenize='trigram')")
        except sqlite3.OperationalError:
            pytest.skip("SQLite lacks trigram support")
    monkeypatch.setattr(search, "_MAX_TEXT_BYTES", 20)
    store = stores[index]
    # The two rows together exceed the budget. Only the matching row fits.
    for query in ('TRASS 函', '%"函_', '函_D'):
        result = store.search(query)
        assert (result.total if index == 0 else result[1]) == 1
    with pytest.raises(GatewayError) as raised:
        store.search("函")
    assert raised.value.code == "PAYLOAD_TOO_LARGE"


def test_scope_precedes_scan_budget_and_failures_do_not_leak_partial_results(stores, monkeypatch):
    docs, wrong = stores
    monkeypatch.setattr(search, "_MAX_TEXT_BYTES", 20)
    assert docs.search("函", page_range=[1, 1]).total == 1
    assert docs.search("函", source_ids=["document://sha256/" + "0" * 64]).total == 0
    monkeypatch.setattr(search, "_TIMEOUT_SECONDS", 0)
    for store in (docs, wrong):
        with pytest.raises(GatewayError) as raised:
            store.search("STRASSE", limit=1)
        assert raised.value.code == "PAYLOAD_TOO_LARGE"


def test_unindexed_legacy_store_search_does_not_write_or_migrate(stores, tmp_path):
    legacy = SQLiteDocumentStore(tmp_path, tmp_path / "legacy.sqlite")
    with closing(sqlite3.connect(legacy.database_path)) as con:
        con.execute("ATTACH DATABASE ? AS existing", (str(stores[0].database_path),))
        for name in ("chunks", "documents", "pages", "wrong_sources", "wrong_analyses"):
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM existing.{name}")
        con.commit()
    before = legacy.database_path.read_bytes()
    assert legacy.search("STRASSE").total == 1
    assert SQLiteWrongAnswerStore(legacy).search("STRASSE")[1] == 1
    assert legacy.database_path.read_bytes() == before


def test_older_writer_changes_remain_searchable_before_and_after_refresh(stores):
    docs, wrong = stores
    source = wrong.search("strasse")[0][0]["source_id"]
    with closing(sqlite3.connect(docs.database_path)) as con:
        con.execute("UPDATE chunks SET text='Bridge' WHERE page_number=1")
        con.execute("DELETE FROM chunks WHERE page_number=2")
        con.execute("INSERT INTO wrong_analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("invented-analysis", source, 1, '{"reasoning":"Bridge"}',
                     "[]", "[]", 1, "agent_supplied", "2026-01-01T00:00:00Z"))
        con.commit()
    assert docs.search("Bridge").total == wrong.search("Bridge")[1] == 1
    new, = docs.ingest_documents([DocumentInput("Other", "text/plain", b"unrelated")])
    wrong.register_source(new.uri, "Other", "B", 1)
    assert docs.search("Bridge").total == wrong.search("Bridge")[1] == 1
    assert docs.search("strasse").total == docs.search("填充内容").total == 0


def test_incomplete_indexes_scan_original_text_and_leave_old_indexes_alone(stores):
    docs, wrong = stores
    source = wrong.search("strasse")[0][0]["source_id"]
    with closing(sqlite3.connect(docs.database_path)) as con:
        if not search.SubstringIndex._supported(con):
            pytest.skip("SQLite lacks trigram support")
        con.execute("DROP TRIGGER chunk_search_update")
        con.execute("DROP TRIGGER wrong_search_wrong_analyses_insert")
        con.execute("UPDATE chunks SET text='MissedChange' WHERE page_number=1")
        con.execute("INSERT INTO wrong_analyses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("invented-analysis", source, 1, '{"reasoning":"MissedChange"}',
                     "[]", "[]", 1, "agent_supplied", "2026-01-01T00:00:00Z"))
        con.commit()
        assert docs.search("MissedChange").total == wrong.search("MissedChange")[1] == 1
        new, = docs.ingest_documents([DocumentInput("Other", "text/plain", b"LaterWrite")])
        wrong.register_source(new.uri, "LaterWrite", "B", 1)
        for term in ("MissedChange", "LaterWrite"):
            assert docs.search(term).total == wrong.search(term)[1] == 1
        for table in ("chunk_search_fts", "wrong_search_fts"):
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 2


@pytest.mark.parametrize("missing", ["chunk_search_keys", "chunk_search_fts"])
def test_missing_index_table_falls_back_without_partial_reinstall(stores, missing):
    docs, _ = stores
    with closing(sqlite3.connect(docs.database_path)) as con:
        if not search.SubstringIndex._supported(con):
            pytest.skip("SQLite lacks trigram support")
        con.execute(f"DROP TABLE {missing}")
        assert docs.search("strasse").total == 1
        if missing == "chunk_search_fts":
            docs.ingest_documents([DocumentInput("Other", "text/plain", b"LaterWrite")])
            assert docs.search("LaterWrite").total == 1
            assert not con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (missing,)).fetchone()


def test_first_write_bounds_full_text_backfill_and_pending_rows_remain_visible(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "_REFRESH_BATCH_ROWS", 2, raising=False)
    docs = SQLiteDocumentStore(tmp_path, tmp_path / "batch.sqlite")
    book = DocumentInput("Book", "text/plain", b"Term1\fTerm2\fTerm3\fTerm4\fTerm5")
    for indexed in (2, 4, 5):
        docs.ingest_documents([book])
        with closing(sqlite3.connect(docs.database_path)) as con:
            if not search.SubstringIndex._supported(con):
                pytest.skip("SQLite lacks trigram support")
            assert con.execute("SELECT count(*) FROM chunk_search_fts").fetchone()[0] == indexed
            assert docs.search("Term").total == 5
            assert docs.search("Term5").total == 1

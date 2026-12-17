"""Only disposable wrong answers and Memory stores are used here."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import re

import pytest

from cognivault.adapters.memory import SQLiteMemoryStore
from cognivault.contracts import GatewayError
from cognivault.gateway import Gateway
from cognivault.practice import get_practice, record_practice
from test_wrong_answers import analysis, gateway_with_sources


@pytest.fixture
def practice(tmp_path):
    writer, uri, _, _ = gateway_with_sources(tmp_path)
    writer.memory_store = SQLiteMemoryStore(tmp_path / "memory.db")
    writer.memory_store.initialize()
    source = writer.register_wrong_answer_source(uri, "1/2+1/3", "2/5", 1)["source"]
    reader = Gateway(writer.config, None, document_store=writer.document_store,
                     memory_store=SQLiteMemoryStore(tmp_path / "memory.db"))
    return writer, reader, source["source_id"], uri


def record(gateway, source_id, version=0, key="once", result="incorrect"):
    return record_practice(gateway, source_id, "2025-02-01", result, key, version)


def test_attempts_survive_client_change_and_analysis_edits(practice):
    writer, reader, source, uri = practice
    empty = get_practice(reader, source)
    assert empty["version"] == 0 and empty["attempts"] == []
    assert empty["topics"] == [] and empty["error_type"] is None
    receipt = record(writer, source)
    assert not receipt["reused"] and receipt["version"] == 1
    assert re.fullmatch("practice:[0-9a-f]{64}", receipt["attempt"]["attempt_id"])
    assert get_practice(reader, source)["attempts"] == [receipt["attempt"]]
    for version in (0, 1):
        writer.save_wrong_answer_analysis(source, analysis(), [uri], [], f"analysis-{version}", version)
    page = get_practice(reader, source)
    assert page["topics"] == ["fraction addition"] and page["error_type"] == "denominator"
    assert page["analysis_version"] == 2 and page["version"] == 1
    assert page["attempts"] == [receipt["attempt"]]
    assert "correct_solution" not in page and "student_answer" not in page
    assert reader.get_wrong_answer_bundle(source)["total"] == 2
    assert reader.verify_memory_integrity()["verified"] is True


def test_event_identity_replay_conflict_pagination_and_same_day(practice):
    writer, reader, source, _ = practice
    outcomes = ["incorrect", "assisted", "skipped", "correct", "correct"]
    receipts = [record(writer, source, i, f"key-{i}", result) for i, result in enumerate(outcomes)]
    for i, result in enumerate(outcomes):
        assert record(writer, source, i, f"key-{i}", result) == {**receipts[i], "reused": True}
    page = get_practice(reader, source, 2, 0)
    assert page["has_more"] and page["version"] == 5
    assert page["attempts"] == [receipts[4]["attempt"], receipts[3]["attempt"]]
    end = get_practice(reader, source, 3, 2)
    assert not end["has_more"] and end["attempts"] == [r["attempt"] for r in receipts[2::-1]]
    for version, key, result in [(1, "stale", "correct"), (0, "key-0", "correct"),
                                 (5, "key-0", "incorrect"), (10, "future", "assisted")]:
        with pytest.raises(GatewayError, match="CONFLICT"):
            record(writer, source, version, key, result)
    assert get_practice(reader, source)["version"] == 5


def test_concurrent_clients_only_append_one_version(practice):
    writer, reader, source, _ = practice
    record(writer, source)
    def compete(key):
        try:
            return record(writer, source, 1, key, "correct")["version"]
        except GatewayError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(compete, ["alpha", "beta"])) == {2, "CONFLICT"}
    assert get_practice(reader, source)["version"] == 2


def test_permissions_missing_memory_and_bad_reference(practice):
    writer, reader, source, _ = practice
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        record(reader, "invalid")
    writer.capabilities = frozenset({"write"})
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        record(writer, source)
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        get_practice(writer, "invalid")
    writer.capabilities = frozenset({"write", "read"})
    with pytest.raises(GatewayError, match="RESOURCE_NOT_FOUND"):
        record(writer, "wrong-answer://sha256/" + "a"*64)
    writer.memory_store = None
    with pytest.raises(GatewayError, match="STORAGE_UNAVAILABLE"):
        record(writer, source)
    assert get_practice(reader, source)["attempts"] == []


def test_invalid_arguments_do_not_create_attempts(practice):
    writer, reader, source, _ = practice
    request = dict(date="2025-02-01", outcome="correct", expected_version=0, idempotency_key="key")
    for change in ({"date": "20250201"}, {"date": "2025-02-29"}, {"date": 1},
                   {"date": str(date.today()+timedelta(days=1))}, {"outcome": "mastered"},
                   {"outcome": []}, {"expected_version": False}, {"expected_version": -1},
                   {"idempotency_key": "bad key"}, {"idempotency_key": None}):
        with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
            record_practice(writer, source, **{**request, **change})
    for limit, offset in [(0, 0), (True, 0), (21, 0), (1, -1), (1, 1001)]:
        with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
            get_practice(reader, source, limit, offset)
    assert get_practice(reader, source)["version"] == 0


def test_unrelated_or_modified_memory_cannot_become_an_attempt(practice):
    writer, reader, source, _ = practice
    ordinary = writer.create_memory("review", "note", "not a score", [source], "ordinary")
    assert ordinary["memory"]["version"] == 1 and not get_practice(reader, source)["attempts"]
    saved = record(writer, source)
    active = writer.search_memory(saved["attempt"]["attempt_id"])["memories"][0]
    # Simulate pre-existing invalid data using a synthetic store only.
    writer.memory_store.revise(active["memory_id"], json.dumps({**saved["attempt"], "version": 2}),
                         [source], 1, "other", target_guard=active["target_guard"])
    for action in (lambda: get_practice(reader, source), lambda: record(writer, source, 2, "new")):
        with pytest.raises(GatewayError, match="CONFLICT"):
            action()

def test_reserved_slot_excludes_generic_writes_not_regular_memory(practice):
    writer, reader, source, _ = practice
    ordinary = writer.create_memory("ordinary", "practice", "ok", [source], "practice.hello")
    assert ordinary["memory"]["version"] == 1
    for predicate in ("cognivault.practice.v1", " COGNIVAULT.practice.v1 "):
        with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
            writer.create_memory(source, predicate, "{}", [source], "practice.manual")
        with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
            reader.create_memory(source, predicate, "{}", [source], "practice.manual")
    saved = record(writer, source)
    item = writer.search_memory(saved["attempt"]["attempt_id"])["memories"][0]
    for change in (writer.revise_memory, writer.retire_memory):
        with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
            change(item["memory_id"], "unrelated", [source], 1, "practice.edit",
                   target_guard=item["target_guard"])
    assert get_practice(reader, source)["attempts"] == [saved["attempt"]]


def test_reading_page_does_not_resolve_source_per_attempt(practice, monkeypatch):
    writer, reader, source, _ = practice
    for i in range(3):
        record(writer, source, i, f"test-{i}")
    bundle = reader.get_wrong_answer_bundle
    calls = []
    def count(*args, **kwargs):
        calls.append(args)
        return bundle(*args, **kwargs)
    monkeypatch.setattr(reader, "get_wrong_answer_bundle", count)
    assert len(get_practice(reader, source)["attempts"]) == 3
    assert len(calls) == 1

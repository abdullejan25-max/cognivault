"""Synthetic practice records only. Dates and clocks are explicit."""
from copy import deepcopy
import json

import pytest

from cognivault.contracts import GatewayError
from cognivault.review_schedule import build_review_schedule


def item(n, *attempts, topics=("函数",), partial=False):
    return {
        "source_id": f"wrong-answer://sha256/{n:064x}", "topics": list(topics),
        "analysis_version": 1, "version": len(attempts), "has_more": partial,
        "error_type": "PRIVATE", "student_answer": "PRIVATE",
        "attempts": [
            {"date": f"2026-01-{day:02d}", "outcome": result, "version": i,
             "attempt_id": f"practice:{n*100+i:064x}"}
            for i, (day, result) in enumerate(attempts, 1)
        ][::-1],
    }


def plan(*rows, day=12, limit=10):
    return build_review_schedule(list(rows), f"2026-01-{day:02d}", limit)


def test_empty_skip_and_assistance_are_not_independent_evidence():
    assert plan()["queue"] == []
    report = plan(item(1), item(2, (12, "skipped")), item(3, (12, "assisted")))
    assert [x["independent_days"] for x in report["items"]] == [0, 0, 0]
    assert all(x["mastery"] != "retained" for x in report["items"])
    assert report["due_count"] == 2
    assert report["items"][2]["due_on"] == "2026-01-13"
    assert "PRIVATE" not in json.dumps(report)
    assert all(set(q) == {"source_id", "reason", "due_on"} for q in report["queue"])


def test_same_day_and_replayed_attempts_cannot_raise_mastery_or_erase_failure():
    row = item(1, (1, "correct"), (1, "assisted"), (1, "incorrect"), (1, "correct"))
    before = deepcopy(row)
    record = plan(row)["items"][0]
    assert row == before
    assert record["independent_days"] == 1 and record["correct_days"] == 0
    assert record["mastery"] == "needs_review"
    assert record["evidence"] == [row["attempts"][1]]
    row["attempts"].append(dict(row["attempts"][0]))
    assert plan(row)["items"][0] == record
    row["attempts"][-1]["date"] = "2026-01-08"
    with pytest.raises(GatewayError):
        plan(row)


def test_early_practice_does_not_postpone_due_date_or_award_extra_steps():
    row = item(1, (1, "correct"), (2, "correct"), (3, "correct"))
    first = plan(row, day=3)["items"][0]
    assert first["due_on"] == "2026-01-04" and first["mastery"] == "practicing"
    assert plan(row, day=4)["queue"][0]["source_id"] == row["source_id"]


def test_distinct_spaced_success_is_scoped_and_expires_then_failure_resets():
    spaced = [(1, "correct"), (4, "correct"), (8, "correct")]
    a, b = item(1, *spaced), item(2, *spaced, topics=("函数", "函数"))
    assert plan(a)["topics"][0]["mastery"] == "insufficient_evidence"
    together = plan(a, b)
    assert together["items"][0]["mastery"] == "retained"
    assert together["topics"][0]["mastery"] == "retained"
    assert len(together["topics"][0]["source_ids"]) == 2
    assert not together["queue"]
    assert plan(a, day=22)["items"][0]["mastery"] == "retest_due"
    for outcome in ("assisted", "incorrect"):
        row = item(1, *spaced, (9, outcome))
        assert plan(row)["items"][0]["due_on"] == "2026-01-10"
        assert plan(row)["items"][0]["mastery"] == "needs_review"


def test_historical_cutoff_excludes_later_attempts_even_when_registered_out_of_order():
    row = item(1, (1, "correct"), (10, "incorrect"), (4, "correct"), (8, "correct"))
    record = plan(row, day=8)["items"][0]
    assert record["mastery"] == "retained"
    assert [x["date"] for x in record["evidence"]] == ["2026-01-01", "2026-01-04", "2026-01-08"]
    assert plan(row)["items"][0]["mastery"] == "needs_review"


def test_trend_uses_separate_independent_dates_and_is_conservative_when_partial():
    rows = [(1, "incorrect"), (3, "incorrect"), (4, "assisted"), (5, "correct"), (9, "correct")]
    current = plan(item(1, *rows), item(2, *rows))
    assert current["items"][0]["independent_trend"] == "improving"
    assert current["topics"][0]["independent_trend"] == "improving"
    truncated = plan(item(1, *rows, partial=True))
    assert truncated["partial"] and truncated["items"][0]["partial"]
    assert truncated["items"][0]["independent_trend"] == "insufficient_evidence"
    assert truncated["topics"][0]["mastery"] == "insufficient_evidence"
    assert truncated["queue"][0]["reason"] == "history_incomplete"


def test_queue_selects_oldest_due_first_without_hiding_skipped_rows_or_leaking_answers():
    a, b, c = item(1), item(2, (5, "incorrect")), item(3, (2, "incorrect"))
    data = plan(a, b, c, limit=1)
    assert data["has_more"] and data["due_count"] == 3
    assert data["queue"] == plan(c, a, b, limit=1)["queue"]
    assert data["queue"][0]["source_id"] == c["source_id"]
    assert len(data["items"]) == 3
    assert "private" not in json.dumps(plan(item(1, topics=("C:/Users/private/report.png",))))


@pytest.mark.parametrize("when,limit", [("2026-02-29", 1), ("20260110", 1), (None, 1),
                                         ("2026-01-10", True), ("2026-01-10", 21), ("2026-01-10", 0)])
def test_invalid_date_or_budget(when, limit):
    with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
        build_review_schedule([item(1)], when, limit)


def test_bad_inputs_rejected_without_echoing_record_contents():
    a = item(1)
    for rows in ([a, a], [item(1, (1, "PRIVATE"))], [item(1, (32, "correct"))],
                 [dict(a, source_id="PRIVATE")], [item(i) for i in range(21)]):
        with pytest.raises(GatewayError) as error:
            plan(*rows)
        assert error.value.code == "INVALID_ARGUMENT" and "PRIVATE" not in str(error.value)



def test_duplicate_cannot_fill_a_gap_in_received_versions():
    row = item(1, (1, "correct"), (3, "incorrect"), (4, "correct"), (8, "correct"))
    row["attempts"][2] = dict(row["attempts"][1])
    result = plan(row)
    assert result["partial"]
    assert result["items"][0]["mastery"] == "insufficient_evidence"
    assert result["queue"][0]["reason"] == "history_incomplete"


def test_independent_trend_compares_four_dates_and_never_counts_hints_as_success():
    dates = [(1, "correct"), (3, "correct"), (5, "assisted"), (6, "incorrect"), (8, "incorrect")]
    report = plan(item(1, *dates), item(2, *dates))
    assert report["topics"][0]["independent_trend"] == "declining"
    assert report["topics"][0]["independent_item_days"] == 8
    assert report["topics"][0]["correct_item_days"] == 4
    assert report["topics"][0]["mastery"] == "needs_review"
    assert report["items"][0]["independent_trend"] == "declining"
    assert plan(item(1, *dates[:-1]))["items"][0]["independent_trend"] == "insufficient_evidence"
    unchanged = plan(item(1, (1, "correct"), (2, "correct"), (4, "correct"), (8, "correct")))
    assert unchanged["items"][0]["independent_trend"] == "unchanged"


def test_current_versions_and_latest_tags_survive_cutoff_without_disclosing_answer(tmp_path):
    from cognivault.adapters.memory import SQLiteMemoryStore
    from cognivault.practice import get_practice, record_practice
    from test_wrong_answers import analysis, gateway_with_sources

    writer, uri, _, _ = gateway_with_sources(tmp_path)
    writer.memory_store = SQLiteMemoryStore(tmp_path / "practice.db")
    writer.memory_store.initialize()
    source = writer.register_wrong_answer_source(uri, "Questions", "PRIVATE", 1)["source"]["source_id"]
    before = plan(get_practice(writer, source))
    assert before["queue"][0]["reason"] == "unattempted"
    assert before["topics"] == [] and before["items"][0]["version"] == 0
    for version, day in enumerate([1, 4, 8]):
        record_practice(writer, source, f"2025-01-{day:02d}", "correct", f"practice-{day}", version)
    writer.save_wrong_answer_analysis(source, analysis(), [uri], [], "analysis-q1", 0)
    current = get_practice(writer, source)
    report = build_review_schedule([current], "2025-01-04")
    summary = report["items"][0]
    assert summary["analysis_version"] == 1 and summary["version"] == 3
    assert summary["independent_days"] == 2 and summary["due_on"] == "2025-01-08"
    assert report["topics"][0]["topic"] == "fraction addition"
    assert all(s not in json.dumps(report) for s in ("PRIVATE", "Use sixths", "denominator"))
    assert get_practice(writer, source) == current


def test_an_attempt_cannot_support_multiple_questions():
    first = item(1, (1, "correct"))
    second = item(2, (1, "correct"))
    second["attempts"][0]["attempt_id"] = first["attempts"][0]["attempt_id"]
    with pytest.raises(GatewayError, match="INVALID_ARGUMENT"):
        plan(first, second)



def test_attempted_today_moves_behind_other_due_work_without_losing_overdue_status():
    skipped = item(1, (2, "incorrect"), (12, "skipped"))
    limited = item(2, (12, "correct"), partial=True)
    fresh = item(3)
    data = plan(skipped, limited, fresh, limit=1)
    assert data["due_count"] == 3 and data["has_more"]
    assert data["queue"][0]["source_id"] == fresh["source_id"]
    assert data["items"][0]["due_on"] == "2026-01-03"
    assert plan(skipped, fresh, day=13)["queue"][0]["source_id"] == skipped["source_id"]

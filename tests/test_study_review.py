"""Blind reviewers may see the question and candidate, never the answer labels."""
from pathlib import Path

import pytest


@pytest.fixture
def reviews(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_study_review
    return evaluate_study_review


class TestGatewayStub:
    def search_study(self, query, limit):
        assert limit == 1
        hit = dict(snippet="The text.", source_path="a", citation_key=query)
        return {"partial": False, "results": [] if query == "lead" else [hit], "related": hit}

    def check_study_quote(self, query, citation_key, quote):
        assert query == citation_key
        return {"status": "QUOTE_FOUND", "source_id": "study:a", "support_status": "needs_review"}


def test_reviewer_cannot_see_answers_and_leads_cannot_be_approved(reviews):
    gateway = TestGatewayStub()
    rows = reviews.collect(gateway, [("x", 0), ("y", None), ("lead", 0)], ["a"])
    assert reviews.packet(rows) == [{"query": q, "snippet": "The text.", "citation_key": q} for q in "xy"]
    answers = [{"citation_key": "x", "quote": "The text."}, {"citation_key": "y", "quote": None}]
    report = reviews.score(gateway, rows, answers)
    assert report == {"total": 3, "positive": 2, "negative": 1, "reviewed": 2,
                      "accepted": 1, "correct": 1, "wrong_source": 0, "false_positives": 0,
                      "quote_failures": 0}
    for invalid in (answers[:1], answers * 2, answers + [{"citation_key": "lead", "quote": "The text."}]):
        with pytest.raises(ValueError):
            reviews.score(gateway, rows, invalid)


def test_changed_citation_or_other_source_never_counts_as_support(reviews):
    gateway = TestGatewayStub()
    rows = reviews.collect(gateway, [("x", 0)], ["a"])
    for response in ({"status": "CANDIDATE_MISSING"}, {"status": "QUOTE_FOUND", "source_id": "study:b"}):
        gateway.check_study_quote = lambda *args: response
        report = reviews.score(gateway, rows, [{"citation_key": "x", "quote": "The text."}])
        assert report["correct"] == report["accepted"] == 0
        assert report["quote_failures"] == 1


def test_retry_requires_all_misses_and_reviews_original_question(reviews):
    gateway = TestGatewayStub()
    args = gateway, [("x", 0), ("lead", None)], ["a"]
    for invalid in ({}, {"1": "x"}, {"2": ""}, {"1": "x", "2": "y"}):
        with pytest.raises(ValueError):
            reviews.collect(*args, refinements=invalid)
    rows = reviews.collect(*args, refinements={"2": "y"})
    assert reviews.packet(rows) == [{"query": "lead", "snippet": "The text.", "citation_key": "y"}]
    report = reviews.score(gateway, rows, [{"citation_key": "y", "quote": "The text."}])
    assert report["total"] == 1 and report["false_positives"] == 1

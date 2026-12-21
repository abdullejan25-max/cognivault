from pathlib import Path
import sys
import tempfile

import pytest


def test_authored_sources_and_absent_cases_are_separate_from_model_predictions():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from evaluate_semantic import frozen_suite, summarize

    notes, cases = frozen_suite()
    assert len(notes) == 12 and len(cases) == 18
    assert {answer for _, answer in cases} == {None, *range(12)}
    assert sum(answer is None for _, answer in cases) == 6
    other, additional = frozen_suite("extra")
    assert len(other) == 16 and len(additional) == 24
    assert sum(answer is None for _, answer in additional) == 8
    final_notes, final_cases = frozen_suite("final")
    assert len(final_notes) == 14 and len(final_cases) == 22
    assert sum(answer is None for _, answer in final_cases) == 8
    transfer_notes, transfer_cases = frozen_suite("transfer")
    assert len(transfer_notes) == 18 and len(transfer_cases) == 30
    assert sorted(i for _, i in transfer_cases if i is not None) == list(range(18))
    assert len({question for question, _ in transfer_cases}) == 30
    contrast_notes, contrast_cases = frozen_suite("contrast")
    assert len(contrast_notes) == 15 and len(contrast_cases) == 30
    assert sorted(i for _, i in contrast_cases if i is not None) == list(range(15))
    assert len({question for question, _ in contrast_cases}) == 30
    audit_notes, audit_cases = frozen_suite("audit")
    assert len(audit_notes) == 12 and len(audit_cases) == 24
    assert sorted(i for _, i in audit_cases if i is not None) == list(range(12))
    assert len({question for question, _ in audit_cases}) == 24
    rows = [
        {"target": "a", "returned": ["a"], "ms": 900, "error": None},
        {"target": "a", "returned": [], "lead": "a", "ms": 40, "error": None},
        {"target": None, "returned": [], "lead": "b", "ms": 30, "error": None},
        {"target": None, "returned": [], "ms": 20, "error": "BACKEND_TIMEOUT"},
    ]
    assert summarize(rows) == {"positive": 2, "negative": 2, "top1": 1, "top3": 1,
                               "lead_correct": 1, "lead_incorrect": 0, "leads_when_absent": 1,
                               "false_positives": 0, "errors": 1, "first_ms": 900,
                               "subsequent_median_ms": 30}


def test_holdouts_are_balanced_and_questions_are_new(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from evaluate_semantic import frozen_suite

    used = {q for suite in ("blind", "extra", "final", "transfer", "contrast", "audit")
            for q, _ in frozen_suite(suite)[1]}
    for suite in ("pilot", "sealed", "release"):
        notes, cases = frozen_suite(suite)
        assert len(notes) == 16 and len(cases) == 32
        assert sorted(i for _, i in cases if i is not None) == list(range(16))
        questions = {q for q, _ in cases}
        assert len(questions) == 32 and not used.intersection(questions)
        used.update(questions)


@pytest.mark.parametrize("suite", ["blind", "extra", "final", "transfer", "contrast", "audit", "pilot", "sealed", "release"])
def test_qmd_control_follows_scored_questions_on_the_same_gateway(suite, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_semantic as evaluation

    notes, cases = evaluation.frozen_suite(suite)
    query, index = evaluation.QMD_CONTROLS[suite]
    assert [i for i, note in enumerate(notes) if query in note] == [index]
    target = f"note-{index:02d}.md"

    class Backend:
        def __init__(self):
            self.calls = []

        def search_study(self, text, limit):
            self.calls.append(text)
            hits = [{"source_path": target}] if text == query else []
            return {"partial": False, "results": hits}

    semantic, qmd = Backend(), Backend()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(evaluation, "prepare", lambda *args: {"qmd_ready": True})
    monkeypatch.setattr(evaluation, "load_gateway_from_config", lambda *a, **kw: semantic)
    instances = iter([qmd])
    monkeypatch.setattr(evaluation, "gateway_for", lambda *args: next(instances))
    report = evaluation.run(tmp_path, "node", "cli", suite)
    assert not list(tmp_path.iterdir())
    from cognivault.runtime_identity import startup_identity
    assert report["source_sha256"] == startup_identity()["startup_source_sha256"]
    assert semantic.calls == [question for question, _ in cases]
    assert qmd.calls == semantic.calls + [query]
    assert len(report["qmd"]["rows"]) == len(cases)
    assert report["qmd"]["summary"]["top1"] == 0
    assert report["qmd"]["positive_control"] == {
        "query": query, "target": target, "returned": [target], "passed": True, "error": None}
    assert not evaluation.failed(report)


@pytest.mark.parametrize("failure", ["MISSING_TARGET", "PARTIAL", "BACKEND_TIMEOUT"])
def test_qmd_control_rejects_empty_partial_or_failed_index(failure, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_semantic as evaluation

    class Backend:
        def search_study(self, text, limit):
            if failure == "BACKEND_TIMEOUT":
                raise evaluation.GatewayError(failure, "test error")
            return {"partial": failure == "PARTIAL", "results": []}

    control = evaluation.positive_control(Backend(), "text", "note.md")
    assert not control["passed"] and control["error"] == failure
    report = {"semantic": {"summary": {"errors": 0}}}
    assert not evaluation.failed(report)
    report["qmd"] = {"summary": {"errors": 0}, "positive_control": control}
    assert evaluation.failed(report)


@pytest.mark.parametrize("failure", [None, "prepare", "review"])
def test_temporary_suite_cleans_its_own_directory_even_on_error(tmp_path, monkeypatch, failure):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    import evaluate_semantic as evaluation

    previous, _ = evaluation.create_root(evaluation.FIXTURES["blind"])
    if failure == "prepare":
        def fail(*args):
            raise RuntimeError("prepare")
        monkeypatch.setattr(evaluation, "prepare", fail)

    def use_suite():
        with evaluation.open_suite(tmp_path, None, None, "blind") as (_, _, _, root, _):
            assert root.parent == tmp_path and root != previous
            assert (root / "synthetic.toml").is_file()
            if failure == "review":
                raise RuntimeError("review")

    if failure:
        with pytest.raises(RuntimeError, match=failure):
            use_suite()
    else:
        use_suite()
    assert list(tmp_path.iterdir()) == [previous]
    assert (previous / "owner.json").is_file()


def test_temporary_suite_refuses_cleanup_when_ownership_changes(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    import evaluate_semantic as evaluation

    with pytest.raises(ValueError, match="Ownership token differs"):
        with evaluation.open_suite(tmp_path, None, None, "blind") as (_, _, _, root, _):
            (root / "owner.json").write_text('{"token":"other"}', encoding="utf8")
    assert (root / "synthetic.toml").is_file()


def test_replacing_the_directory_and_copying_its_marker_does_not_authorize_cleanup(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    import evaluate_semantic as evaluation

    with pytest.raises(ValueError, match="directory changed"):
        with evaluation.open_suite(tmp_path, None, None, "blind") as (_, _, _, root, _):
            saved = tmp_path / "saved"
            assert root.resolve().parent == saved.resolve().parent == tmp_path.resolve()
            root.rename(saved)
            root.mkdir()
            (root / "owner.json").write_bytes((saved / "owner.json").read_bytes())
    assert (root / "owner.json").is_file() and (saved / "synthetic.toml").is_file()


def test_installed_semantic_evaluation_rejects_checkout_imports(tmp_path):
    import subprocess
    script = Path(__file__).resolve().parents[1] / "scripts/evaluate_installed_semantic.py"
    args = [str(script), "--version", "0.0.0", "--model-dir", str(tmp_path)]
    result = subprocess.run([sys.executable, *args], cwd=tmp_path, capture_output=True, timeout=30)
    assert result.returncode == 2 and b"with -I" in result.stderr

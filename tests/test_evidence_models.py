"""The evidence benchmark never needs downloaded weights or personal notes in CI."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def bench(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import evaluate_evidence_models
    return evaluate_evidence_models


def test_benchmark_scores_only_first_primary_and_keeps_denominators(bench, monkeypatch, tmp_path):
    assert set(bench.DEFAULT_SUITES) == {"audit", "contrast", "transfer", "final", "extra", "blind"}
    questions = [("a", 0), ("b", None), ("c", 1), ("d", None), ("e", 1)]
    monkeypatch.setattr(bench, "frozen_suite", lambda name: (["first", "second"], questions))
    rows = [{"case": i, "returned": results, "lead": "note-01.md", "error": None}
            for i, results in enumerate([["note-00.md", "note-01.md"], ["note-01.md"],
                                         ["note-00.md"], [], []], 1)]

    def gateway(model_dir, node, cli, suite):
        assert model_dir == tmp_path and node is cli is None and suite == "blind"
        return {"semantic": {"rows": rows}, "fixture": "digest", "source_sha256": "runtime",
                "model_revision": "encoder"}

    monkeypatch.setattr(bench, "run", gateway)
    calls = []

    def score(query, note):
        calls.append((query, note))
        return {"a": 7, "b": 6, "c": 8}[query]

    report = bench.evaluate(tmp_path, ["blind"], score, 7)
    assert calls == [("a", "first"), ("b", "second"), ("c", "first")]
    summary = report["summary"]
    assert (summary["positive"], summary["negative"]) == (3, 2)
    assert summary["baseline"] == {"correct": 1, "wrong_source": 1, "false_positives": 1}
    assert summary["accepted"] == {"correct": 1, "wrong_source": 1, "false_positives": 0}
    assert summary["median_ms"] >= 0
    assert "note-01.md" not in json.dumps(report, allow_nan=False)
    with pytest.raises(ValueError, match="finite"):
        bench.evaluate(tmp_path, ["blind"], lambda *args: float("nan"), 7)
    rows[0]["error"] = "PARTIAL"
    with pytest.raises(ValueError, match="Gateway"):
        bench.evaluate(tmp_path, ["blind"], score, 7)
    for row in rows:
        row.update(error=None, returned=[])
    empty = bench.evaluate(tmp_path, ["blind"], score, 7)
    assert empty["summary"]["median_ms"] is None
    assert empty["rows"] == []


@pytest.mark.parametrize("suites", [[], ["blind", "blind"]])
def test_each_suite_is_counted_once(bench, suites):
    with pytest.raises(ValueError, match="suite"):
        bench.evaluate(None, suites, None, 7)


def test_unverified_local_model_rejected_before_inference(bench, tmp_path):
    path = tmp_path / "model.onnx"
    path.write_bytes(b"x")
    with pytest.raises(ValueError, match="digest"):
        bench.verified(path, 1, "0" * 64)
    with pytest.raises(ValueError, match="size"):
        bench.verified(path, 0, "0" * 64)


@pytest.mark.parametrize("key", ["qwen", "mini", "bge"])
def test_long_input_cannot_lose_the_document_or_qwen_suffix(bench, key):
    token = SimpleNamespace(ids=[0] * 513)
    tokenizer = SimpleNamespace(encode=lambda *args, **kwargs: token)
    with pytest.raises(ValueError, match="512"):
        bench.encode_pair(key, tokenizer, "query", "note")


def test_qwen_prompt_follows_the_calibration_protocol(bench):
    def encode(text, add_special_tokens):
        assert add_special_tokens is False
        assert text.startswith("<|im_start|>system\n")
        assert "<Query>: question\n\n<Document>: excerpt<|im_end|>" in text
        assert text.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
        return SimpleNamespace(ids=[1, 2])
    assert bench.encode_pair("qwen", SimpleNamespace(encode=encode), "question", "excerpt").ids == [1, 2]

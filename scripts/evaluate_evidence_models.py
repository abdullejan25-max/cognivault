"""Test local reranker scores as filters on the first synthetic Gateway hit only."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import median
from time import perf_counter

from evaluate_semantic import FIXTURES, frozen_suite, run


@dataclass(frozen=True)
class Model:
    directory: str
    revision: str
    weights: tuple[str, int, str]
    tokenizer: tuple[str, int, str]
    threshold: int


DEFAULT_SUITES = ("audit", "contrast", "transfer", "final", "extra", "blind")
MODELS = {
    "mini": Model(
        "mmarco-minilm-1427fd6", "1427fd652930e4ba29e8149678df786c240d8825",
        ("model_quint8_avx2.onnx", 118620016, "6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b"),
        ("tokenizer.json", 17082660, "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"), 0),
    "bge": Model(
        "bge-reranker-base-280bcc2", "280bcc27a84e0b898c251e06fddb25171bd9b101",
        ("model_quantized.onnx", 279301077, "dd98f3e67837d23210a6b7550c08cced4f61845b940ac45be3565840a10f3244"),
        ("tokenizer.json", 17098079, "48564c5c7d3fa64d85d95e65414a542385f88b0f128fd8d4163fd7a57f2be05c"), 0),
    "qwen": Model(
        "qwen3-reranker-06b-9995c50", "9995c50e2310679108a55f5ccd16ba8be9f17c20",
        ("model_q4.onnx", 995235866, "787193952a9aa58374381ec7647b160ac6c200a386dbfc3bc998a3c458081330"),
        ("tokenizer.json", 11422654, "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"), 7),
}


def verified(path, size, digest):
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError("Unexpected model file size")
    if sha256(data).hexdigest() != digest:
        raise ValueError("Unexpected model file digest")
    return data


def encode_pair(key, tokenizer, query, note):
    if key == "qwen":
        prompt = (
            "<|im_start|>system\nGiven an instruction, query, and document, decide whether the "
            "document satisfies the instruction. Only answer yes or no.<|im_end|>\n<|im_start|>user\n"
            "<Instruct>: Does the document alone contain enough information to answer the exact question? "
            "All requested quantities, conditions, entities and scope must match. A related topic or a "
            f"different measurement is not enough.\n\n<Query>: {query}\n\n<Document>: {note}"
            "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        tokens = tokenizer.encode(prompt, add_special_tokens=False)
    else:
        tokens = tokenizer.encode(query, note)
    if len(tokens.ids) > 512:
        raise ValueError("Refusing to truncate a pair beyond 512 tokens")
    return tokens


def load_scorer(root, key):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    model = MODELS[key]
    directory = root / model.directory
    name, size, digest = model.tokenizer
    tokenizer = Tokenizer.from_buffer(verified(directory / name, size, digest))
    tokenizer.no_truncation()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    name, size, digest = model.weights
    session = ort.InferenceSession(verified(directory / name, size, digest), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    names = [item.name for item in session.get_inputs()]

    def score(query, note):
        tokens = encode_pair(key, tokenizer, query, note)
        if key == "qwen":
            ids = np.asarray([tokens.ids], dtype=np.int64)
            inputs = {"input_ids": ids, "attention_mask": np.ones_like(ids),
                      "position_ids": np.arange(ids.size, dtype=np.int64)[None, :]}
            inputs.update({name: np.zeros((1, 8, 0, 128), np.float32)
                           for name in names if name.startswith("past_key_values.")})
            logits = session.run(["logits"], inputs)[0][0, -1]
            return float(logits[9693] - logits[2152])  # yes minus no, not a probability
        fields = {"input_ids": tokens.ids, "attention_mask": tokens.attention_mask,
                  "token_type_ids": tokens.type_ids}
        inputs = {name: np.asarray([fields[name]], dtype=np.int64) for name in names}
        return float(session.run(["logits"], inputs)[0][0, 0])

    return score


def evaluate(model_dir, suites, score, threshold):
    if not suites or len(set(suites)) != len(suites):
        raise ValueError("Provide one or more distinct suites")
    rows, fixtures = [], {}
    positive = negative = 0
    for suite in suites:
        notes, questions = frozen_suite(suite)
        sources = {f"note-{i:02d}.md": i for i in range(len(notes))}
        report = run(model_dir, None, None, suite)
        fixtures[suite] = report["fixture"]
        for (query, target), result in zip(questions, report["semantic"]["rows"], strict=True):
            if result["error"]:
                raise ValueError("Cannot score incomplete Gateway results")
            positive += target is not None
            negative += target is None
            if not result["returned"]:
                continue
            index = sources[result["returned"][0]]
            start = perf_counter()
            value = score(query, notes[index])
            elapsed = round((perf_counter() - start) * 1000, 2)
            if not isfinite(value):
                raise ValueError("Expected a finite reranker score")
            if target is None:
                label = "false_positives"
            else:
                label = "correct" if target == index else "wrong_source"
            rows.append({"suite": suite, "case": result["case"], "label": label, "score": value, "ms": elapsed})

    def counts(cutoff):
        return {label: sum(r["label"] == label and r["score"] >= cutoff for r in rows)
                for label in ("correct", "wrong_source", "false_positives")}

    return {"evidence": "SYNTHETIC ONLY", "fixtures": fixtures, "source_sha256": report["source_sha256"],
            "encoder_revision": report["model_revision"], "threshold": threshold,
            "summary": {"positive": positive, "negative": negative, "baseline": counts(-float("inf")),
                        "at_zero": counts(0), "accepted": counts(threshold),
                        "median_ms": median(r["ms"] for r in rows) if rows else None},
            "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models-dir", type=Path, required=True, help="Parent of local pinned model folders")
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--suite", choices=FIXTURES, help="Default: the six calibration suites only")
    args = parser.parse_args()
    spec = MODELS[args.model]
    start = perf_counter()
    scorer = load_scorer(args.models_dir, args.model)
    load_ms = round((perf_counter() - start) * 1000, 2)
    result = evaluate(args.models_dir / "bge-small-zh-v1.5-75c43b0",
                      [args.suite] if args.suite else DEFAULT_SUITES, scorer, spec.threshold)
    result.update(model=args.model, revision=spec.revision, load_ms=load_ms)
    print(json.dumps(result, indent=2, allow_nan=False))

"""Compare the frozen study questions through two Gateways on invented data only."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from os.path import samestat
from pathlib import Path
from shutil import rmtree
from statistics import median
from time import perf_counter

from retrieval_runner import REPO, check_root, create_root, gateway_for, prepare
from cognivault.contracts import GatewayError
from cognivault.runtime import load_gateway_from_config
from cognivault.runtime_identity import startup_identity
from cognivault.adapters.study_semantic import MODEL_REVISION

FIXTURES = {
    "release": "d3c272fabcc123b9d6719945ac4b23747c07e7a482d2f0183f0d9d04845fd06d",
    "blind": "de84a33754c30e27f05b85590a146ccb7e28f75f7b9b24f814f6b8f405d48031",
    "extra": "638b504914e9fbc00308e004af5596749d2e29634960a961a4f26f8cddcaf1ea",
    "final": "11ddfc3455b98672d6b17d9caeb104d45b1e609fa93d24188dad36d85c5481dd",
    "transfer": "66b6c2de0efcce9abc6fe2f8aa3601817995769a455742a6db2cc5d67dd52e4d",
    "contrast": "2b99f444ef77dac6394402a275c985ce5dcfd8637d3aad97efcad79175ab41cf",
    "audit": "d2191f1ed8faaa2fa022689b72d11bc2a7349aa990ca0c71daa81f76d84084c7",
    "pilot": "c6a94b3c7ba8b1c8d69e7ea9f8df20c6060118aa891f0581ea7bd0eaf4da58ef",
    "sealed": "386b1346ced8812b12c7b83c69d6a52ab7a527ed2ddd94229d77ba510423959c",
}

# Verbatim phrases from distinct notes, independent of the scored questions.
QMD_CONTROLS = {
    "release": ("海岛冬季盛行东北风", 5),
    "blind": ("雨后操场的积水渐渐变小", 3),
    "extra": ("英语宾语从句通常采用陈述语序", 0),
    "final": ("秦统一后在全国推行郡县制", 9),
    "transfer": ("北宋前期四川地区出现了交子", 12),
    "contrast": ("滴到洞底的水也会留下物质", 11),
    "audit": ("学校广播站试录一段校园新闻", 6),
    "pilot": ("弹簧测量表的第一行是空载读数十四厘米", 2),
    "sealed": ("学校广播站试录一段校园新闻", 6),
}


def frozen_suite(suite="blind"):
    digest = FIXTURES[suite]
    text = (REPO / f"tests/fixtures/retrieval/semantic-{suite}.json").read_text(encoding="utf8")
    if sha256(text.encode()).hexdigest() != digest:
        raise ValueError("Frozen synthetic fixture changed")
    data = json.loads(text)
    return data["notes"], data["questions"]


def summarize(rows):
    positive = [r for r in rows if r["target"] is not None]
    negative = [r for r in rows if r["target"] is None]
    return {"positive": len(positive), "negative": len(negative),
            "top1": sum(r["target"] in r["returned"][:1] for r in positive),
            "top3": sum(r["target"] in r["returned"][:3] for r in positive),
            "lead_correct": sum(r.get("lead") == r["target"] for r in positive),
            "lead_incorrect": sum(r.get("lead") not in (None, r["target"]) for r in positive),
            "leads_when_absent": sum(bool(r.get("lead")) for r in negative),
            "false_positives": sum(bool(r["returned"]) for r in negative),
            "errors": sum(r["error"] is not None for r in rows),
            "first_ms": rows[0]["ms"], "subsequent_median_ms": median(r["ms"] for r in rows[1:])}


def measure(gateway, questions, sources):
    rows = []
    for number, (query, index) in enumerate(questions, 1):
        start = perf_counter()
        ids, error, lead = [], None, None
        try:
            result = gateway.search_study(query, limit=5)
            if result["partial"]:
                error = "PARTIAL"
            else:
                ids = [item["source_path"] for item in result["results"]]
                lead = result.get("related", {}).get("source_path")
        except GatewayError as exc:
            error = exc.code
        rows.append({"case": number, "ms": round((perf_counter() - start) * 1000, 2),
                     "target": None if index is None else sources[index],
                     "returned": ids, "lead": lead, "error": error})
    return {"summary": summarize(rows), "rows": rows}


def positive_control(gateway, query, target):
    """Reject an empty or incomplete index even if the CLI reported success."""
    ids, error = [], None
    try:
        result = gateway.search_study(query, limit=5)
        ids = [item["source_path"] for item in result["results"]]
        if result["partial"]:
            error = "PARTIAL"
        elif target not in ids:
            error = "MISSING_TARGET"
    except GatewayError as exc:
        error = exc.code
    return {"query": query, "target": target, "returned": ids, "passed": error is None, "error": error}


def failed(report):
    return (any(report[k]["summary"]["errors"] for k in ("semantic", "qmd") if k in report)
            or ("qmd" in report and not report["qmd"]["positive_control"]["passed"]))


@contextmanager
def open_suite(model_dir, node, cli, suite):
    notes, questions = frozen_suite(suite)
    sources = [f"note-{i:02d}.md" for i in range(len(notes))]
    manifest = {"fixture_revision": "semantic-1", "suite": "semantic-1", "profiles": ["default"],
                "candidates": {"study": [{"text": text, "id": "study:" + name}
                                         for text, name in zip(notes, sources)]}}
    digest = FIXTURES[suite]
    root, token = create_root(digest)
    owned = check_root(root, token)
    original = owned.stat()
    try:
        state = prepare(root, token, manifest, digest, node, cli)
        config = root / "synthetic.toml"
        config.write_text(
            '[gateway]\nversion="0.9.1"\n[history]\nbackend="not_configured"\n'
            '[study]\nbackend="semantic"\n'
            f'root={json.dumps((root / "study").as_posix())}\n'
            f'model_dir={json.dumps(model_dir.resolve().as_posix())}\nsources={json.dumps(sources)}\n',
            encoding="utf8")
        yield load_gateway_from_config(config, read_only=True), questions, sources, root, state
    finally:
        # Check both the ownership marker and the identity of this run's directory.
        current = check_root(root, token)
        if current != owned or not samestat(original, current.stat()):
            raise ValueError("Synthetic evaluation directory changed")
        rmtree(current)


def run(model_dir, node, cli, suite="blind"):
    with open_suite(model_dir, node, cli, suite) as (gateway, questions, sources, root, state):
        result = {"evidence": "SYNTHETIC ONLY", "fixture": FIXTURES[suite], "model_revision": MODEL_REVISION,
                  "source_sha256": startup_identity()["startup_source_sha256"],
                  "semantic": measure(gateway, questions, sources)}
        if node:
            if not state["qmd_ready"]:
                raise RuntimeError("Could not prepare the isolated QMD runtime")
            qmd = gateway_for(root, state)
            result["qmd"] = measure(qmd, questions, sources)
            query, index = QMD_CONTROLS[suite]
            result["qmd"]["positive_control"] = positive_control(qmd, query, sources[index])
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--suite", choices=FIXTURES, default="blind")
    parser.add_argument("--qmd-node", type=Path)
    parser.add_argument("--qmd-cli", type=Path)
    args = parser.parse_args()
    if bool(args.qmd_cli) != bool(args.qmd_node):
        parser.error("Supply both QMD Node and CLI or omit both")
    report = run(args.model_dir, args.qmd_node, args.qmd_cli, args.suite)
    print(json.dumps(report, indent=2, allow_nan=False))
    if failed(report):
        raise SystemExit(1)

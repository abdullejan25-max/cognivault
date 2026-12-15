"""Review a frozen synthetic suite without showing targets or source names."""
import argparse
import json
from pathlib import Path

from evaluate_semantic import FIXTURES, open_suite
from cognivault.runtime_identity import startup_identity


def _primary(gateway, query):
    result = gateway.search_study(query, limit=1)
    if result["partial"]:
        raise ValueError("Cannot review incomplete retrieval")
    return next(iter(result["results"]), None)


def collect(gateway, questions, sources, refinements=None):
    if refinements is not None and type(refinements) is not dict:
        raise ValueError("Expected a keyword per first-pass miss")
    rows = []
    for case, (question, target) in enumerate(questions, 1):
        query = question
        hit = _primary(gateway, query)
        if refinements is not None:
            if hit:
                continue
            query = refinements.get(str(case))
            if type(query) is not str or not query.strip() or len(query) > 50:
                raise ValueError("Missing or invalid keyword for a first-pass miss")
            hit = _primary(gateway, query)
        rows.append((question, query, None if target is None else sources[target], hit))
    if refinements is not None and len(rows) != len(refinements):
        raise ValueError("Unexpected extra refinements")
    return rows


def packet(rows):
    # The reviewer always sees the original question, even after a keyword retry.
    items = [{"query": question, "snippet": hit["snippet"], "citation_key": hit["citation_key"]}
             for question, _, _, hit in rows if hit]
    if len({item["citation_key"] for item in items}) != len(items):
        raise ValueError("A review key must identify exactly one question")
    return sorted(items, key=lambda item: item["citation_key"])


def score(gateway, rows, decisions):
    expected = {item["citation_key"] for item in packet(rows)}
    if type(decisions) is not list or len(decisions) != len(expected):
        raise ValueError("Expected a decision for each primary candidate")
    quotes = {}
    for item in decisions:
        if (type(item) is not dict or set(item) != {"citation_key", "quote"}
                or type(item["citation_key"]) is not str or item["citation_key"] not in expected
                or (item["quote"] is not None and (type(item["quote"]) is not str
                    or not item["quote"].strip() or len(item["quote"]) > 500))):
            raise ValueError("Unknown, invalid or duplicate review")
        expected.remove(item["citation_key"])
        quotes[item["citation_key"]] = item["quote"]

    positives = sum(target is not None for _, _, target, _ in rows)
    summary = dict(total=len(rows), positive=positives, negative=len(rows) - positives,
                   reviewed=len(quotes), accepted=0, correct=0, wrong_source=0,
                   false_positives=0, quote_failures=0)
    for _, query, target, hit in rows:
        if not hit or quotes[hit["citation_key"]] is None:
            continue
        key = hit["citation_key"]
        check = gateway.check_study_quote(query, key, quotes[key])
        source = hit["source_path"]
        if check["status"] != "QUOTE_FOUND" or check["source_id"] != "study:" + source:
            summary["quote_failures"] += 1
            continue
        summary["accepted"] += 1
        summary["false_positives" if target is None else "correct" if source == target else "wrong_source"] += 1
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--suite", choices=FIXTURES, required=True)
    parser.add_argument("--decisions", type=Path, help="Score a JSON list of citation_key and quote (null to abstain)")
    parser.add_argument("--refinements", type=Path, help="Review only first-pass misses using case number to keyword JSON")
    args = parser.parse_args()
    retries = json.loads(args.refinements.read_text(encoding="utf8")) if args.refinements else None
    with open_suite(args.model_dir, None, None, args.suite) as (gateway, questions, sources, _, _):
        rows = collect(gateway, questions, sources, retries)
        if args.decisions:
            decisions = json.loads(args.decisions.read_text(encoding="utf8"))
            report = {"fixture": FIXTURES[args.suite], "source_sha256": startup_identity()["startup_source_sha256"],
                      "pass": "retry" if args.refinements else "initial", "summary": score(gateway, rows, decisions)}
        else:
            report = packet(rows)
    print(json.dumps(report, ensure_ascii=False, indent=2))

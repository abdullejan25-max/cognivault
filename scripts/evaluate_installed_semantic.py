"""Run every frozen suite against a non-editable installation, outside checkout imports."""
import argparse
from importlib.metadata import distribution
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--version", required=True, help="Expected installed release")
    args = parser.parse_args()
    if not sys.flags.isolated:
        parser.error("Use the installed interpreter with -I to exclude PYTHONPATH and the checkout")

    # Bind the package before retrieval_runner adds the checkout for its usual
    # development mode. Reject editable installs and unverifiable runtime bytes.
    import cognivault
    from cognivault.runtime_identity import startup_identity

    dist = distribution("cognivault")
    package = Path(cognivault.__file__).resolve()
    identity = startup_identity()
    if (package != Path(dist.locate_file("cognivault/__init__.py")).resolve()
            or not package.is_relative_to(Path(sys.prefix).resolve())
            or identity["package_version"] != args.version
            or not identity["startup_code_sha256"]):
        parser.error("Expected a verifiable non-editable installation of the requested version")

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import evaluate_semantic as evaluation

    reports = {}
    for suite in evaluation.FIXTURES:
        result = evaluation.run(args.model_dir, None, None, suite)
        if evaluation.failed(result) or result["source_sha256"] != identity["startup_source_sha256"]:
            raise SystemExit(f"Evaluation or source verification failed for {suite}")
        reports[suite] = result
    print(json.dumps({"version": args.version, "code_sha256": identity["startup_code_sha256"],
                      "reports": reports}, allow_nan=False))


if __name__ == "__main__":
    main()

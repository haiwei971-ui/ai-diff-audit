"""Run the curated patch review benchmark without network access."""

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path(__file__).with_name("review_cases.json")
ORIGINS = ("public-pr", "controlled")


def evaluate(audit_script, cases, rules):
    scored_rules = set(rules)
    by_origin = {
        origin: {rule: dict.fromkeys(("tp", "tn", "fp", "fn"), 0) for rule in rules}
        for origin in ORIGINS
    }
    results = []
    for case in cases:
        row = {"id": case["id"], "origin": case["origin"], "expected": case["expected"]}
        if "source" in case:
            row["source"] = case["source"]
        try:
            execution = subprocess.run(
                [sys.executable, str(audit_script), "--diff-file", "-", "--report-only", "--json"],
                input="\n".join(case["patch"]) + "\n", text=True, capture_output=True,
                timeout=20, check=True,
            )
            findings = json.loads(execution.stdout)["findings"]
            actual = {finding["rule"] for finding in findings}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            row["error"] = type(exc).__name__
            results.append(row)
            continue

        predicted = actual & scored_rules
        expected = set(case["expected"])
        row.update({
            "observed": sorted(predicted),
            "false_positives": sorted(predicted - expected),
            "false_negatives": sorted(expected - predicted),
            "unscored": sorted(actual - scored_rules),
        })
        for rule in rules:
            if rule in expected:
                outcome = "tp" if rule in predicted else "fn"
            else:
                outcome = "fp" if rule in predicted else "tn"
            by_origin[case["origin"]][rule][outcome] += 1
        results.append(row)
    return {"schema": 1, "metrics_by_origin": by_origin, "cases": results}


def load_cases(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["schema"] != 1:
        raise ValueError("Unsupported review fixture schema")
    rules = data["rules"]
    cases = data["cases"]
    if not cases or not rules or len(set(rules)) != len(rules):
        raise ValueError("Expected cases and unique assessed rules")
    seen = set()
    for case in cases:
        if case["id"] in seen or case["origin"] not in ORIGINS:
            raise ValueError(f"Invalid case identifier or origin: {case['id']}")
        expected = case["expected"]
        if not set(expected) <= set(rules) or len(set(expected)) != len(expected) or not case["patch"]:
            raise ValueError(f"Invalid labels or empty patch: {case['id']}")
        seen.add(case["id"])
    for rule in rules:
        positives = sum(rule in case["expected"] for case in cases)
        if not 0 < positives < len(cases):
            raise ValueError(f"Expected both a positive and a control for {rule}")
    return cases, rules


def markdown(report):
    output = [
        "## Labeled patch review benchmark", "",
        "Public PR excerpts and controlled cases are scored separately.", "",
        "| Origin | Rule | TP | TN | FP | FN |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for origin, rules in report["metrics_by_origin"].items():
        for rule, metric in rules.items():
            output.append(f"| {origin} | `{rule}` | {metric['tp']} | {metric['tn']} | "
                          f"{metric['fp']} | {metric['fn']} |")
    output.extend(["", "| Case | Expected rules | Observed rules | Other findings or error |",
                   "| --- | --- | --- | --- |"])
    for row in report["cases"]:
        actual = ", ".join(row.get("observed", [])) or "None"
        details = row.get("error") or ", ".join(row.get("unscored", [])) or "None"
        output.append(f"| {row['id']} | {', '.join(row['expected']) or 'None'} | {actual} | {details} |")
    return "\n".join(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-script", type=Path, default=ROOT / "scripts/audit-diff.py")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args()
    try:
        cases, rules = load_cases(MANIFEST)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Review corpus error: {exc}", file=sys.stderr)
        return 2
    report = evaluate(args.audit_script.resolve(), cases, rules)
    print(markdown(report) if args.format == "markdown" else json.dumps(report, indent=2))
    return 2 if any("error" in case for case in report["cases"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())

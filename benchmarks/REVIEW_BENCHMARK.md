# Labeled patch review benchmark

Run from the repository root with Python 3.9 or later. The benchmark runs the local CLI on stored diffs and needs no network or third-party Python packages.

```bash
python3 benchmarks/review_benchmark.py
python3 benchmarks/review_benchmark.py --format markdown
```

To compare against the published baseline, check out tag `v1.6.2` in a separate directory and pass its CLI:

```bash
python3 benchmarks/review_benchmark.py --audit-script /path/to/v1.6.2/scripts/audit-diff.py
```

## Cases and scoring

[The fixture manifest](review_cases.json) contains five public PR file diffs and ten controlled cases. The public cases record the PR, head SHA, and file path. They cover a compatibility skip, exact expectation updates, new regression coverage, and strengthened shell tests. The compatibility skip is labeled as an expected review signal because it changes whether a test runs.

The controlled cases exercise weakened or removed assertions, assertion relocation, early returns, masked shell failures, and skip markers with clean controls. Source notices are in [REVIEW_FIXTURE_LICENSES.md](REVIEW_FIXTURE_LICENSES.md).

Each of the six scored rules has a positive and a control. The benchmark compares the expected rule set with the observed set for each patch. It reports true positives, true negatives, false positives, and false negatives per rule and fixture origin. Additional findings are listed separately. An execution error is recorded separately and causes exit `2`. Label disagreements remain visible for review without becoming a CI gate.

Add a case with a small reproducible patch, its provenance, expected rules, and a reason for the labels. Label it before running the scanner. Keep actual public changes and controlled examples in their respective groups.

## Recorded comparison

On 2026-12-15 both released CLIs ran against the 15 fixtures from [v1.7.0](https://github.com/haiwei971-ui/ai-diff-audit/tree/v1.7.0/benchmarks) with zero execution errors. The earlier [PR #12](https://github.com/haiwei971-ui/ai-diff-audit/pull/12) comparison had the same counts. The rows below come from separate runs of the two release tags.

To reproduce, check out v1.7.0 for the runner and fixtures, then run the commands above with each CLI. The v1.6.2 checkout supplies only the baseline CLI.

| Fixture group | Version | True positives | False positives | False negatives |
| --- | --- | ---: | ---: | ---: |
| 5 public PR file diffs | v1.6.2 | 1 | 0 | 0 |
| 5 public PR file diffs | v1.7.0 | 1 | 0 | 0 |
| 10 controlled cases | v1.6.2 | 4 | 1 | 2 |
| 10 controlled cases | v1.7.0 | 6 | 0 | 0 |

The public subset has one labeled positive, for a compatibility skip. The differences between versions occur on the controlled early-return and helper-relocation cases. The counts describe this curated set. Broader accuracy needs more labeled real PRs.

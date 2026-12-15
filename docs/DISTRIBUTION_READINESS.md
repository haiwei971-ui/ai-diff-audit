# Distribution checks

[v1.7.0](https://github.com/haiwei971-ui/ai-diff-audit/releases/tag/v1.7.0) shipped on 2026-12-15 from `ff78660a1a12a25b718b601658b084ee09aac3bc`. The release provides a wheel, a source archive and `SHA256SUMS`. Download the Python artifacts from GitHub Releases. The [Marketplace Action](https://github.com/marketplace/actions/ai-diff-audit) uses the same repository.

The README and Quick Start check target v1.7.0. The historical v1.6.2 tag at `b19fd97adf9263764c88573c0c22dd79922a2ceb` remains the benchmark, upgrade and rollback baseline. CI builds for later commits are test artifacts only.

The Python 3.9 and 3.13 jobs build with hash-pinned dependencies, install the wheel and sdist in isolated environments, check CLI results and installed protocol resources, and exercise upgrade and rollback. Each job records the candidate SHA and archives its tested artifacts with SHA-256 checksums. The workflow does not publish to PyPI.

The shared protocol baseline is pinned to Guards commit `78ed4bf7684deaecaabbbc8fa3d388e44bcd483f`. Audit adds two explicitly checked native warning aliases for `TEST_ASSERTION_BYPASSED` and `ASSERTION_MOVED`; the installed adapter is exercised on actual CLI receipts. Older peer schemas do not include those two Audit-only findings.

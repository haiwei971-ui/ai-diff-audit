# Distribution checks

The candidate is 1.7.0; the upgrade and rollback baseline is the published v1.6.2 tag at `b19fd97adf9263764c88573c0c22dd79922a2ceb`. README examples for the stable baseline intentionally remain pinned to it.

The Python 3.9 and 3.13 jobs build with hash-pinned dependencies, install the wheel and sdist in isolated environments, check CLI results and installed protocol resources, and exercise upgrade and rollback. Each job records the candidate SHA and archives its tested artifacts with SHA-256 checksums. The workflow does not publish to PyPI.

The shared protocol baseline is pinned to Guards commit `78ed4bf7684deaecaabbbc8fa3d388e44bcd483f`. Audit adds two explicitly checked native warning aliases for `TEST_ASSERTION_BYPASSED` and `ASSERTION_MOVED`; the installed adapter is exercised on actual CLI receipts. Older peer schemas do not include those two Audit-only findings.

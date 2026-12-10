# Draft distribution checks

The stable release and the draft build both report `1.6.2`. The stable tag points to `b19fd97adf9263764c88573c0c22dd79922a2ceb`. The README Quick Start and GitHub Action examples continue to use that tag. A draft artifact is identified by its commit and checksum. Its package version alone cannot establish which code is installed.

## What CI verifies

On Python 3.9 and 3.13, CI downloads the hash-pinned build wheels, builds the candidate wheel and sdist, and installs each in its own clean environment using only the local build wheelhouse. It checks distribution metadata, licensing, CLI entry points, and representative audit outcomes. A separate environment starts on the tagged source, replaces it with the same-version draft wheel, then reinstalls the tagged source. The gate field in the receipt identifies the draft behavior and its disappearance verifies rollback.

The job summary records the exact candidate commit and both artifact checksums. The workflow keeps the packages inside the runner. The build tool lock pins downloaded wheels. The runner image, Python patch release, and bootstrapped pip remain variable.

## Draft integration

This draft carries the distribution checks started in [PR #10](https://github.com/haiwei971-ui/ai-diff-audit/pull/10), with P0 and P1 underneath it. Keep the testing changes from one package draft when preparing an eventual integration.

[PR #11](https://github.com/haiwei971-ui/ai-diff-audit/pull/11) holds the separate protocol candidate. Its cross-repository workflow uses Guards commit `78ed4bf7684deaecaabbbc8fa3d388e44bcd483f`. Before integrating that work, align the documentation with the workflow pin and register `TEST_ASSERTION_BYPASSED` and `ASSERTION_MOVED` across the shared registry and packaged adapter. Then verify conversion of real P0 receipts, including report-only results and unknown-rule errors.

GitHub source and the version-pinned action are the current distribution paths. Any future release needs a reviewed commit, an approved version, artifact checksums, and a verified rollback path. Retain the published tag at its current commit.

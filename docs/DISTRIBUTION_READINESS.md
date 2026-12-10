# Distribution readiness (unreleased)
 
PR CI builds wheel and sdist on Python 3.9 and 3.13, installs both outside the checkout and checks CLI behavior. Build tools are version- and SHA-256-pinned to official PyPI universal wheels in requirements-build.lock; the runner and Python patch versions remain mutable. No runtime dependencies. The sdist smoke environment inherits build tooling from the runner; this is not a fully isolated dependency audit.

## Release checklist (manual approval required)
- Confirm package ownership/name availability and Marketplace eligibility independently.
- Review all pending product PRs and choose a release commit; do not publish from this PR.
- Update package VERSION, pyproject and CHANGELOG together; run all tests.
- Build in a clean environment, inspect wheel/sdist metadata and contents, record SHA-256 checksums and retain artifacts.
- Configure PyPI Trusted Publishing for the exact repository, workflow and protected environment; require approval, grant id-token: write only to the publishing job. Do not use long-lived tokens.
- Create a release tag only after approval; verify tag points to reviewed commit. Publish the exact tested artifacts, then verify installation from PyPI.
- Marketplace publication is separate: review action metadata, README, licensing and immutable commit pin instructions. Do not move existing version tags.
- Record release URLs, hashes and rollback/yank procedure. Never overwrite an existing PyPI version.

Each successful matrix job archives its tested wheel, sdist and SHA256SUMS for 14 days. Download the artifact and run sha256sum --check SHA256SUMS in its extracted directory. Hashes verify integrity, not publisher trust or bit-for-bit reproducibility. Runner bootstrap pip is outside the lock.

No publishing workflow, credentials, tags, or release are created by this PR.

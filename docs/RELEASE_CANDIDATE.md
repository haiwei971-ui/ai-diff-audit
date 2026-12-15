# Harvey release candidate gate (2026-12-10)

> Archived planning notes from 2026-12-10. [AI Diff Audit v1.7.0](https://github.com/haiwei971-ui/ai-diff-audit/releases/tag/v1.7.0) shipped on 2026-12-15. See [distribution checks](DISTRIBUTION_READINESS.md) for the current release, baseline and protocol pin. All proposals and status statements below reflect the original review date.

## Candidate versions
- Diff Audit: 1.6.2 -> proposed 1.7.0rc1 / 1.7.0.
- Guards: 1.3.0 -> proposed 1.4.0-rc.1 / 1.4.0.
- Radar: source 1.3.0; documentation-only change; verify existing tags before deciding.
- Protocol: 0.1 schema; do not change wire version implicitly.
- Website: immutable preview SHA, no production deployment.

## Protocol synchronization
The original plan pinned Guards to 54dd7a97bbec926a6fc7779f2d76d2d7ad665dfd in cross-repository-protocol.yml. Update the registry, schema and adapter together in both repositories and the packaged Audit copy. Review Guards first, then update the Audit pin to the reviewed commit and rerun CI. A pin is reproducible, not a live drift monitor. Never delete the referenced commit before a durable release reference exists.

## Release gates
- Verify existing tags and published versions, package ownership and name availability.
- Verify PyPI project owner and Trusted Publisher repository/workflow/environment; require protected release environment and scoped OIDC only in publishing job. No publishing workflow is enabled by this document.
- Verify Marketplace listing ownership, unique action name, root action metadata, license and actual listing eligibility in GitHub UI.
- Update version constants and changelogs together, run full CI, build candidate artifacts and record SHA256. Never upload changed contents under an existing version.
- Verify latest integrated benchmark links, stable reproduction refs and Cloudflare preview after final website edits.
- Obtain explicit authorization before each merge, tag, release, upload or production deployment.

## Proposed sequence after authorization
Guards protocol baseline, Diff Audit protocol and package, Radar documentation if needed, website last. Review original overlapping PRs to avoid duplicate changes. Capture previous main SHAs, tags, package versions and production deployment ID before any action.

## Rollback
Stop subsequent steps on failure. Revert authorized merges via reviewed PRs (no force push). For a bad PyPI release, yank affected version and issue a new patch; do not overwrite files. Pin GitHub Action consumers to last known-good SHA. Restore previous Cloudflare production deployment only with authorization. Keep protocol compatibility and previous schema available. Record incident, evidence and rollback verification.

## Outstanding
Account-side PyPI and Marketplace settings, actual release/tag inventory, Cloudflare detailed build log, independent artifact download verification, final version approval. Prior preview 006759d7 / 7fe1a02 had owner-reported 10/10 manual acceptance. Production previously observed at 7e25987 / f299ab5a.

## Distribution scope decision (2026-12-10)
Owner deferred PyPI registration. GitHub source and existing Marketplace listing are the current distribution channels. PyPI ownership, Trusted Publishing and protected publishing environment are deferred gates for a future PyPI release, not prerequisites for GitHub-only distribution. Do not advertise pip or uvx registry installation until ownership and publication are verified. Keep build and install CI enabled. No publication authorized.

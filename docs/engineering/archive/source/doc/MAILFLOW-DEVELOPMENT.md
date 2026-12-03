# MailFlow development on the production host

Tracks #144; source is a separate checkout of RayzorDuff/mailflow. Run as the ordinary Linux user with sudo Docker access, never sudo the entire wrapper. No production environment variables, volumes, network or compose operations are needed. Test3 is optional.

## Baseline recorded 2026-11-30

Operator supplied logs for upstream e52c5266b7969c467c2327791a7f33f4d4557626: backend 4902 passed, 3 skipped; frontend 4814 passed, zero failed; lint, plugin lint, syntax, frontend build and both Docker builds succeeded. Production containers remained healthy and localhost HTTP 200 afterward. npm installation reported dependency advisories; production-only audit was not executed. Do not automatically force dependency upgrades. Baseline evidence applies to previous local wrappers, not these revised wrappers.

## Commands

Clone the fork into ~/mailflow (if not already present), configure upstream, fetch, and check out a clean committed feature revision. From RootedOps:

```bash
bash scripts/mailflow-dev-test.sh backend oauth integrations
bash scripts/mailflow-dev-test.sh frontend
bash scripts/mailflow-dev-build.sh backend
bash scripts/mailflow-dev-build.sh frontend
```

Backend filters are Vitest file-name substrings (multiple filters select matching files); frontend filters are explicit Node test file paths relative to frontend. Full mode runs both suites and frontend compilation, with disposable PostgreSQL. No filter means all tests for the selected component. Focused results are not full release acceptance. For managed provisioning choose actual affected account, admin, OIDC, ownership, encryption, migration and backup test paths; add new tests as needed. For Google include OAuth, integration, IMAP/SMTP and backup tests as relevant. Before deployment or upstream PR run full suite, production dependency audit and relevant integration acceptance. Review skips.

```bash
bash scripts/mailflow-dev-test.sh full
bash scripts/mailflow-dev-build.sh both
```

Builds tag local images by commit, retaining dedicated BuildKit cache. Tests install only needed component dependencies in disposable workspace (no persistent dependency cache yet). Both wrappers use a shared lock, minimum available memory 5000 MiB, sudo Docker, sequential checks and scoped cleanup; do not run concurrently. Test network is internal, no published ports; dependency installation and image builds require outbound registry access. Default paths ~/mailflow and ~/mailflow-dev; overrides MAILFLOW_REPO, MAILFLOW_DEV_DIR, MAILFLOW_DEV_CPUS and MAILFLOW_DEV_MEMORY (test limits only; default 2 CPU/3g). Keep logs private. No production deployment or registry push performed. Do not prune Docker globally. If cleanup is interrupted, inspect and remove only the exact mfdev run resources, never production containers or volumes.

Component builds do not produce a complete matched pair for a new revision; use both for a candidate release unless independently reviewed compatibility permits reuse. Existing local images are not durable backup artifacts. Production image selection, backup/restore compatibility and rollback remain separate work, requiring explicit approval before deployment. Revised wrappers need syntax and live host validation before acceptance.

## Custom release contract (2026-12-03)

The first custom release contains only MailFlow fork PR #1 (multiple Google OAuth applications); managed mailbox provisioning PR #2 remains a separate deliverable. OpsWorks consumes the eventual supported management APIs; it does not own image builds, deployment or recovery.

Operator evidence: backend at 74d31be3272a098a0259c3d46a13f1747818067a: 148 passed, 2 skipped; frontend compiled, two render failures. Corrected frontend at 20db3a19d794438f891a85e22480a1c61c7e27b4: 28 focused render tests passed, no failures. Subsequent repair-client change 227dac76aefe475a391fe61047f982962ba7e305 has not been tested. No full-suite acceptance of current head yet.

Run the production dependency audit from RootedOps before release:

```bash
bash scripts/mailflow-dev-audit.sh
```

Audit uses committed lockfiles and npm's live advisory service, no production volumes or environment. A nonzero exit can indicate vulnerabilities or a registry/network failure: examine both component reports in the private log. Do not force dependency upgrades. Frontend build-time dependencies and final runtime images also need review; lockfile audit alone is not an image scan.

### Image selection and recovery gate

The optional MAILFLOW_BACKEND_IMAGE and MAILFLOW_FRONTEND_IMAGE overrides preserve existing official images when unset or empty. Set both or neither; this is an operator contract, not yet an enforced Compose validation. Preserve the original MAILFLOW_VERSION and image references for rollback. Use the same reviewed source revision for both custom images. Do not enable a second Google client until the custom release and recovery path pass acceptance.

Preferred distribution: immutable registry digest references, published from a reviewed build, with a documented registry access procedure for the recovery operator. Do not put registry tokens into version control. A local dev tag is not an acceptable production recovery reference. If registry access cannot be assured, a separately verified image archive is required before deployment. Registry publication, image inventory integration and isolated restoration have not yet been implemented or validated. Do not treat these overrides alone as recovery support.

Before production approval:
- Record source SHA, both image IDs and digest references; verify labels and availability from a clean recovery environment.
- Verify Compose renders the original image names when overrides are empty and exactly the selected references when both are set; ensure unrelated services are unchanged.
- Verify backup of mailflow-postgres and private environment, including encryption key, and restore both custom images and database in isolation without contacting real mailboxes.
- Verify existing OAuth grants, repeated IMAP/SMTP refresh, repair, additional client consent and cross-user denial. Review rollback compatibility: old MailFlow cannot renew grants belonging to a second client. Once those grants exist, simply reverting images is not a complete rollback.
- Record explicit operator approval, maintenance and rollback procedure before production changes.

## Candidate release continuation

The original status above describes the starting point. Current implementation,
matched immutable build/publication checks, synthetic image upgrade/restore and
operator acceptance/rollback commands are maintained in
[MAILFLOW-CUSTOM-RELEASE-1.md](MAILFLOW-CUSTOM-RELEASE-1.md). RootedOps PR #180 is
based on merged 1.5.45; it does not change existing official image defaults or
provide production authorization. Full cross-variable validation is performed by
`mailflow_release.py`/`mailflow-deploy.sh`, not raw Compose interpolation.

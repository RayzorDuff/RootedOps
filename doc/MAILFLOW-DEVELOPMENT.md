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

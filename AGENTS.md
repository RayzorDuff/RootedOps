# RootedOps development instructions

## Integration architecture (normative)

Follow the [RootedOps integration architecture specification](https://github.com/RayzorDuff/RootedOps/blob/main/docs/engineering/specifications/integration-architecture.md) for all new or materially changed integrations. External means an independent application even on the same host (including ERPNext and WordPress/WooCommerce). Appsmith uses guarded owning-database operations internally; external business orchestration defaults to n8n. Preserve durable domain state, native application logic, authorization and idempotency. New standalone cross-application workers/timers or bypasses require documented justification and explicit operator approval before implementation. Specialized hardware/infrastructure workers remain appropriate. Provide remotely accessible correlated diagnostics and safe resume; use configurable authenticated API boundaries. Existing drift is tracked in [RootedOps #293](https://github.com/RayzorDuff/RootedOps/issues/293); do not undertake unapproved migrations or production changes.

## Scope and ownership

RootedOps owns shared infrastructure, deployment/recovery tooling, ERPNext extensions and cross-system integration services. MushroomProcess owns cultivation/inventory application schemas and exports. SignatureGate owns its application schema/workflows; SignatureGate-Appsmith owns its split UI source. BookWorks owns the generic document engine and publication tooling. Each publication collection owns its content, sources, editorial decisions and releases; do not move collection material or private references into the engine or other public repositories. Do not import unrelated feature branches or relocate another repository's source here.

## AgentWorks

AI worker infrastructure is the [AgentWorks](docs/engineering/specifications/agentworks.md) subsystem. Say "Omnigent" or "Symphony" only for those components. Do not rename existing scripts, services, settings or paths without an approved compatibility plan. Label its issues and PRs `agentworks`, and prefix its changelog entries "AgentWorks:".

## Find the source of truth

- Start at `docs/README.md`. It distinguishes operating guides, references and historical context.
- Service topology/configuration: `docker/`, `.env.example`, `nginx/` and their service-specific references.
- ERPNext behavior: `erpnext/apps/`; supported operator utilities: `erpnext/scripts/` and `erpnext/README_SCRIPTS.md`.
- Commerce contracts: `integrations/commerce/README.md` and the relevant implementation; database lineage remains application-owned.
- Backup/recovery user procedure: `docs/operations/backup-and-recovery.md`. Implementation: `backup/`, `scripts/host_recovery.py`, `scripts/recovery_bundle.py`, `scripts/full_restore.py`, `scripts/recovery_acceptance.py` and orchestration helpers.
- Release rules: `docs/DEVELOPMENT.md#release-maintenance`; root `CHANGELOG.md` is canonical.
- Detailed context: `docs/engineering/context/documentation-review.md`, the source archive index and recorded inventories. Retired paths are resolved through the consolidated archive lookup, not compatibility files.

Architecture: `docs/ARCHITECTURE.md`. Maintained contracts: `docs/SPEC.md`. Durable decisions: `docs/engineering/decisions/`. Current task instructions take priority over archived rollout/status text.

## Development and verification

Use a topic branch for substantial or operational changes. Follow `CONTRIBUTING.md`; its final-merge rule applies. Do not self-merge.

Useful existing checks:

```bash
make validate
python3 scripts/validate_release.py
python3 scripts/validate_coordinated_release.py
python3 scripts/check_documentation.py
python3 -m unittest discover -s tests -p 'test_<affected_topic>.py' -v
git diff --check
git diff --stat
git diff --summary
```

The test-pattern line is a template: select the actual affected suite. `make release-check` includes validation plus release consistency. Choose checks for the change; documentation work needs link/path/command review and metadata validation, not a new recovery or browser acceptance run. Inspect all deletions and mode changes before committing.

### CI-first testing and production resource protection

Use GitHub-hosted Actions as the default execution environment for comprehensive automated validation. Production infrastructure (including the production Linode, even when using an isolated AI worker account or worktree on that host) is not a general-purpose test runner.

- Run small, focused regression tests, syntax checks and diagnostics in the worker workspace as needed to develop and debug. Avoid repeatedly running the full test suite locally, especially on a production host.
- Push coherent checkpoints to the existing topic branch promptly and use GitHub-hosted runners for full commerce/application suites, native ERPNext and WordPress/WooCommerce integration tests, container-based acceptance, build-heavy checks, deployment simulations and recovery rehearsals. Extend the existing CI workflows when new behavior requires coverage; do not create redundant workflows or move tests to a production-hosted self-managed runner.
- Use isolated fixtures, synthetic data and disposable services in CI. Do not use production containers, databases, credentials, customer data or service endpoints for development tests.
- Inspect the applicable CI results and job logs, fix failures and rerun affected checks. Do not rerun a successful comprehensive CI suite on the production host without a specific, documented diagnostic need and operator approval. Do not omit required tests, weaken acceptance criteria or treat skipped tests as proof of acceptance merely to save time.
- Where a necessary test cannot run on GitHub-hosted runners, document the limitation and use a separately approved non-production evaluation environment. If none is available, report the outstanding acceptance gate to the operator rather than silently substituting production.
- Reserve production execution for explicitly authorized deployment, configuration/readiness verification, narrowly scoped operational diagnostics and post-deployment smoke checks. Repository or CI access does not authorize any production changes.

Report the tested revision, CI workflow/job outcomes, relevant local checks and outstanding acceptance gaps in the PR or worker handoff.

### Risk-based test selection and recovery acceptance

CI-first does not mean executing every available test for every change. Select the smallest sufficient set of checks based on the affected contracts, deployment surface and failure risks. Follow required branch checks and explicit acceptance criteria; do not disable or bypass them to shorten a run.

- Documentation, UI changes, ordinary application logic and routine schema migrations generally need affected unit, integration, migration or contract checks, not a fresh VM reboot, bare-metal restore or full recovery rehearsal. Escalate when their actual dependencies or risks warrant it.
- New or changed systemd units, timers, sockets, startup configuration or scheduled workflows require focused tests of installation, enablement, activation, dependencies, restart and relevant recovery behavior, including idempotency. Prefer targeted isolated checks over an entire cross-service recovery matrix when they provide sufficient evidence.
- Reserve full KVM reboot acceptance (including the manually dispatched `.github/workflows/commerce-reboot.yml`), bare-metal restore, and broad failure-injection rehearsals for material changes to the corresponding recovery or deployment mechanisms, major coordinated infrastructure releases where relevant, or explicitly required acceptance. Do not dispatch them reflexively on every PR or every commit.
- Reuse applicable successful CI and acceptance evidence for unchanged code and scenarios; record the revision and why the evidence remains applicable. Re-run affected checks for subsequent changes and run the required final PR checks. Do not claim old results validate changed behavior.
- Investigate failures sufficiently to distinguish a regression introduced by the change from an independently reproducible pre-existing defect or infrastructure flake. Fix in-scope regressions. For demonstrably unrelated failures, record evidence and track separately rather than expanding the assignment or repeatedly rerunning an expensive suite until green. Report any unresolved required acceptance gate to the operator; do not waive it yourself or represent a failed run as a pass.
- Document the rationale for any expensive optional acceptance run, and any outstanding acceptance gaps, in the PR or handoff. Perform release-level rehearsals once against the reviewed coordinated candidate where appropriate, rather than duplicating them across unrelated constituent PRs.

Create, verify, recover and rotate ERPNext integration users only with `scripts/provision_erpnext_integration_user.py` and a reviewed nonsecret profile in `config/erpnext-integration-identities/` (one dedicated role, explicit permission flags with Export off, a rationale per grant). Never hand-create integration users, roles, DocPerms or API keys, recreate an accepted identity, or rotate a credential without explicit operator authorization; restores only run `verify --after-restore`.

Generated deployment files, private `.env`, credentials, recovery receipts and logs stay outside Git. Appsmith artifacts owned by other projects must be regenerated through their owning repository's pinned exporter, never hand-edited here. Preserve workflow IDs/credential bindings and existing integration identities.

## Production and recovery boundaries

A repository edit does not authorize host deployment, migrations, account provisioning, live payments, external mail, postage, document submission or service recreation. Use explicit operator authorization and the reviewed operational procedure for those actions.

The Ubuntu bootstrap creates an isolated evaluation/recovery target. Fresh empty startup and restoring existing data are different paths. Never start restored application writers before the required isolation, routing and data checks. Preserve original snapshots/keys, failed target state, drift detection and exact image identity; never delete a marker to manufacture a clean target.

Distinguish source defaults from installation-specific settings. Preserve the scope of capture, independent restoration, application and external-provider acceptance; old checkpoint language is historical.

## Release and documentation policy

Routine development uses Git SHAs and an Unreleased changelog entry. Do not bump VERSION or create release directories per PR. Formal milestones, final tags and published release edits require operator review. Do not rewrite published tags/assets or historical evidence to erase earlier states.

Update an existing authoritative guide when behavior changes. User-facing guides explain the current task without issue history, acceptance metrics or prior-chat assumptions. Technical contracts, ADRs and scoped evidence belong in engineering material; use descriptive topic names for maintained procedures and link to deeper detail.

New current procedures use topic names, not issue/date names. Index decisions and scoped acceptance separately. Archive superseded instructions with original identities/hashes and clear non-authoritative status; inspect all dynamic/operational consumers before relocation. Keep human release notes concise and use them as the GitHub announcement; detailed closeout stays in engineering context.

Do not incorporate concurrent OrgWorks, MailFlow or commerce work without explicit scope. Other repositories retain their own review/release decisions. A documentation change does not authorize a version bump, final tag or production action.

Maintain `docs/` as the only primary documentation directory. Update authoritative guides instead of competing standalone documents. Do not create permanent CHATGPT_HANDOFF or equivalent development-session files; AI instructions belong in AGENTS.md with maintained specifications and engineering context. Keep the repository root and application directories focused on current software and legitimate code-adjacent references.

Keep temporary release preparation packets separate from published version notes. Archive completed packets with original paths, revisions and hashes. Use the consolidated historical lookup instead of obsolete-document placeholders. Preserve machine-readable contracts at deliberate documented locations, updating all actual consumers atomically; inspect cross-repository references and qualify immutable historical links with their original revisions. `LINODE_SETUP.md` is the sole retired-path exception: backup captures it as `linode-setup-md.tgz`, so preserve that identity and format.

# RootedOps development instructions

## Scope and ownership

RootedOps owns shared infrastructure, deployment/recovery tooling, ERPNext extensions and cross-system integration services. MushroomProcess owns cultivation/inventory application schemas and exports. SignatureGate owns its application schema/workflows; SignatureGate-Appsmith owns its split UI source. BookWorks owns document builds and approved publication content. Do not import unrelated feature branches or relocate another repository's source here.

## Find the source of truth

- Start at `docs/README.md`. It distinguishes operating guides, references and historical context.
- Service topology/configuration: `docker/`, `.env.example`, `nginx/` and their service-specific references.
- ERPNext behavior: `erpnext/apps/`; supported operator utilities: `erpnext/scripts/` and `erpnext/README_SCRIPTS.md`.
- Commerce contracts: `integrations/commerce/README.md` and the relevant implementation; database lineage remains application-owned.
- Backup/recovery user procedure: `docs/operations/backup-and-recovery.md`. Implementation: `backup/`, `scripts/host_recovery.py`, `scripts/recovery_bundle.py`, `scripts/full_restore.py`, `scripts/recovery_acceptance.py` and orchestration helpers.
- Release rules: `doc/RELEASE_PROCESS.md`; canonical changelog remains `doc/CHANGELOG.md` until its path dependencies are migrated.
- Detailed context and proposed destinations: `docs/engineering/context/documentation-review.md` and its machine-readable inventory. Existing `erpnext/CHATGPT_HANDOFF.*` are historical continuation records, not competing instructions overriding current source or this file.

A consolidated architecture overview, specification index and ADR directory are proposed in the documentation index. Until approved and written, use the concrete sources above; do not pretend those proposed files exist.

## Development and verification

Use a topic branch for substantial or operational changes. Follow `CONTRIBUTING.md`; its final-merge rule applies. The current editorial pilot specifically requires a **draft** PR despite the normal ready-for-review convention. Do not self-merge.

Useful existing checks:

```bash
make validate
python3 scripts/validate_release.py
python3 scripts/validate_coordinated_release.py
python3 -m unittest discover -s tests -p 'test_<affected_topic>.py' -v
git diff --check
git diff --stat
git diff --summary
```

The test-pattern line is a template: select the actual affected suite. `make release-check` includes validation plus release consistency. Choose checks for the change; documentation work needs link/path/command review and metadata validation, not a new recovery or browser acceptance run. Inspect all deletions and mode changes before committing.

Generated deployment files, private `.env`, credentials, recovery receipts and logs stay outside Git. Appsmith artifacts owned by other projects must be regenerated through their owning repository's pinned exporter, never hand-edited here. Preserve workflow IDs/credential bindings and existing integration identities.

## Production and recovery boundaries

A repository edit does not authorize host deployment, migrations, account provisioning, live payments, external mail, postage, document submission or service recreation. Use explicit operator authorization and the reviewed operational procedure for those actions.

The Ubuntu bootstrap creates an isolated evaluation/recovery target. Fresh empty startup and restoring existing data are different paths. Never start restored application writers before the required isolation, routing and data checks. Preserve original snapshots/keys, failed target state, drift detection and exact image identity; never delete a marker to manufacture a clean target.

Production grouped backups and integrated timer fencing are adopted. First unattended execution is routine monitoring, not a new release gate. Treat historical "pending" text as scoped to its original checkpoint, and retain distinctions between capture, independent restore, application and external-provider acceptance.

## Release and documentation policy

Routine development uses Git SHAs and an Unreleased changelog entry. Do not bump VERSION or create release directories per PR. Formal milestones, final tags and published release edits require operator review. Do not rewrite published tags/assets or historical evidence to erase earlier states.

Update an existing authoritative guide when behavior changes. User-facing guides explain the current task without issue history, acceptance metrics or prior-chat assumptions. Technical contracts, ADRs and scoped evidence belong in engineering material; use descriptive topic names for maintained procedures and link to deeper detail.

This editorial pilot stops after the inventory and six representative documents. Do not begin bulk migration, change version numbers or edit the published release body until the operator accepts the drafts. RootedOps alone is in scope; other repositories adopt the convention after this review. Proposed destinations are not authority to move files: first inspect script, test, installer, archive and CI consumers.

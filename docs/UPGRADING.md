# Upgrade and roll back

An upgrade is a reviewed change to an existing installation. Keep the current source revision, actual image/platform identities, private configuration, database/app schema state and a verified backup before changing it. A version label alone is not a reason to recreate healthy containers.

## Plan the change

1. Read the target human-facing release notes and compatibility record. Compare the actual installed revision with the target; do not assume a tag matches live configuration.
2. Separate metadata/documentation, host tooling, runtime, workflow and migration changes. Identify exactly which services and data contracts change.
3. Verify application ownership: RootedOps does not choose MushroomProcess/SignatureGate migrations or Appsmith artifacts for those projects.
4. Determine the maintenance window, writer suppression, approved actions and rollback boundary. Preserve the exact source/image/configuration to which rollback refers.
5. Back up and verify required data before deployment. A container image rollback does not undo schema/data migrations.

Use a clean reviewed checkout and retain existing Compose project/volume identities and private overrides. Pull or build only the selected images. Validate configuration privately, then recreate only affected services and verify their real runtime identity and health. Keep required original keys and signing material unchanged.

## ERPNext and application data

The existing `erpnext/deploy.sh --site YOUR_SITE --app payroll|commerce|all` performs a deployment: it requires main, pulls current main, copies committed app source, migrates, clears cache and restarts processes. It is not a read-only verification command and does not deploy an arbitrary detached tag. Use it only when that main-based workflow is the reviewed target; otherwise prepare a separately reviewed version-specific procedure rather than improvising container edits.

Do not replay previously installed application migrations merely to make metadata current. Reconcile the actual schema and migration contracts using the owning project. Preserve workflow IDs, authentication bindings, receipt identities and idempotency state when reconciling n8n definitions.

## Rollback

Before rollback, account for writes made after the backup and any incompatible migrations. Restore data only through a reviewed plan; do not overwrite newer records to restore an older version label. Prefer isolating and diagnosing a failed target before modifying the operational copy.

Grouped backup mode can fall back to global capture without restoring application databases. Reconcile private configuration and scheduler overrides, preserving fencing where approved and all drift/verification checks.

For releases, use [release maintenance](DEVELOPMENT.md#release-maintenance). The source version remains 1.6.0 through this documentation reconciliation. A later coordinated documentation milestone is planned separately; no new tag is implied by these edits.

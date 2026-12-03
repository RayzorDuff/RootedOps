# Operate RootedOps

Use the installation's reviewed Compose files, private override and existing project names. Commands that recreate a container, run a migration or enable an integration change the installation and require the appropriate operator approval.

## Routine administration

From the operational checkout, reconstruct the same `core` command prefix used during installation; do not omit its override. Inspect service states with `"${core[@]}" ps --all`, and inspect only the needed service's logs privately. Review memory, disk, database and certificate health, backup completion and scheduler failures. Logs can contain personal information, credentials or document content.

A configuration change generally requires recreating the affected container, not just restarting it. Review dependent services before applying `up -d --no-deps SERVICE`; `--no-deps` is appropriate only when the dependency configuration is unchanged. Do not use `down -v`, broad pruning or a new project name to repair a running installation.

## Find the task

| Task | Guide |
| --- | --- |
| Protect data, verify snapshots or recover | [Backup and recovery](operations/backup-and-recovery.md) |
| Manage payroll, banking and ERPNext app deployment | [Accounting and payroll](operations/accounting-and-payroll.md) |
| Operate catalog, customer, order and inventory integrations | [Commerce](operations/commerce.md) |
| Maintain WordPress, board documents and approved publications | [Websites and publication](operations/websites-and-publication.md) |
| Manage identity, application access and mailbox connections | [Identity and access](operations/identity-and-access.md) |
| Run scheduling, webmail, AI or the family sidecar | [Optional services](operations/optional-services.md) |
| Change versions or roll back | [Upgrading](UPGRADING.md) |
| Diagnose a failure | [Troubleshooting](TROUBLESHOOTING.md) |

First-run account creation belongs in [INSTALL](../INSTALL.md), not an unguarded recurring maintenance job. Outbound email, payment, account provisioning, signing and carrier operations need separate configured authority; a successful local health check does not authorize them.

## Preserve an operational record

Keep current domains, installed versions, overrides, required mounts, backup/scheduler account, secret custody and rollback references in a restricted installation record. Public engineering documentation should record generic behavior and sanitized evidence, not a copy of that record. Source history and acceptance archives help investigate past decisions but are not current operator instructions.

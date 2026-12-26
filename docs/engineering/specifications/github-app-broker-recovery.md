# GitHub App broker: backup and recovery contract

This is the interface that host backup, restore and bare-metal recovery must honour for the [GitHub App broker](../../operations/omnigent-github-app.md) (RootedOps #317). `scripts/github_broker_recovery.py`, `backup/backup-stack.sh` and the `github-broker` deployment component implement it. Change them together with the broker.

## Inventory

| Item | Path | Owner, mode | Recovery |
|---|---|---|---|
| Broker configuration | `/etc/rootedops/github-broker/config.json` | root, 0600 (directory 0700) | Capture as configuration: App ID, installation ID, key path, worker and operator accounts. No secret |
| App private key | path in `config.json`; example `/etc/rootedops/github-app/private-key.pem` | root, 0600; every parent root-owned, not group or world writable, no symlinks | Secret. Operator-held; restore from the operator's secret store or generate a new key on GitHub |
| Authorization policy | `meta/github-broker-backup.json`, or `rootedops-github export-policy` | captured by the host backup | `github_broker_recovery.py extract-policy BACKUP --output FILE`, then `rootedops-github import-policy FILE` |
| Orchestration database | `ROOTEDOPS_ORCHESTRATION_DB` (default `~/.local/state/rootedops/ai-worker-orchestration.db`) | operator, 0600 | **Not in the host backup.** Copy it with `sqlite3 FILE ".backup COPY"`; the backup records only its projects and counts |
| State database | `/var/lib/rootedops-github-broker/broker.sqlite3` | root, 0700 directory | **Never restore.** Holds assignments and audit history |
| Runtime | `/run/rootedops-github-broker/` (socket, `tokens.json`) | root | **Never capture or restore** |
| Programs | `/usr/local/libexec/rootedops-github/`, links in `/usr/local/bin` | root, not writable by others | Reinstall from the approved commit with `scripts/install_omnigent_github_broker.sh` |
| Unit | `/etc/systemd/system/rootedops-github-broker.service` | root, 0644 | Installed by the installer |
| Host launcher drop-in | `~/.config/systemd/user/omnigent-host.service.d/rootedops-github.conf` | each worker | Recreate per the runbook; it names the server URL and Omnigent venv |
| Session scratch | `~/.cache/rootedops-github/` | each worker | Disposable; regenerated per session |
| Managed workspaces | `~/omnigent-workspaces/sessions/` (lifecycle), `managed/` (by hand) | each worker | Ordinary workspace recovery; contain no credentials |

## Never restore

Tokens, `tokens.json`, the state database, or any assignment. As a backstop, the broker ends every open assignment if its database appears on a machine with a different `/etc/machine-id`; do not rely on that for a restore onto the same machine.

## Dependencies and order

systemd, Git 2.40 or later, `/usr/bin/gh`, `openssl`, Python 3, network access to `api.github.com`, Omnigent 0.24.0 for the launcher, and the worker and operator accounts with distinct user IDs.

1. Restore accounts and Omnigent.
2. Install the broker (`scripts/install_omnigent_github_broker.sh`, or `apply` of the `github-broker` component, which runs it), then `config.json` and the private key. Missing GitHub credentials leave this component unconfigured and do not block the rest of a clean install.
3. `systemctl daemon-reload && systemctl enable --now rootedops-github-broker` (the unit waits for `network-online.target` and does nothing without `config.json`).
4. `rootedops-github health`, then `import-policy`. Repository identities are checked against GitHub; a renamed or replaced repository stops the import for review.
5. Enable the `gh` shim and recreate the launcher drop-ins. Start the Omnigent hosts.
6. Run `ai_issue_lifecycle.py auth-reconcile` against the restored orchestration database, which may still list credentials as active.
7. Open new assignments. A restored open task needs a new attempt before it has access.

Worker hosts do not need the broker to start; managed sessions are refused until it runs.

## Post-restore acceptance

`rootedops-github health` (App, installation, permissions), `rootedops-github list` (policy present, no assignments), `rootedops-github leases` (empty), then qualification rows 1, 2, 3 and 14 from the [runbook](../../operations/omnigent-github-app.md#live-operator-authorized) on a disposable repository. A restore is not accepted on `health` alone.

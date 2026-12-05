# Backup and recovery

Use this guide to protect an existing RootedOps installation, monitor its backups and recover into a separate isolated environment. Backup and recovery require administrator access to Docker and the private installation configuration.

The backup entry point is `backup/backup-stack.sh`. Full isolated recovery uses `scripts/host_recovery.py`, `scripts/full_restore.py` and `scripts/recovery_acceptance.py`. The older `backup/restore-stack.sh` remains a legacy recovery path; it is not an interchangeable full-stack recovery command.

## What a backup contains

A complete timestamped recovery bundle contains:

- Logical SQL dumps and persistent application volumes for the installed databases and services.
- Required mounted files, configuration and encryption material, including separately deployed websites and scheduling services when installed.
- A recovery inventory describing installed groups, required payloads and exact runtime image identities/platforms.
- Verified registry digest references for published images and archived bytes for custom images without a verified published source.
- File checksums and metadata needed to validate the snapshot and its recovery prerequisites.

Treat the entire bundle as sensitive. It can contain business records, credentials and signing material. Keep its destination access-controlled and preserve the original files together. A directory with valid checksums but missing required payloads is not a complete recovery bundle; inventory validation is required too.

## Configure backups

Use the operational checkout and its existing private `.env`. The script loads that file; scheduled runs must use the correct Unix account, rclone configuration and noninteractive sudo permissions. It does not install a schedule for you.

| Setting | Purpose |
| --- | --- |
| `REMOTE_BACKUP_ROOT` | Remote root; the script adds `BACKUP_PREFIX` and a timestamp. |
| `BACKUP_PREFIX` | Installation backup namespace; default `rootedops`. |
| `RCLONE_CONFIG_FILE` | Optional explicit rclone credential configuration for unattended runs. |
| `LOCAL_STAGING_PARENT` | Local temporary snapshot storage; default `/var/tmp/rootedops-backups`. |
| `KEEP_DAILY_DAYS` | Daily retention window; default `7`. |
| `BACKUP_QUIESCE_MODE` | `global` or `grouped`; source default is `global`. |
| `BACKUP_FENCE_COMMERCE_TIMERS` | Enable the two supported commerce timer safeguards; source default is `false`. |
| `BACKUP_COMMERCE_DRAIN_SECONDS` | Shared writer-drain timeout; default `300` seconds. |

Choose these settings for your installation after reviewing writers and recovery requirements. They are not inferred from another deployment. An explicitly supplied `BACKUP_QUIESCE_MODE` takes priority over `.env`; check scheduler overrides when confirming the effective mode.

Maintain the existing schedule through its actual scheduler. Do not add a second cron entry while troubleshooting. Ensure staging has room for SQL dumps, archives and any custom images, and that the backup account can reach its configured remote. An unavailable required mount or changed inventory should fail the backup rather than produce a partial substitute.

## Choose the consistency mode

**Global mode** holds the captured application writers stopped for the shared snapshot interval and then resumes those previously running. It provides a wider common pause, but cannot make unknown external writers participate automatically.

**Grouped mode** captures one dependency group at a time and resumes it before capturing the next. Unrelated groups can remain available. It provides consistency within each reviewed group, not a globally atomic snapshot across independent groups.

The groups cover operations, documents, communications, identity, chat and scheduling. The operations group keeps the main commerce/database/application dependencies together. Review cross-group integrations and external writers when changing the installation. Optional Minecraft capture is handled separately.

Both modes retain inventory drift checks, archive validation, checksums, remote verification and retention safeguards. Grouped mode is not permission to bypass a failed inventory check.

### Commerce timer fencing

With fencing enabled, the backup stops future triggers from `dank-customer-sync.timer` and `dank-woo-stock.timer`, then waits for their corresponding service work to finish successfully. It does not terminate in-flight writers. A failed service or drain timeout aborts before SQL/file capture.

Only timers active before backup are restarted. Timers remain fenced through remote publication and retention; container/timer cleanup also runs on failure, interrupt or termination. A hard kill or host power loss cannot run shell cleanup and requires manual state reconciliation.

This safeguard covers those two reviewed timer/service pairs. It does not block manual sync commands, other schedulers or external providers. Keep those writers out of the maintenance window. Before enabling fencing on another installation, verify unit names, oneshot behavior and the backup owner's sudo access.

### Scheduler and configuration review

Inspect the existing scheduler as its backup owner: `crontab -l` and `sudo systemctl list-timers --all`. Confirm the actual user, working directory, command, logging, time/timezone and environment overrides. Never infer the active schedule from a historical packet. Use `sudo systemctl cat dank-customer-sync.timer dank-customer-sync.service dank-woo-stock.timer dank-woo-stock.service` privately to check oneshot behavior, restart policy and noninteractive privileges; unit configuration can contain secrets.

When changing mode, preserve a private permission-restricted copy of `.env` and reconcile duplicate assignments before editing `BACKUP_QUIESCE_MODE` and `BACKUP_FENCE_COMMERCE_TIMERS`. Reconcile any scheduler override separately while retaining its timing and owner. Do not add another schedule. With fencing enabled, inspect timer ActiveState/NextElapseUSecRealtime and service ActiveState/Result/Type before and after scheduled runs. Confirm writer drain precedes the operations snapshot, previously inactive timers stay inactive and the next ordinary executions succeed. No additional release gate or repeated full restore is implied by this routine monitoring.

## Run and monitor

Run manual backups as the same configured account used by the scheduler, from the existing operational checkout, in a planned service window. This command captures a real backup and briefly interrupts relevant services:

```bash
umask 077
bash backup/backup-stack.sh
```

For an approved diagnostic capture that must preserve all remote snapshots:

```bash
SKIP_BACKUP_PRUNE=true bash backup/backup-stack.sh
```

A host lock prevents overlapping backup runs. Success requires the final `Backup complete: ...` message and a zero exit status. Restart messages alone do not establish success: the failure cleanup path also restarts services.

After a scheduled run, check:

1. Completion time, exit status and the new remote timestamp directory.
2. Successful local inventory/checksum validation and the final remote comparison.
3. Expected container health, restored timer states and the next successful commerce executions.
4. Available remote quota and staging space; preserve private failure logs when a run fails.

The script verifies the staged files against the remote before pruning. Its final rclone check is one-way: every local staged file must match remotely. It is not an assertion that no extra remote file could exist.

Retention keeps every snapshot in the daily window, the latest snapshot per ISO week within the current calendar month outside that window, and the latest snapshot per older calendar month. There is no fixed expiry for the retained monthly snapshots. Pruning permanently removes eligible timestamp directories within this backup prefix; it does not empty the remote's general trash. Review retention and storage costs before changing it.

Local staging is temporary and is removed during cleanup, including on failure. Use the remote timestamp and private logs to establish what was published; never assume an interrupted local directory is a finished backup.

## Recover existing data

Recovery restores data into a **fresh, isolated target**, not over an operating installation. Keep the original snapshot read-only after transfer, preserve failed targets for diagnosis and record the selected source revision and image identities. Do not combine payloads from different timestamps.

### 1. Prepare without starting applications

Use the preparation steps in [Getting started](../../GETTING_STARTED.md) through bootstrap and validation only. **Stop before its empty-install `start` command.** Existing containers, volumes and restore markers are not a clean recovery target.

The shared bootstrap provisions the three native AI agent accounts and binaries on every fresh Test* or production recovery host. See [native development agents](../../GETTING_STARTED.md#native-development-agents). OAuth login, SSH public-key enrollment and identity verification are explicit post-bootstrap steps, not restored application payloads. Do not archive agent homes or copy live authentication stores into recovery targets. If restoring an already prepared host, verify the binaries and permissions; run the standalone reviewed provisioning script if missing. Do not run the full bootstrap over a live deployment.

Use the reviewed source compatible with the backup. A newer code checkout is not permission to migrate recovered data. Preserve the original ERP site, n8n/Appsmith encryption, identity, mail and scheduling keys required by the inventory. Do not source an archived `.env` as shell code or replace missing keys with fresh ones.

### 2. Download and validate a complete snapshot

As the account with the configured rclone remote, substitute the selected remote path:

```bash
umask 077
install -d -m 700 "$HOME/restore-input"
rclone copy YOUR_REMOTE:YOUR_BACKUP_ROOT/rootedops/SELECTED_TIMESTAMP "$HOME/restore-input"
(cd "$HOME/restore-input" && sha256sum --check SHA256SUMS)
python3 scripts/recovery_bundle.py validate "$HOME/restore-input"
```

Use a new, empty input directory. Check that `SHA256SUMS`, `meta/`, `db/`, `volumes/`, `bind_mounts/` and any required `images/` content retain their recorded layout. If a path/checksum or required payload fails validation, resolve the input problem; do not edit the manifest to make it pass.

### 3. Prepare exact images, preflight and restore

Determine `ERP_SOURCE_SITE` from the archived ERP site directory, not a remembered hostname. Replace the placeholder below with that reviewed name. From the RootedOps checkout:

```bash
ERP_SOURCE_SITE='ARCHIVED_ERP_SITE_NAME'
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --prepare-images
sudo python3 scripts/host_recovery.py validate "$PWD/.test-deployment"
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --source-site "$ERP_SOURCE_SITE" --check-only
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --source-site "$ERP_SOURCE_SITE"
```

Image preparation verifies digests, platform identities and required custom image bytes without starting containers. Restoration uses isolated projects, preserves required original keys and quarantines recovered production binds. It leaves application writers stopped.

If restoration fails after `RESTORE_STARTED` is written, inspect the preserved target and receipts. Do not remove the marker and retry blindly. Recovery does not turn an incomplete target into a fresh one automatically.

### 4. Verify data before enabling writers

```bash
install -d -m 700 "$HOME/recovery-evidence"
sudo python3 scripts/recovery_acceptance.py "$PWD/.test-deployment" "$HOME/restore-input" \
  --source-site "$ERP_SOURCE_SITE" --volumes \
  --report "$HOME/recovery-evidence/data-acceptance.json"
```

The report path must be new. Check database counts, required keys, exact images and restored file/link comparisons. Keep the report private. These checks establish data recovery within their scope; they do not establish every application permission or external integration.

Before application startup, inspect saved datasource destinations and disable recovered workflows, workers, scheduled tasks and outbound integrations. Preserve internal networking and test-only signing. Environment variables alone do not rewrite URLs stored inside Appsmith, n8n or application databases.

There is no generic safe "start everything" command for recovered production data. Use a reviewed service-by-service startup plan and verify authenticated application access before enabling more writers. **Do not run `host_recovery.py start` on the recovered environment.** For persistent execution across disconnects, the existing controller uses sealed plans, explicit startup hooks and durable receipts described in [recovery contracts](../engineering/specifications/recovery.md). The [source record index](../engineering/archive/README.md) retains detailed transport/fixture recipes for maintainers; they must be reconciled with the chosen target and current source.

## Failure handling and rollback

A failed backup should retain its safety checks and alert the operator. Investigate inventory drift, missing mounts, space/quota, credentials or writer-drain failure before retrying. Do not disable drift detection or manually fill missing archives from another date.

If grouped capture causes an operational problem, return the private mode setting to `global` and reconcile any scheduler override. Retain fencing where approved. Reverting the mode does not require database restoration or application recreation.

After a crash, inspect actual container and timer states against the pre-run record; restore only previously active services. Do not start a timer merely because it exists or is enabled. A recovery rollback is a separate reviewed data operation and must account for writes made since the selected backup.

## Verify your protection plan

Confirm successful capture, remote verification and service recovery on your installation. Plan independent isolated restoration at an appropriate interval; data, authenticated application and external-provider checks have different scopes. Existing project acceptance is retained in [engineering acceptance records](../engineering/acceptance/README.md), including its limitations. Do not treat another installation's acceptance as a substitute for your own operational monitoring.

## Linode AI Bubblewrap prerequisites

Fresh Ubuntu 24.04 Linode AI provisioning runs `scripts/linode_ai_sandbox.py reconcile` after creating the three dedicated accounts. To reconcile an existing AI host, an administrator can run the same command as root. It installs the Ubuntu `bubblewrap` and `apparmor-profiles` packages, then copies the distribution profile from `/usr/share/apparmor/extra-profiles/bwrap-userns-restrict` to `/etc/apparmor.d/bwrap-userns-restrict` only when the destination is absent. A differing destination or conflicting operator profile stops reconciliation without overwriting it. The helper loads the distribution profile only when neither required profile is already loaded, and verifies both `bwrap` and `unpriv_bwrap`.

The helper requires `kernel.apparmor_restrict_unprivileged_userns=1` and never changes that setting. It runs an isolated Bubblewrap probe independently as `ai-edanks`, `ai-dank` and `ai-rooted`. Package versions, profile path and SHA-256 provenance, loaded profile names, sysctl value, and each account result are recorded in the root-only `/var/lib/rootedops/mac-ai/linux-sandbox-qualification.json`. This host prerequisite can be reconciled without a reboot.

Run the same reconciliation after rebuilding or recovering an Ubuntu AI Linode, before qualifying its native agent clients. The package and namespace probes qualify host prerequisites only; Antigravity or Codex native execution still requires its own exact sandbox, scope, denied-action and artifact-recovery acceptance. On Ubuntu 24.04, the distribution package's `bwrap-userns-restrict` profile is the narrow remediation. Do not disable the system-wide AppArmor user-namespace restriction. If another profile is already loaded or the destination differs, preserve the host and resolve that profile conflict explicitly.

The operator's 2026-12-05 production evidence for this remediation is recorded in [RootedOps issue #191 comment](https://github.com/RayzorDuff/RootedOps/issues/191#issuecomment-7445834406): Bubblewrap 0.9.0-1ubuntu0.3, apparmor-profiles 4.0.1really4.0.1-0ubuntu0.24.04.9, loaded `bwrap`/`unpriv_bwrap`, and exit code 0 for all three dedicated users, with the global restriction still set to 1.

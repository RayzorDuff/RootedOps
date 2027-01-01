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
| `BACKUP_FENCE_COMMERCE_TIMERS` | Enable commerce writer timer fencing; source default is `false`. |
| `BACKUP_COMMERCE_DRAIN_SECONDS` | Shared writer-drain timeout; default `300` seconds. |

Choose these settings for your installation after reviewing writers and recovery requirements. They are not inferred from another deployment. An explicitly supplied `BACKUP_QUIESCE_MODE` takes priority over `.env`; check scheduler overrides when confirming the effective mode.

Maintain the existing schedule through its actual scheduler. Do not add a second cron entry while troubleshooting. Ensure staging has room for SQL dumps, archives and any custom images, and that the backup account can reach its configured remote. An unavailable required mount or changed inventory should fail the backup rather than produce a partial substitute.

### Operational checks

A backup succeeds only when the data is verified **and** applications work afterwards.

| When | Check | On failure |
| --- | --- | --- |
| Before any interruption | External mounts (type, remote, read-only, access by Docker and the consumer, denial to unrelated accounts), backup destination, services already failing, endpoints | Nothing is stopped |
| Before stopping, before and after archiving mounted files | The same mounts, not replaced since preflight | Stopped services are resumed; nothing is published |
| After restart (each group in grouped mode) | Running, healthy where a healthcheck exists, still running shortly after, consumer can read its documents | Grouped mode stops no further group |
| After the remote transfer | The same, plus HTTP probes, then restored commerce timers and no residual outage | `latest` is not advanced, nothing is pruned, exit status is nonzero |

In global mode a snapshot taken before a readiness failure is still uploaded and verified, but it is not reported as a success.

| Setting | Purpose |
| --- | --- |
| `BACKUP_HTTP_PROBES` | Public URLs to check, for example your site home pages. `URL` accepts 2xx and 3xx; `URL\|200,401` lists exact codes. Redirects are not followed. Running WordPress loopback ports are added automatically. |
| `BACKUP_EXPECTED_DOWN_SERVICES` | Containers or services you left down or unhealthy on purpose. A cleanly stopped container (`docker stop`) is already treated as deliberate. |
| `BACKUP_ALERT_COMMAND` | Executable run after a failed backup with the diagnostics directory as argument. |
| `BACKUP_READINESS_SECONDS` | Time allowed for services to recover; default `300`. |
| `BACKUP_DIAGNOSTICS_DIR` | Default `$LOCAL_STAGING_PARENT/diagnostics`. |
| `ROOTEDOPS_MOUNT_DENIED_USERS` | Accounts that must not read document mounts; default every `ai-*` account. `nobody` is always tested. |

Each run keeps a private directory with `events.jsonl`, service states before and after, and `status.json`; `last-success` names the newest fully successful timestamp. `status.json` says `success: true` only for a completed backup with verified recovery; preflight-only and image-plan runs record `not-a-backup`. They hold names, states and codes, not credentials or document names. RootedOps has no built-in notification service: failures print `ALERT:` lines to standard error, so make sure the scheduler mails or records them, or set `BACKUP_ALERT_COMMAND`. Outages that start between backups are not detected by this script; use external uptime monitoring for that.

The backup account needs noninteractive sudo for Docker and for the access probes, which run `sh`, `setpriv`, `stat` and `ls` through `sudo -n`. Check this with the preflight-only run below before relying on the schedule.

To run every check without stopping, capturing, uploading data or pruning (set this on the command line; a value in `.env` is ignored):

```bash
BACKUP_PREFLIGHT_ONLY=true bash backup/backup-stack.sh
```

## Choose the consistency mode

**Global mode** holds the captured application writers stopped for the shared snapshot interval and then resumes those previously running. It provides a wider common pause, but cannot make unknown external writers participate automatically.

**Grouped mode** captures one dependency group at a time and resumes it before capturing the next. Unrelated groups can remain available. It provides consistency within each reviewed group, not a globally atomic snapshot across independent groups.

The groups cover operations, documents, communications, identity, chat and scheduling. The operations group keeps the main commerce/database/application dependencies together. Review cross-group integrations and external writers when changing the installation. Optional Minecraft capture is handled separately.

Both modes retain inventory drift checks, archive validation, checksums, remote verification and retention safeguards. Grouped mode is not permission to bypass a failed inventory check.

### Commerce timer fencing

With fencing enabled, the backup stops future triggers from `dank-customer-sync.timer`, `dank-woo-stock.timer` and, where installed, the scoped `rootedops-stock-publisher.timer`, the WooCommerce scheduler `rootedops-woo-scheduler.timer`, the USPS label timer `dank-usps-label@production.timer` and the other commerce writer timers, then waits for their corresponding service work to finish successfully. It does not terminate in-flight writers. A failed service or drain timeout aborts before SQL/file capture.

Only timers active before backup are restarted. Timers remain fenced through capture and remote verification. They are restored, and confirmed active, before `latest` is advanced or anything is pruned; a timer that does not come back fails the backup. Container/timer cleanup also runs on failure, interrupt or termination. A hard kill or host power loss cannot run shell cleanup. After a reboot, an [enrolled host](commerce.md#reboots-pauses-and-restores) starts the commerce timers that the backup had stopped; containers that the backup had stopped, and other timers, require manual state reconciliation.

A host without `dank-woo-stock.timer` is accepted only when `rootedops-stock-publisher.timer` is installed.

This safeguard covers the reviewed timer and service pairs only. It does not block manual sync commands, other schedulers or external providers. Keep those writers out of the maintenance window. Before enabling fencing on another installation, verify unit names, oneshot behavior and the backup owner's sudo access.

### Scheduler and configuration review

Inspect the existing scheduler as its backup owner: `crontab -l` and `sudo systemctl list-timers --all`. Confirm the actual user, working directory, command, logging, time/timezone and environment overrides. Never infer the active schedule from a historical packet. Use `sudo systemctl cat dank-customer-sync.timer dank-customer-sync.service dank-woo-stock.timer dank-woo-stock.service` privately to check oneshot behavior, restart policy and noninteractive privileges; unit configuration can contain secrets.

When changing mode, preserve a private permission-restricted copy of `.env` and reconcile duplicate assignments before editing `BACKUP_QUIESCE_MODE` and `BACKUP_FENCE_COMMERCE_TIMERS`. Reconcile any scheduler override separately while retaining its timing and owner. Do not add another schedule. With fencing enabled, inspect timer ActiveState/NextElapseUSecRealtime and service ActiveState/Result/Type before and after scheduled runs. The fence also stops and drains order admission when its units are installed, and stops the catalog request endpoint sockets and waits for any running catalog request to finish. Confirm writer drain precedes the operations snapshot, previously inactive timers stay inactive and the next ordinary executions succeed. No additional release gate or repeated full restore is implied by this routine monitoring.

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

A host that already ran commerce keeps a standing authorization in `/var/lib/rootedops-commerce`, which backups never contain. `backup/restore-stack.sh`, `scripts/full_restore.py` and `scripts/commerce_restore.py` fence such a host before they change data. For any other restore on an operating host, including a single database, [fence it yourself first](commerce.md#after-a-restore). That section also covers a provider image of the whole disk.

### 1. Prepare without starting applications

Use the preparation steps in [Getting started](../../GETTING_STARTED.md) through bootstrap and validation only. **Stop before its empty-install `start` command.** Existing containers, volumes and restore markers are not a clean recovery target.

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

Restored n8n workflows keep their published state. Before n8n starts against recovered data, plan to unpublish integration dispatchers (`python3 scripts/install_n8n_workflows.py unpublish --workflow-id ...`); the catalog endpoints stay disabled regardless, because their authorizations are never captured, so a published catalog dispatcher only records failed *disabled* executions. Reauthorize each endpoint with `deploy_commerce_release_b.py enable-catalog` and publish its workflow only after the checks below ([commerce catalog enablement](commerce.md#install-and-enable-administrator-once-per-host)). Re-running the deployment on the restored host is safe: identities, workflows, units and projections that already match are reused, never duplicated. MushroomProcess's catalog link origins (`mp_catalog_channel_config`: `public_origin`, `admin_origin`, `erp_origin`) are restored with the production values, so the ERPNext, WooCommerce admin and product links in **Inventory & Commerce Mapping** would open production. Both restore paths fence any production origin to `https://restored-link-origin.invalid` right after the carrier fence, and the restore receipt records this. Before anyone opens the page, check the restored database and point the links at the isolated hosts declared for this target (`/etc/rootedops/isolated-commerce-targets/<id>.json`, root-owned):

```bash
sudo python3 scripts/commerce_link_origins.py check \
  --docker-container "$MP_CONTAINER" --user "$MP_OWNER" --database "$MP_DATABASE"
sudo python3 scripts/commerce_link_origins.py reconcile --isolated-target "$TARGET_ID" \
  --docker-container "$MP_CONTAINER" --user "$MP_OWNER" --database "$MP_DATABASE"
```

`check` exits non-zero while any production origin remains. `reconcile` accepts only `.test` hosts from a root-owned declaration whose MushroomProcess database matches, reports the before and after state, and changes nothing on a repeat run. These origins are links only; workers use their own destinations.

Verify restored ERPNext integration identities with `scripts/provision_erpnext_integration_user.py verify --after-restore` for each profile in use ([ERPNext integration identities](identity-and-access.md#erpnext-integration-identities)). It only reads: it never creates users, rotates keys or authorizes an integration, and integrations stay unauthorized until an administrator authorizes each one.

There is no generic safe "start everything" command for recovered production data. Use a reviewed service-by-service startup plan and verify authenticated application access before enabling more writers. **Do not run `host_recovery.py start` on the recovered environment.** For persistent execution across disconnects, the existing controller uses sealed plans, explicit startup hooks and durable receipts described in [recovery contracts](../engineering/specifications/recovery.md). The [source record index](../engineering/archive/README.md) retains detailed transport/fixture recipes for maintainers; they must be reconciled with the chosen target and current source.

### Appsmith datasource recovery

Recover the same Appsmith image and the complete `appsmith_stacks.tgz` volume
including the embedded MongoDB datasource records and instance configuration.
If MongoDB is external, inventory and back it up separately. Preserve the
effective Appsmith encryption password and salt together in protected recovery
storage. For installations using the stack's `configuration/docker.env` keep
it in the protected archive. If deployment configuration overrides either key,
preserve those effective values and the original precedence. An application
JSON export complements the instance backup for application rollback. The
active workspace datasource IDs and encrypted credentials live in MongoDB.
[Appsmith disaster recovery](https://docs.appsmith.com/getting-started/setup/instance-management/disaster-recovery).

Restore to a fresh isolated destination with production egress blocked before
Appsmith starts. Verify the restore archive and effective encryption
configuration without printing keys. Confirm the restored workspace and apps,
the original datasource IDs and their settings, and authenticated read-only
probes against isolated fixtures. Exercise the same application update and
rollback gate from [MushroomProcess application maintenance](https://github.com/RayzorDuff/MushroomProcess/blob/main/docs/operations/application-maintenance.md).
Keep any production-origin bindings inert until reviewed. Keep order operator
authorization, projected credentials and network rules out of restored
activation state.

## Failure handling and rollback

If a backup reports `ALERT:`, read the named service and code, then the diagnostics directory. Nothing is repaired automatically except restarting what the backup stopped. For a document mount, follow [mount recovery](websites-and-publication.md#restarts-mount-loss-and-manual-recovery). For a container, inspect `sudo docker inspect` and its logs privately, correct the cause and start only that container. A `preflight` refusal means nothing was interrupted.

A failed backup should retain its safety checks and alert the operator. Investigate inventory drift, missing mounts, space/quota, credentials or writer-drain failure before retrying. Do not disable drift detection or manually fill missing archives from another date.

If grouped capture causes an operational problem, return the private mode setting to `global` and reconcile any scheduler override. Retain fencing where approved. Reverting the mode does not require database restoration or application recreation.

After a crash, inspect actual container and timer states against the pre-run record; restore only previously active services. Do not start a timer merely because it exists or is enabled. A recovery rollback is a separate reviewed data operation and must account for writes made since the selected backup.

## Production acceptance after a change to backup or mounts

These steps interrupt production and need the operator's approval. Do them in order, in a maintenance window, with provider console access. Record the revision and results.

### Deploy

New backup code takes effect as soon as the operational checkout is updated, so finish these steps before the next scheduled run.

```bash
git -C /path/to/RootedOps rev-parse HEAD        # record the previous revision
git -C /path/to/RootedOps pull --ff-only
sudo python3 scripts/external_mounts.py install --operator OPERATOR_ACCOUNT   # add --restart if RESTART_PENDING
sudo python3 scripts/external_mounts.py migrate-env
sudo python3 scripts/external_mounts.py deploy
sudo python3 scripts/external_mounts.py verify
```

Then add your public home pages to `BACKUP_HTTP_PROBES` and run `BACKUP_PREFLIGHT_ONLY=true bash backup/backup-stack.sh` as the scheduled backup account. To roll back, check out the recorded revision and run `rollback` first if the units changed.

### Supervised backup without pruning

```bash
SKIP_BACKUP_PRUNE=true bash backup/backup-stack.sh
```

Confirm `Backup complete`, exit status 0, `status.json` with `success: true` and no residual outages, the public sites, commerce timers, and a signed-in Board Portal document retrieval.

### Controlled reboot

1. Confirm `systemctl is-enabled rclone-rootedpsyche-board.service rootedops-board-consumer.service` and `verify`.
2. Record running containers and active timers, then reboot.
3. Confirm the mount and `verify` succeed, WordPress and its database run, public endpoints answer, and timers match the record.
4. Run the preflight-only check again.

A full recovery acceptance additionally restores a snapshot into an isolated target as described above. The restore keeps captured Board documents in the quarantined bind directory; it never writes into a Drive mount.

## Verify your protection plan

Confirm successful capture, remote verification and service recovery on your installation. Plan independent isolated restoration at an appropriate interval; data, authenticated application and external-provider checks have different scopes. Existing project acceptance is retained in [engineering acceptance records](../engineering/acceptance/README.md), including its limitations. Do not treat another installation's acceptance as a substitute for your own operational monitoring.

For a credential-free clean Test3 development rebuild (without restoring production data or credentials), follow [Test3 clean bare-metal reinstallation](test3-clean-rebuild.md). Use `scripts/recovery_artifact_cleanup.py` to inventory recovery-side disks, caches, staging directories, and evidence by allocated and apparent size before authorizing any cleanup.

## Optional Omnigent service

Test recovery code with `make recovery-test` (`scripts/run_recovery_tests.sh`). It puts stubs for `sudo`, `systemctl` and `docker` on `PATH`, so a test that reaches for a real service fails. Do not run the recovery tests another way on a host that serves production: checkouts older than this entry point include a test that fenced commerce workers when run by a sudo-capable user.

This covers the control plane. Worker hosts and interrupted work are [AgentWorks](../engineering/specifications/agentworks.md#maintenance-responsibility) recovery concerns that this capture does not include. Conversational chat is reinstalled with its [managed activation](agentworks-chat.md#managed-activation-claude-subscription).

When Omnigent is installed, the recovery inventory includes its PostgreSQL database and `/data` artifact volume as the `omnigent` optional group. Nightly capture archives its database and artifacts in both global and grouped (`chat`) modes and retains required OIDC/database secrets in the protected backup metadata. Keep those backups access restricted. Fresh TestN configuration generates new secrets, blanks the OIDC client identity, assigns the test hostname, and leaves `COMPOSE_PROFILES` empty; full TestN restore keeps the freshly generated `OMNIGENT_OIDC_COOKIE_SECRET` and blank OIDC client credentials rather than copying production session identity. Do not enable the Omnigent profile or attach production native hosts as part of data restore. See [Omnigent operations](omnigent.md) for service-specific upgrade, acceptance and rollback steps.

### Optional GitHub App credential broker recovery (`#317`)

When `/etc/rootedops/github-broker/config.json` is present on a host running the GitHub App credential broker (PR `#328`), `backup/backup-stack.sh` captures ONLY non-secret configuration (`app_id`, `installation_id`, `private_key` path string, worker/operator account lists), the exported repository authorization policy, and a sanitized audit watermark into `meta/github-broker-backup.json`, verified by `scripts/recovery_bundle.py validate`. The GitHub App private key (`/etc/rootedops/github-app/private-key.pem`), runtime installation tokens (`/run/rootedops-github-broker/tokens.json`), active `assignments`, personal `~/.config/gh/hosts.yml` OAuth credentials, and obsolete SSH deploy keys are strictly excluded and fail backup validation if detected.

On a rebuilt host, reinstall the broker from pinned Git (`scripts/install_omnigent_github_broker.sh`), restore `config.json` (root:root `0600`) and the private key from your protected operator secret store (root:root `0600`, root-owned parents), validate post-restore hygiene with `sudo python3 scripts/github_broker_recovery.py verify --after-restore --check-live-health`, and re-import the non-secret repository policy (`rootedops-github import-policy`, which re-verifies every repository's GitHub ID). Never restore stale assignments or expired tokens; recover interrupted worker sessions locally first, then issue fresh operator-authorized assignments. See [Deployment orchestration](../engineering/specifications/deployment-orchestration.md#github-app-credential-broker-317-and-issue-lifecycle-318-recovery-contract).

## Shipping and postage recovery

`backup/backup-stack.sh` already dumps the complete MP bridge database; the new
shipping tables and bytea PDF artifacts require no separate external storage
service. Existing ERP backups include Journal Entries and Commerce External
Receipts. Protect the dump and private site configs as sensitive data. On a fresh
isolated restore, compare box/unit/audit/cost/print-job counts and saved label
SHA-256 values; preserve purchase UUIDs, ERP external receipt keys and print tokens.
Keep USPS, n8n shipping print, all physical printers and dispatch/accounting workers
disabled during restore. Reconcile purchasing/uncertain/Printing/refund_pending
states before enabling anything. A restored database must never replay purchases
or automatically print queued labels. Restored installations require a fresh
carrier authorization before enabling any worker timer; an ordinary reboot of an
[enrolled host](commerce.md#reboots-pauses-and-restores) does not.

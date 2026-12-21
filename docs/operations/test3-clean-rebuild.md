# Test3 clean bare-metal reinstallation

Use this runbook to reconstruct an isolated, credential-free RootedOps development and testing environment on the Test3 Linode (`appsmith-test3.dankmushrooms.net`) from Git-managed source, generated local secrets, application schemas, and published application artifacts.

**Restoring production data instead?** Follow [Backup and recovery](backup-and-recovery.md) and do not run `host_recovery.py start` on a restored target.

## Scope and baseline components

| Layer | Components | Fresh-install status |
| --- | --- | --- |
| Required baseline infrastructure | Ubuntu 24.04 LTS, Docker Engine & Compose v2, Nginx, UFW, fail2ban, Appsmith, PostgreSQL, NocoDB, n8n, ERPNext/HRMS/ESS + `rootedops_payroll` + `rootedops_commerce`, Documenso, Listmonk, Tymeslot, Rallly, local Mailpit SMTP sink | Installed and validated via `linode_bootstrap.sh` and `scripts/host_recovery.py` |
| Required application schemas & artifacts | MushroomProcess PostgreSQL schema (`scripts/migration_manifest.py`) & Appsmith export; SignatureGate PostgreSQL schema (`db/schema.sql`), seeds & packaged Appsmith export; Dank Mushrooms & Rooted Psyche WordPress stacks; inactive-by-default Git-managed n8n workflows | Installed from owning repositories after baseline services are healthy |
| Optional infrastructure profiles | Authentik (`identity`), MailFlow (`mail`), LibreChat / LibreChat Kids (core images, external AI keys blank), Omnigent (`omnigent`) | Remain disabled by default (`COMPOSE_PROFILES=""`) unless explicitly enabled for a test scope |
| External-credential-dependent features | Google OAuth, Clover/payment gateways, USPS shipping/postage, Google Drive/rclone board mounts, external SMTP, OpenRouter/AI APIs, Dell inference tunnel, remote backups | Absent and disabled by default; board mounts use isolated read-only empty fixtures |
| Separate development initiatives | OrgWorks, unmerged MailFlow custom images, unmerged Omnigent rollout/GitHub-access PRs, dynamic catalog PRs | Not required for baseline; evaluate separately on topic branches |

## Resource requirements and expected duration

- **Target host**: Fresh Ubuntu 24.04 LTS Linode, 6 vCPU / 16 GiB RAM (15 GiB usable) / 315 GiB disk recommended (at least 60 GiB free for Docker images, ERPNext build, and synthetic data).
- **Expected duration**: 35–60 minutes end-to-end (5 min host bootstrap & packages, 15–25 min image pulls + ERPNext custom image build, 5–10 min ERPNext site creation & migrations, 10–20 min application schemas, Appsmith/n8n imports, and verification).
- **Operator intervention points**: Maintenance announcement and pre-rebuild audit (Steps 1–3), Linode rebuild & SSH key confirmation (Steps 5–6), first-run admin account claims over SSH tunnels (Step 10), optional Nginx/DNS verification (Step 11), and return to worker pool (Step 15).

## 1. Announce the maintenance window

Notify operators and active development workers before quiescing Test3. Confirm no in-progress acceptance run requires the existing Test3 filesystem or containers.

## 2. Identify and quiesce active Test3 development

On the existing Test3 host (read-only audit first, then stop approved test workloads):

```bash
who
sudo docker compose ls -a
sudo docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Label \"com.docker.compose.project\"}}"
systemctl list-units --type=service,timer --state=active --no-pager | grep -E "rootedops|dank|omnigent" || true
ls -la "$HOME"/*IN-USE* 2>/dev/null || true
```

Confirm any active acceptance holds (for example `C5-CATALOG-ACCEPTANCE-IN-USE.txt` or `omnigent-test3`) have been reviewed and signed off before stopping services.

## 3. Preserve unpublished work and required evidence

Audit every Git checkout on Test3 for uncommitted changes or unpushed commits, and collect compact acceptance receipts off-host before reimaging:

```bash
for d in $(sudo find /home -maxdepth 3 -name .git -type d 2>/dev/null | sort); do
  repo=$(dirname "$d")
  dirty=$(sudo git -C "$repo" status --porcelain 2>/dev/null | wc -l)
  branch=$(sudo git -C "$repo" rev-parse --abbrev-ref HEAD 2>/dev/null || echo detached)
  sha=$(sudo git -C "$repo" rev-parse --short HEAD 2>/dev/null || echo unknown)
  printf '%s | %s | %s | dirty=%s\n' "$repo" "$branch" "$sha" "$dirty"
done
```

Also run a read-only recovery artifact inventory to verify no required evidence or rollback bundle remains unarchived:

```bash
sudo python3 "$HOME/RootedOps/scripts/recovery_artifact_cleanup.py" inventory --scan-root /home/rootedops
```

Push any needed branches or copy verified Git bundles and compact JSON evidence off Test3. Never copy production credentials or customer data off Test3 for reuse in the clean install.

## 4. Confirm approved repository revisions

Record the reviewed commit SHA for each repository before cloning onto the rebuilt host:

- `RayzorDuff/RootedOps` — approved `main` commit (or reviewed release tag)
- `RayzorDuff/MushroomProcess` — approved `main` commit
- `RayzorDuff/SignatureGate` — approved `main` commit
- `RayzorDuff/SignatureGate-Appsmith` — approved `master` commit (for Appsmith provenance verification)

## 5. Establish a clean Ubuntu 24.04 environment

Reimage the Test3 Linode to a fresh **Ubuntu 24.04 LTS** image using the Linode console/API with only the operator's initial SSH public key. Create the sudo-enabled `rootedops` operator account (or another approved non-root operator account) and verify OS identity:

```bash
source /etc/os-release
printf '%s %s\n' "$ID" "$VERSION_ID"
```

## 6. Restore approved SSH public-key access

Provision only explicitly approved public keys in `/home/rootedops/.ssh/authorized_keys` (mode `0700` on `.ssh`, `0600` on `authorized_keys`). Never copy private SSH keys onto Test3 and never disable SSH host-key checking.

Approved key categories for Test3:

- Operator administration key (`ray@edanks.com`)
- Approved native AI worker public keys (`omnigent-ai-dank-*`, `omnigent-ai-edanks-*`, `omnigent-ai-rooted-*`)
- Remove obsolete one-off keys (such as expired recovery keys) unless explicitly re-approved

After rebuild, record the new Test3 SSH host key fingerprints from the Linode console (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`), update each workstation and worker `known_hosts` with `ssh-keygen -R appsmith-test3.dankmushrooms.net`, and verify the fingerprint interactively on first connection. Coordinate repository-specific worker GitHub access separately through the approved Omnigent worker credential procedure.

## 7. Execute host bootstrap and configuration preparation

As the `rootedops` operator account, clone the approved repositories and run the isolated bootstrap with the explicit `-test3` suffix:

```bash
cd "$HOME"
git clone https://github.com/RayzorDuff/RootedOps.git
git -C "$HOME/RootedOps" checkout --detach APPROVED_ROOTEDOPS_SHA
sudo bash "$HOME/RootedOps/linode_bootstrap.sh" "$HOME/RootedOps/.test-deployment" --hostname-suffix=-test3
```

Preparation installs required Ubuntu packages, enables Docker/Nginx/fail2ban/UFW, pins upstream Rallly, generates unique local database passwords and encryption keys, creates isolated read-only Board fixture directories (preventing missing `/mnt/GoogleDrive-*` fallback creation), creates isolated Listmonk upload storage, generates a test-only Documenso signing certificate, blanks all external OAuth/payment/USPS/rclone/AI credentials, and writes a private `receipt.json`.

Validate before starting anything:

```bash
python3 "$HOME/RootedOps/scripts/host_recovery.py" validate "$HOME/RootedOps/.test-deployment"
```

Repeating `prepare` against an existing directory refuses to overwrite generated secrets. If you must change hostnames before any container or volume is created, use `host_recovery.py regenerate "$HOME/RootedOps/.test-deployment" --hostname-suffix=-test3`.

## 8. Build images, initialize ERPNext, and start baseline services

Start the clean isolated installation:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" start "$HOME/RootedOps/.test-deployment"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$HOME/RootedOps/.test-deployment"
```

This runs MU-plugin preflight, builds the persistent `rootedops-erpnext` custom image (verifying `frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, and `rootedops_commerce` zero-volume imports at build time), starts MariaDB/Redis, initializes the shared `erpnext_apps` and `erpnext_assets` volumes, runs `erpnext-configurator` and `erpnext-bootstrap` (`--no-deps`), and starts all five isolated Compose projects.

**Failure handling and safe continuation**: If any step fails, `host_recovery.py start` writes sanitized diagnostics to `.test-deployment/startup-failure.json` (mode `0600`) and stops without deleting volumes. Inspect `startup-failure.json` and the failing service's logs (`sudo docker compose --env-file .test-deployment/.env -f .test-deployment/core.yml logs <service>`). Resolve the root cause rather than blindly wiping state or rerunning `prepare`.

Verify zero-volume ERPNext imports and all six apps on the created site:

```bash
deployment="$HOME/RootedOps/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
"${core[@]}" exec -T erpnext-backend bench --site erp-test3.dankmushrooms.net list-apps
"${core[@]}" exec -T erpnext-backend /home/frappe/frappe-bench/env/bin/python -c \
  'import frappe, erpnext, hrms, employee_self_service, rootedops_payroll, rootedops_commerce; print("ALL_SIX_APPS_OK")'
```

## 9. Initialize application schemas and artifacts

Clone the approved application repositories at their reviewed commits:

```bash
git clone https://github.com/RayzorDuff/MushroomProcess.git "$HOME/MushroomProcess"
git -C "$HOME/MushroomProcess" checkout --detach APPROVED_MP_SHA
git clone https://github.com/RayzorDuff/SignatureGate.git "$HOME/SignatureGate"
git -C "$HOME/SignatureGate" checkout --detach APPROVED_SG_SHA
```

### MushroomProcess schema and restricted roles

Use MushroomProcess's manifest-driven rebuild plan (`scripts/migration_manifest.py`) rather than inferring numeric ordering or renumbering migrations:

```bash
cd "$HOME/MushroomProcess"
python3 scripts/migration_manifest.py check
mapfile -t mp_rebuild_files < <(python3 scripts/migration_manifest.py plan rebuild)
deployment="$HOME/RootedOps/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
order_file=$(mktemp)
printf '%s\n' "${mp_rebuild_files[@]}" > "$order_file"
tar -cf - -C "$HOME/MushroomProcess" "${mp_rebuild_files[@]}" -C "$(dirname "$order_file")" "$(basename "$order_file")" | \
  "${core[@]}" exec -T mushroomprocess-bridge-postgres bash -s -- "$(basename "$order_file")" <<'EOS'
set -euo pipefail
order_name="$1"
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
tar -xf - -C "$dir"
psql_cmd=(psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
existing=$("${psql_cmd[@]}" -Atc "SELECT to_regclass('public.lots') IS NOT NULL")
[[ "$existing" == f ]] || { echo "MushroomProcess already initialized" >&2; exit 1; }
while IFS= read -r rel; do
  [[ -n "$rel" ]] || continue
  "${psql_cmd[@]}" -f "$dir/$rel"
done < "$dir/$order_name"
EOS
rm -f "$order_file"
```

This applies the exact manifest-defined order without inferring ordering from numeric filenames or renumbering existing migrations. Optionally load `schema/pgsql/data/000_example_recipe_seed.sql` for synthetic recipe fixtures; never load `100_load.sql` or historical CSV exports. Provision restricted database roles using MushroomProcess's `schema/pgsql/operations/066_shipping_provision.sql` and `074_catalog_provision.sql` with locally generated passwords, then verify role boundaries with `066_shipping_verify_roles.sql` and `074_catalog_verify_roles.sql`.

### SignatureGate schema, seeds, and initial manager

Apply SignatureGate's authoritative empty bootstrap (`db/schema.sql`) and presentation seeds (`db/seeds/organization_terminology.sql`):

```bash
cd "$HOME/SignatureGate"
deployment="$HOME/RootedOps/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
"${core[@]}" exec -T signaturegate-postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/schema.sql
"${core[@]}" exec -T signaturegate-postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/seeds/organization_terminology.sql
```

Provision the initial synthetic Directory Manager using `db/bootstrap_directory_manager.sql` with private `psql -v admin_email=... -v admin_first_name=... -v admin_last_name=...` variables and least-privilege application database role grants.

### WordPress and WooCommerce initialization

Verify Dank Mushrooms MU plugins and initialize both WordPress sites with synthetic test administrators only:

```bash
deployment="$HOME/RootedOps/.test-deployment"
dank=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/dank.yml")
dank_cid=$("${dank[@]}" ps -q dank-wordpress)
bash "$HOME/RootedOps/scripts/dank-wordpress-mu-preflight.sh" --check "$dank_cid"
```

Use `dank-wordpress-cli` (`--profile tools`) to complete synthetic WordPress/WooCommerce initialization for `https://shop-test3.dankmushrooms.net` using synthetic products and orders only. Keep payment gateways, stock publication, Ecwid imports, and webhooks disabled (`DANK_WP_CUSTOMER_WEBHOOK_ENABLED=0`, `DANK_MP_WOO_ENABLED=0`, `DANK_MP_CASH_ENABLED=0`).

### n8n workflows (inactive by default)

Dry-run and import approved workflow exports into the Test3 n8n container, preserving fixed 16-character IDs and keeping all imported workflows **inactive**:

```bash
deployment="$HOME/RootedOps/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
n8n_cid=$("${core[@]}" ps -q n8n)
sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$n8n_cid" --dry-run
sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$n8n_cid"
```

Review reported missing external credential dependencies; do not activate workflows automatically.

## 10. Claim local administrator accounts and bind Appsmith datasources

Because all generated networks are internal, connect privately through direct-container SSH tunnels (see [Getting started](../../GETTING_STARTED.md#4-open-appsmith-privately)):

1. **Appsmith**: Complete first-run admin setup. Pre-provision target-specific local datasources (pointing to internal container hostnames `mushroomprocess-bridge-postgres:5432`, `signaturegate-postgres:5432`, `n8n:5678`, with local restricted DB roles) before importing MushroomProcess and SignatureGate packaged Appsmith JSON exports. Verify repeated imports preserve datasource IDs without creating duplicates or placeholders.
2. **ERPNext**: Sign in as `Administrator` with the generated `ERPNEXT_ADMIN_PASSWORD` from `.test-deployment/.env` and verify the six installed apps and `Item` form commerce assets.
3. **n8n, NocoDB, Listmonk, Documenso**: Complete local owner/admin setup over SSH tunnels using generated credentials.

## 11. Configure private routes and Test3 hostnames

Keep services on loopback/internal networks for routine SSH-tunnel development. If HTTPS vhosts are explicitly authorized for Test3 browser testing, verify live DNS first and use `host_recovery.py publish` with `--accounts-configured` after all initial accounts are claimed:

```bash
python3 "$HOME/RootedOps/scripts/host_recovery.py" dns --deployment "$HOME/RootedOps/.test-deployment" --expected-ip TEST3_PUBLIC_IPV4 --live
```

## 12. Verify application health and local development functionality

Run container status and representative authenticated checks:

- ERPNext: authenticated login, `list-apps` shows all 6 apps, zero-volume import check passes, container recreate preserves `rootedops_commerce` and `rootedops_payroll` imports without manual repair, frontend/backend share the single `erpnext_assets` volume.
- MushroomProcess & SignatureGate: PostgreSQL schema checks, restricted role positive/negative permission probes, Appsmith authenticated read-only queries against local synthetic data.
- WordPress/WooCommerce: MU-plugin preflight check passes, synthetic storefront loads with `DISABLE_WP_CRON` active.
- n8n: imported workflows exist with expected fixed IDs and `active: false`.
- Reboot readiness: reboot Test3 once after baseline verification and confirm Docker services restart cleanly with preserved local encryption keys and internal network isolation.

## 13. Confirm external integrations remain disabled

Verify against `.test-deployment/.env` and `.test-deployment/receipt.json` (without printing secret values):

- External OAuth (`TYMESLOT_GOOGLE_*`, `MAILFLOW_GOOGLE_*`, `OMNIGENT_OIDC_CLIENT_*`) are blank.
- Payments, USPS, and live commerce sync (`CLOVER_*`, `ECWID_*`, `MP_SYNC_*_ENABLED`, `MP_SHIPPING_USPS_*`, `COMMERCE_POSTAGE_ENABLED`) are blank/`false`.
- Remote backups and Google Drive (`RCLONE_REMOTE`, `REMOTE_BACKUP_ROOT`, `ROOTEDPSYCHE_BOARD_*`) are blank or pointed at isolated read-only fixtures, with zero fallback directories created under `/mnt/`.
- External email routes only to internal `mailpit:1025`.
- Optional `COMPOSE_PROFILES` is empty; Dell inference tunnel and production timers are not installed.

## 14. Record installation and acceptance evidence

Save private receipts (`receipt.json`, `startup-receipt.json`, verified repository commits, and sanitized verification summary) and register the clean deployment in `scripts/recovery_artifact_cleanup.py` so future recovery or test artifacts carry explicit ownership and retention state.

## 15. Return Test3 to the shared development worker pool

Announce completion, publish the new Test3 SSH host key fingerprint for authorized workers, confirm active worker logins succeed with strict host-key checking, and confirm no temporary holds or stray containers remain.

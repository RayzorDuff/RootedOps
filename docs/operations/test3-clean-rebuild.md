# Test3 clean bare-metal reinstallation

Use this operator runbook to reconstruct an isolated, credential-free RootedOps development and testing environment on the Test3 Linode (`appsmith-test3.dankmushrooms.net`) from reviewed Git source, generated local secrets, application schemas, and published application artifacts.

**Restoring production data instead?** Follow [Backup and recovery](backup-and-recovery.md) and do not run `host_recovery.py start` on a restored target.

## Scope, component status, and estimates

| Layer | Components | Status on clean Test3 |
| --- | --- | --- |
| Required baseline infrastructure | Ubuntu 24.04 LTS, Docker Engine & Compose v2, Nginx, UFW, fail2ban, Appsmith (`v2.4.2`), PostgreSQL (`16` / `17-alpine`), NocoDB, n8n, ERPNext/HRMS/ESS + `rootedops_payroll` + `rootedops_commerce` (pinned base digest & app commits, image-baked `sites/assets -> /home/frappe/frappe-bench/assets` symlink with zero anonymous asset volumes), Documenso (`ghcr.io/documenso/documenso:v2.20.0` + test-only P12), Listmonk (isolated uploads dir), Tymeslot (`1.48.1`), Rallly (pinned `26927f47`), internal Mailpit SMTP sink | Locally functional with generated secrets |
| Required application schemas & artifacts | MushroomProcess PostgreSQL schema (`scripts/migration_manifest.py`), restricted roles (`066`/`074`), synthetic recipe fixture & Appsmith export; SignatureGate PostgreSQL schema (`db/schema.sql`), seeds, initial Directory Manager & packaged Appsmith export; Dank Mushrooms & Rooted Psyche WordPress stacks (synthetic data + offline reviewed WooCommerce ZIP); approved Git-managed n8n workflows imported inactive | Locally functional on synthetic fixtures |
| Optional profiles (disabled by default) | Authentik (`identity`), MailFlow (`mail`), LibreChat / LibreChat Kids (external AI keys blank), Omnigent (`omnigent`) | `COMPOSE_PROFILES=""`; enable only when specifically testing that profile |
| Intentionally unavailable external integrations | Google OAuth, Clover/payments, USPS shipping/postage, Google Drive/rclone board mounts (isolated read-only empty fixtures), external SMTP, OpenRouter/AI APIs, Dell inference tunnel, remote rclone backups | Absent and disabled; never copy production credentials |
| Deferred / separate workstreams | OrgWorks, custom MailFlow images, repeatable Omnigent rollout, repository-specific worker GitHub access, dynamic catalog completion | Not required for baseline; evaluate separately |

**Capacity and duration estimates (unmeasured full bare-metal estimates unless labeled measured):**

- **Target Linode**: Ubuntu 24.04 LTS, 6 vCPU / 16 GiB RAM (15 GiB usable) / 315 GiB disk (estimate: at least 60 GiB free for Docker images, ERPNext build, and local test backup validation).
- **Estimated end-to-end operator time**: ~45–90 minutes (unmeasured full bare-metal estimate: ~10 min pre-reimage preservation audit, ~10 min Linode reimage & SSH verification, ~20–40 min packages + image pulls + ERPNext custom build + site bootstrap, ~20–30 min application schemas, Appsmith/WordPress/n8n setup, and verification).

## Pre-reimage checklist

- [ ] Maintenance window announced; no active worker or acceptance run needs the existing Test3 host.
- [ ] All active holds (such as `C5-CATALOG-ACCEPTANCE-IN-USE.txt` and `omnigent-test3`) signed off by the operator.
- [ ] Owner-aware checkout/worktree/bundle audit (`clean_install_apps.py audit-host`) completed with zero unreviewed errors.
- [ ] Every needed dirty checkout, unpushed commit, linked worktree, `.bundle` file, and compact acceptance receipt preserved off-host and verified by SHA-256 and `git bundle verify` / `tar -tzf`.
- [ ] Approved SSH public keys saved off-host (obsolete one-off keys removed).
- [ ] Exact 40-character approved Git commits recorded for all four repositories.

---

## Stage 1 — Pre-reimage preparation and preservation of active development

Record these session values once on the **operator workstation** before starting Stage 1:

```bash
export TEST3_HOST="appsmith-test3.dankmushrooms.net"
export TEST3_USER="rootedops"
export WORKSTATION_ROOTEDOPS="$HOME/RootedOps"
export PRESERVE_DIR="$HOME/test3-pre-reimage-$(date -u +%Y%m%dT%H%M%SZ)"
umask 077
mkdir -p "$PRESERVE_DIR"
```

### 1.1 Inspect active workloads, sessions, and holds

- **Where / As whom**: Operator workstation → SSH to existing Test3 as `rootedops`.
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" '
  who
  sudo docker compose ls -a
  sudo docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Label \"com.docker.compose.project\"}}"
  systemctl list-units --type=service,timer --state=active --no-pager | grep -E "rootedops|dank|omnigent" || true
  ls -la /home/rootedops/*IN-USE* 2>/dev/null || true
'
```

- **Expected result**: Complete list of active SSH sessions, running Compose projects, active timers, and any `*-IN-USE*` marker files.
- **Stop condition**: Any active session or unsigned hold (such as `C5-CATALOG-ACCEPTANCE-IN-USE.txt` or active `omnigent-test3` work) is present.
- **Safe continuation**: Coordinate sign-off with the owning operator before proceeding. Do not kill active worker sessions without approval.

### 1.2 Run owner-aware checkout, linked-worktree, and bundle audit (read-only)

Do not replace Test3's existing checkout to obtain the new audit script. Stream a reviewed read-only copy from your workstation checkout:

- **Where / As whom**: Operator workstation (reviewed RootedOps checkout) → SSH to existing Test3 as `rootedops`.
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" 'sudo python3 - audit-host --home-root /home --bundle-dir /tmp --bundle-dir /home' \
  < "$WORKSTATION_ROOTEDOPS/scripts/clean_install_apps.py" \
  > "$PRESERVE_DIR/test3-host-audit.json"
python3 - "$PRESERVE_DIR/test3-host-audit.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
print(f"ok={data['ok']} errors={data['errors']} checkouts={data['checkout_count']} needs_preservation={data['needs_preservation_count']} bundles={len(data['bundles'])}")
for row in data["checkouts"]:
    if row["needs_preservation"] or row["status"] != "ok":
        print(f"  [{row['status']}] {row['kind']} owner={row['owner']} dirty={row.get('dirty_count')} unpushed_branches={row.get('unpushed_branch_commits')} unpushed_head={row.get('unpushed_head_commits')} :: {row['path']}")
for b in data["bundles"]:
    print(f"  [bundle] {b.get('size_bytes', '?')} B sha256={b.get('sha256', 'ERR')[:16]} :: {b['path']}")
PY
```

- **Expected result**: JSON saved to `$PRESERVE_DIR/test3-host-audit.json` enumerating every `.git` directory and linked worktree (`.git` file) across `/home/*`, plus all `*.bundle` files.
- **Stop condition**: `errors > 0` or any unreviewed item listed under `needs_preservation`.
- **Safe continuation**: Inspect every flagged checkout as its owning user on Test3, push branches to origin or create verified bundles, and re-run until every needed commit/file is accounted for off-host.

### 1.3 Capture read-only recovery artifact disk inventory

- **Where / As whom**: Operator workstation → SSH to existing Test3 as `rootedops`.
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" 'sudo python3 - --registry /tmp/nonexistent-reg.json inventory --scan-root /home/rootedops' \
  < "$WORKSTATION_ROOTEDOPS/scripts/recovery_artifact_cleanup.py" \
  > "$PRESERVE_DIR/test3-artifact-inventory.json"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d["summary_by_disposition"], indent=2))' \
  "$PRESERVE_DIR/test3-artifact-inventory.json"
```

- **Expected result**: Allocated vs apparent byte totals recorded in `$PRESERVE_DIR/test3-artifact-inventory.json` without modifying Test3.
- **Stop condition**: Unexpected active mount listed under `active_mounts` in any directory.
- **Safe continuation**: Inspect and preserve any compact acceptance receipts (for example under `test3-evidence-*` or `test3-orchestration-*-verified`) before reimaging.

### 1.4 Preserve needed bundles/evidence off-host and prove restore readability

- **Where / As whom**: Operator workstation.
- **Command**:

```bash
scp "${TEST3_USER}@${TEST3_HOST}:/tmp/*.bundle" "$PRESERVE_DIR/" 2>/dev/null || true
(
  cd "$PRESERVE_DIR"
  for bundle in *.bundle; do
    [[ -f "$bundle" ]] || continue
    git bundle verify "$bundle"
  done
  sha256sum *.json *.bundle 2>/dev/null > SHA256SUMS
  sha256sum --check SHA256SUMS
)
```

- **Expected result**: Every copied `.bundle` passes `git bundle verify` and `SHA256SUMS` verifies cleanly. Never copy `.env`, production backup archives, or customer data for reuse in the clean install.
- **Stop condition**: Any `git bundle verify` or checksum failure.
- **Safe continuation**: Re-transfer the failed file from Test3 and re-verify before reimaging.

### 1.5 Collect approved SSH public keys off-host

- **Where / As whom**: Operator workstation → SSH to existing Test3 as `rootedops`.
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" 'cat /home/rootedops/.ssh/authorized_keys' > "$PRESERVE_DIR/existing-authorized-keys.pub"
# Exclude obsolete one-off recovery keys unless explicitly re-approved.
grep -Ev 'codex-test3-recovery-2026-12-01' "$PRESERVE_DIR/existing-authorized-keys.pub" > "$PRESERVE_DIR/approved-authorized-keys.pub"
awk '{print $1, substr($2,1,16)"...", $3}' "$PRESERVE_DIR/approved-authorized-keys.pub"
```

- **Expected result**: Only explicitly approved public keys appear (operator key `ray@edanks.com` and approved native worker keys `omnigent-ai-dank-*`, `omnigent-ai-edanks-*`, `omnigent-ai-rooted-*`).
- **Stop condition**: Unknown key present, or your own operator key is missing.
- **Safe continuation**: Edit `$PRESERVE_DIR/approved-authorized-keys.pub` on the workstation until every line is explicitly approved.

---

## Stage 2 — Clean Ubuntu 24.04 installation and SSH access

Record the exact reviewed 40-character commits for this rebuild:

- `RayzorDuff/RootedOps`: reviewed `main` commit after operator merge of the clean-install changes (record exact 40-char `APPROVED_ROOTEDOPS_SHA`)
- `RayzorDuff/MushroomProcess`: `dee35e5d916b285de96ffb22459277602a18bd53` (or newer reviewed `main` SHA)
- `RayzorDuff/SignatureGate`: `794ce97f976add7297fdc32addabafe9670c751a` (or newer reviewed `main` SHA)
- `RayzorDuff/SignatureGate-Appsmith`: `32053d4fbe4f96bbe80383fec35b76c78e97af57` (for Appsmith provenance verification)

### 2.1 Reimage Test3 to fresh Ubuntu 24.04 LTS and verify via Linode LISH console

- **Where / As whom**: Linode Cloud Manager + Linode LISH console as `root`.
- **Procedure**:
  1. Rebuild Test3 with a clean **Ubuntu 24.04 LTS** image and your operator SSH public key only. Keep the Linode LISH console open throughout Stage 2 and Stage 3.1 as an independent recovery channel while UFW activates.
  2. In the **Linode LISH console as `root`**, verify the OS and record the new SSH host key fingerprint:

```bash
source /etc/os-release
printf 'OS=%s %s\n' "$ID" "$VERSION_ID"
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

- **Expected result**: `OS=ubuntu 24.04` and a single `SHA256:...` ed25519 host key fingerprint. Record that exact fingerprint on the workstation.
- **Stop condition**: OS is not `ubuntu 24.04`.
- **Safe continuation**: Re-select Ubuntu 24.04 LTS in Linode rebuild before continuing.

### 2.2 Create the `rootedops` operator account and install approved SSH public keys

- **Where / As whom**: Linode LISH console as `root`, then operator workstation.
- **Commands in LISH console as `root`**:

```bash
adduser --disabled-password --gecos "RootedOps Operator" rootedops
usermod -aG sudo rootedops
install -d -m 700 -o rootedops -g rootedops /home/rootedops/.ssh
install -m 600 -o rootedops -g rootedops /dev/null /home/rootedops/.ssh/authorized_keys
# Set a strong local sudo password for interactive sudo prompts:
passwd rootedops
```

- **Commands on operator workstation** (install approved public keys without copying any private keys, and verify the exact new host key fingerprint recorded in Step 2.1):

```bash
ssh-keygen -R "$TEST3_HOST"
# On first connection, verify the displayed SHA256 fingerprint matches Step 2.1 verbatim before typing "yes".
scp "$PRESERVE_DIR/approved-authorized-keys.pub" "root@${TEST3_HOST}:/tmp/approved-authorized-keys.pub"
ssh "root@${TEST3_HOST}" '
  install -m 600 -o rootedops -g rootedops /tmp/approved-authorized-keys.pub /home/rootedops/.ssh/authorized_keys
  rm -f /tmp/approved-authorized-keys.pub
'
ssh "${TEST3_USER}@${TEST3_HOST}" 'id && sudo -v && echo "ROOTEDOPS_SSH_AND_SUDO_OK"'
```

- **Expected result**: `ROOTEDOPS_SSH_AND_SUDO_OK` prints using strict host-key checking (`StrictHostKeyChecking` remains enabled; never copy private SSH keys onto Test3).
- **Stop condition**: Fingerprint mismatch or `rootedops` login/sudo fails.
- **Safe continuation**: Keep LISH console open, inspect `/home/rootedops/.ssh/authorized_keys` permissions (`0600`) and ownership (`rootedops:rootedops`), and re-test before closing `root` SSH.

---

## Stage 3 — RootedOps infrastructure and application installation

Set these session variables once on the **new Test3 host as `rootedops`**:

```bash
export APPROVED_ROOTEDOPS_SHA="REPLACE_WITH_REVIEWED_40_CHAR_ROOTEDOPS_SHA"
export APPROVED_MP_SHA="dee35e5d916b285de96ffb22459277602a18bd53"
export APPROVED_SG_SHA="794ce97f976add7297fdc32addabafe9670c751a"
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
```

### 3.1 Clone reviewed RootedOps and run fresh-host bootstrap

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
cd "$HOME"
git clone https://github.com/RayzorDuff/RootedOps.git "$HOME/RootedOps"
git -C "$HOME/RootedOps" checkout --detach "$APPROVED_ROOTEDOPS_SHA"
sudo bash "$HOME/RootedOps/linode_bootstrap.sh" "$DEPLOY_DIR" --hostname-suffix=-test3
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" validate "$DEPLOY_DIR"
```

- **Expected result**:
  - Packages, Docker Engine, Compose v2, Nginx, fail2ban, and UFW installed/enabled.
  - `$DEPLOY_DIR` created (`0700`) with generated unique local secrets, internal Docker networks, isolated read-only Board fixtures under `$DEPLOY_DIR/board-fixtures/`, isolated `$DEPLOY_DIR/listmonk-uploads`, test-only Documenso P12, pinned ERPNext base digest and HRMS/ESS commits, and `receipt.json`.
  - `validate` prints `Compose interpolation, isolation, unique/available ports and bind sources validated.`
- **Stop condition**: `validate` fails, or `prepare` reports an existing `$DEPLOY_DIR` or `.env`.
- **Safe continuation**: Do not delete credentials blindly. If you need to regenerate configuration before any container/volume exists, run `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" regenerate "$DEPLOY_DIR" --hostname-suffix=-test3`.

### 3.2 Build images, bootstrap ERPNext, and start baseline services

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" start "$DEPLOY_DIR"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"
```

- **Expected result**:
  - MU-plugin preflight succeeds, pinned `rootedops-erpnext:version-16` builds with all 6 apps verified at build time, MariaDB/Redis become healthy, `erpnext-apps-init`, `erpnext-configurator`, and `erpnext-bootstrap` (`--no-deps`) finish cleanly, all 5 Compose projects start, and `$DEPLOY_DIR/startup-receipt.json` is written.
- **Stop condition**: Any step fails and writes `$DEPLOY_DIR/startup-failure.json`.
- **Safe continuation after partial failure**:
  1. Inspect the recorded failed step and logs without deleting volumes:

```bash
sudo cat "$DEPLOY_DIR/startup-failure.json"
sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps --all
```

  2. Fix the root cause (for example transient registry pull error or resource exhaustion).
  3. Resume safely using `--resume` (validates occupied ports belong strictly to this deployment's own running containers, skips recreating an existing ERPNext site, and archives the resolved failure receipt):

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" start "$DEPLOY_DIR" --resume
```

### 3.3 Verify ERPNext six-app installation, browser assets, and container recreation

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
"${core[@]}" exec -T erpnext-backend bench --site erp-test3.dankmushrooms.net list-apps
"${core[@]}" exec -T erpnext-backend /home/frappe/frappe-bench/env/bin/python -c \
  'import frappe, erpnext, hrms, employee_self_service, rootedops_payroll, rootedops_commerce; print("ALL_SIX_APPS_OK")'
"${core[@]}" exec -T erpnext-frontend curl -fsSI -H "Host: erp-test3.dankmushrooms.net" \
  http://127.0.0.1:8080/assets/rootedops_commerce/js/item_commerce.js | head -n 5
# Prove container recreation works without manual runtime repair:
"${core[@]}" up -d --force-recreate --no-deps erpnext-backend erpnext-websocket erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-frontend
"${core[@]}" exec -T erpnext-backend /home/frappe/frappe-bench/env/bin/python -c \
  'import rootedops_commerce.live_order, rootedops_payroll.hooks; print("POST_RECREATE_IMPORTS_OK")'
```

- **Expected result**: All 6 apps listed (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), `ALL_SIX_APPS_OK`, HTTP `200 OK` on `item_commerce.js`, and `POST_RECREATE_IMPORTS_OK` after container recreation.
- **Stop condition**: Any app missing, HTTP 404 on assets, or import error after recreation.
- **Safe continuation**: Inspect `erpnext-configurator`, `erpnext-bootstrap`, and `erpnext-frontend` logs and verify `/home/frappe/frappe-bench/sites/assets` symlinks to `/home/frappe/frappe-bench/assets` (with zero anonymous `sites/assets` volumes).

### 3.4 Clone application repositories and initialize MushroomProcess schema, roles, and fixtures

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
git clone https://github.com/RayzorDuff/MushroomProcess.git "$HOME/MushroomProcess"
git -C "$HOME/MushroomProcess" checkout --detach "$APPROVED_MP_SHA"
git clone https://github.com/RayzorDuff/SignatureGate.git "$HOME/SignatureGate"
git -C "$HOME/SignatureGate" checkout --detach "$APPROVED_SG_SHA"

python3 "$HOME/RootedOps/scripts/clean_install_apps.py" mp-init \
  --deployment "$DEPLOY_DIR" \
  --mp-repo "$HOME/MushroomProcess" \
  --provision-roles \
  --load-example-recipe \
  --docker-cmd "sudo docker"
```

- **Expected result**: JSON output showing `"status": "initialized"`, `"roles_provisioned": true`, `"example_recipe_loaded": true`, and `"output": "MP_INIT_OK tables=150"` (exact table count for `dee35e5d91`). The helper validates `scripts/migration_manifest.py check`, runs `plan rebuild` in manifest order (preserving relative `\ir` includes), applies `066_shipping_provision.sql` and `074_catalog_provision.sql`, configures generated local passwords from `$DEPLOY_DIR/.env` for `mp_shipping_operator`, `mp_shipping_print`, `mp_catalog_operator`, and `mp_catalog_worker` (leaving `mp_shipping_worker` `NOLOGIN`), and verifies role boundaries with `066_shipping_verify_roles.sql` and `074_catalog_verify_roles.sql`.
- **Stop condition**: Non-zero exit or `MushroomProcess schema already initialized`.
- **Safe continuation**: Inspect the SQL error before retrying; never renumber migrations or load `100_load.sql` / historical CSV exports. Follow `MushroomProcess/INSTALL.md` to insert any additional synthetic Items/Locations needed for local cultivation testing.

### 3.5 Initialize SignatureGate schema, seeds, and initial Directory Manager

Choose a synthetic test administrator email that will match the exact Appsmith sign-in email you create in Step 3.8:

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
export SG_TEST_ADMIN_EMAIL="test3-admin@example.invalid"
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" sg-init \
  --deployment "$DEPLOY_DIR" \
  --sg-repo "$HOME/SignatureGate" \
  --admin-email "$SG_TEST_ADMIN_EMAIL" \
  --admin-first-name "Test3" \
  --admin-last-name "Admin" \
  --docker-cmd "sudo docker"
```

- **Expected result**: JSON output showing `"status": "initialized"`, `"directory_manager_bootstrapped": true`, and `"output": "SG_INIT_OK tables=40"` (for `794ce97f97`).
- **Stop condition**: Non-zero exit or `SignatureGate schema already initialized`.
- **Safe continuation**: Inspect the error; never run `db/schema.sql` over an existing database. Refer to `SignatureGate/INSTALL.md` for least-privilege application role grants before creating non-admin test accounts.

### 3.6 Initialize both WordPress sites and offline reviewed WooCommerce

Because `dank-store-test` and `rootedpsyche-test` run on internal Docker networks without outbound Internet access, download and verify the reviewed WooCommerce plugin ZIP on the host first, then install it offline inside the container.

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
dank=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/dank.yml")
rp=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/rootedpsyche.yml")
dank_cid=$("${dank[@]}" ps -q dank-wordpress)
bash "$HOME/RootedOps/scripts/dank-wordpress-mu-preflight.sh" --check "$dank_cid"

# Generate private local WordPress admin passwords (saved to private mode-0600 file):
umask 077
DANK_WP_ADMIN_PW=$(openssl rand -hex 20)
RP_WP_ADMIN_PW=$(openssl rand -hex 20)
printf 'DANK_WP_ADMIN_PW=%s\nRP_WP_ADMIN_PW=%s\n' "$DANK_WP_ADMIN_PW" "$RP_WP_ADMIN_PW" > "$DEPLOY_DIR/wp-test-admins.env"
chmod 600 "$DEPLOY_DIR/wp-test-admins.env"

# Initialize Dank Mushrooms WordPress core:
"${dank[@]}" --profile tools run --rm dank-wordpress-cli core install \
  --url="https://shop-test3.dankmushrooms.net" \
  --title="Dank Mushrooms Test3" \
  --admin_user="test3admin" \
  --admin_password="$DANK_WP_ADMIN_PW" \
  --admin_email="test3-wp@example.invalid" \
  --skip-email

# Download a reviewed WooCommerce release ZIP on the host, record its SHA-256, and install offline:
WOO_VERSION="9.8.5"
curl -fsSL -o "/tmp/woocommerce.${WOO_VERSION}.zip" "https://downloads.wordpress.org/plugin/woocommerce.${WOO_VERSION}.zip"
sha256sum "/tmp/woocommerce.${WOO_VERSION}.zip" | tee "$DEPLOY_DIR/woocommerce-zip.sha256"
sudo docker cp "/tmp/woocommerce.${WOO_VERSION}.zip" "${dank_cid}:/tmp/woocommerce.zip"
"${dank[@]}" --profile tools run --rm dank-wordpress-cli plugin install /tmp/woocommerce.zip --activate
sudo docker exec "$dank_cid" rm -f /tmp/woocommerce.zip
rm -f "/tmp/woocommerce.${WOO_VERSION}.zip"

# Verify commerce flags stay disabled and MU plugins are active:
"${dank[@]}" --profile tools run --rm dank-wordpress-cli plugin list --status=must-use,active

# Initialize Rooted Psyche WordPress core (using wp-cli container against rootedpsyche_wordpress_html):
rp_net=$(sudo docker inspect "$("${rp[@]}" ps -q rootedpsyche-wordpress)" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}')
rp_vol=$(sudo docker inspect "$("${rp[@]}" ps -q rootedpsyche-wordpress)" --format '{{range .Mounts}}{{if eq .Destination "/var/www/html"}}{{.Name}}{{end}}{{end}}')
rp_db_pw=$(awk -F= '/^ROOTEDPSYCHE_WP_DB_PASSWORD=/{print $2}' "$DEPLOY_DIR/.env")
sudo docker run --rm --network "$rp_net" --user 33:33 \
  -e WORDPRESS_DB_HOST=rootedpsyche-wordpress-db:3306 -e WORDPRESS_DB_NAME=wordpress \
  -e WORDPRESS_DB_USER=wordpress -e WORDPRESS_DB_PASSWORD="$rp_db_pw" \
  -v "${rp_vol}:/var/www/html" wordpress:cli-php8.3 wp core install \
  --url="https://www-test3.rootedpsyche.org" \
  --title="Rooted Psyche Test3" \
  --admin_user="test3admin" \
  --admin_password="$RP_WP_ADMIN_PW" \
  --admin_email="test3-rp@example.invalid" \
  --skip-email
```

- **Expected result**: All 5 tracked Dank MU plugins pass `--check`, WooCommerce activates offline with recorded ZIP SHA-256, both WordPress sites initialize with `DISABLE_WP_CRON`, and payment gateways/Ecwid/stock publication remain off (`DANK_WP_CUSTOMER_WEBHOOK_ENABLED=0`, `DANK_MP_WOO_ENABLED=0`, `DANK_MP_CASH_ENABLED=0`). Create only synthetic test products/orders when testing WooCommerce.
- **Stop condition**: Any MU-plugin hash mismatch, WooCommerce download failure, or unintended payment/webhook activation.
- **Safe continuation**: Re-run `dank-wordpress-mu-preflight.sh --prepare` if plugin permissions failed; pin a different reviewed WooCommerce version if upstream changed.

### 3.7 Inventory and import Git-managed n8n workflows (inactive by default)

`scripts/install_n8n_workflows.py` imports **only** the three RootedOps catalog workflows by default (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) because its validator enforces catalog-only rules (no embedded credentials, `active: false`). Other workflows across repositories have distinct credential requirements:

| Repository | Workflow export | Fixed ID | Source `active` | Credential dependencies | Clean Test3 disposition |
| --- | --- | --- | --- | --- | --- |
| RootedOps | `n8n/RootedOps - Catalog Run Outcomes.json` | `RoCatOutcomes001` | `false` | None (env-driven) | Import inactive via `install_n8n_workflows.py` (default) |
| RootedOps | `n8n/RootedOps - Catalog Requests.json` | `RoCatRequests001` | `false` | None (env-driven) | Import inactive via `install_n8n_workflows.py` (default) |
| RootedOps | `n8n/RootedOps - Catalog Item Groups.json` | `RoCatMetadata001` | `false` | None (env-driven) | Import inactive via `install_n8n_workflows.py` (default) |
| RootedOps | `n8n/Bank CSV Upload to ERPNext API (Webhook).json` | `BczEfbmzoNNfek8k` | `false` | None (env-driven) | Optional inactive import via `--workflow` |
| RootedOps | `n8n/SignatureGate - Cash Deposit to ERPNext.json`, `SignatureGate - ERP Bank Accounts.json` | `0ZuleFnfUSSklwkp`, `RmQPZZokNYbzsyUb` | `true` | Local `postgres` + `httpHeaderAuth` (ERP API key) | Import only after local ERP API key + PG credential created; force `active: false` |
| MushroomProcess | `n8n/workflows/* - PGSQL.json` (Fulfillment API `vZc252KhBVBv8mY9`, QR Resolver `XiWtTQtQJ9DWNBEH`, Shipping Print `BOYLvXoqCpqse7la`, Woo Pack and Dispatch `jWEBkgUXZbvp5GGf`, Cash Receipts, Commercial Inventory Sync) | Listed per file (some legacy exports have `id: null`) | Mixed | Local `postgres` + `httpHeaderAuth` / `httpBasicAuth` | Stage/import selectively as needed for local dev with local credentials mapped; keep `active: false` until tested; skip Airtable/Ecwid/Clover/SMTP exports |
| SignatureGate | `n8n/workflows/SignatureGate - PGSQL - *.json` (`0mAHXDGhAjdlllrO`, `s5EiVIoUS5FcdY7w`, `hCgzhnL3CkcmyR44`), Documenso (`GvBLqe22I6SLQW8Y`, `uC1Xix6PE2cGXqc1`, `1xFmF6pEa5y9IJql`, `jA0LU4YYRqWJACRl`), Listmonk (`ZmP43z5LP2bevTbU`, `0Dwi6BRPXxTyTbcI`), NocoDB Upload (`8Z6Ll2LSVBIfLPtk`) | Listed per file | Mostly `true` | Local `postgres` + `httpHeaderAuth` (local Documenso/Listmonk/NocoDB tokens) | Import selectively after local service tokens exist; force `active: false`; skip Airtable, Givebutter (`cX9wkV5IDsNebpTs`), and Google Drive Paper Upload (`w5HM9OQfX69RmM1l`) when external credentials are absent |

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command** (import the three RootedOps catalog workflows + optional Bank CSV workflow inactive and verify state):

```bash
core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
n8n_cid=$("${core[@]}" ps -q n8n)
sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$n8n_cid" --dry-run
sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$n8n_cid"
# Readback check: confirm all imported workflows remain inactive (active=false):
for wid in RoCatOutcomes001 RoCatRequests001 RoCatMetadata001; do
  sudo docker exec "$n8n_cid" n8n export:workflow --id="$wid" | python3 -c '
import json, sys
text = sys.stdin.read()
rows = json.loads(text[text.find("["):])
assert len(rows) == 1 and rows[0]["active"] is False, rows
print("VERIFIED_INACTIVE:", rows[0]["id"], rows[0]["name"])
'
done
```

- **Expected result**: Dry-run and import return `"ok": true`, and all three IDs read back with `active: false`. Never activate imported workflows automatically.

### 3.8 Claim local accounts, pre-provision Appsmith datasources, and import applications

- **Where / As whom**: Operator workstation (SSH tunnel) + browser.
- **Open private SSH tunnels** (on new Test3 host, look up internal container IPs or use `scripts/private_upstream.py`, then forward from workstation):

```bash
# On new Test3 host as rootedops:
core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
for svc in appsmith n8n nocodb erpnext-frontend listmonk documenso; do
  cid=$("${core[@]}" ps -q "$svc")
  ip=$(sudo docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$cid")
  printf '%-18s %s\n' "$svc" "$ip"
done
```

From the **operator workstation**, open a private tunnel using the printed container IPs (replace `<APPSMITH_IP>`, `<ERPNEXT_IP>`, `<N8N_IP>`):

```bash
ssh -N \
  -L 127.0.0.1:18081:APPSMITH_IP:80 \
  -L 127.0.0.1:18086:ERPNEXT_IP:8080 \
  -L 127.0.0.1:15678:N8N_IP:5678 \
  "${TEST3_USER}@${TEST3_HOST}"
```

1. **Appsmith (`http://127.0.0.1:18081`)**: Complete first-run admin signup using the exact `SG_TEST_ADMIN_EMAIL` configured in Step 3.5.
2. **Pre-provision MushroomProcess workspace datasources** (from `MushroomProcess/appsmith/datasources.json`) **before** importing `MushroomProcess/appsmith/MushroomProcess.json`:
   - Required PostgreSQL datasources (host `mushroomprocess-bridge-postgres`, port `5432`, database `mushroomprocess_test`):
     - `mushroomprocess-postgres` (user `mushroomprocess_test`, password `MP_BRIDGE_DB_PASSWORD` from `$DEPLOY_DIR/.env`)
     - `mushroomprocess-shipping` (user `mp_shipping_operator`, password `MP_SHIPPING_OPERATOR_PASSWORD`)
     - `mushroomprocess-catalog` (user `mp_catalog_operator`, password `MP_CATALOG_OPERATOR_PASSWORD`)
   - Required REST API datasources (local internal endpoints only):
     - `mushroomprocess-commerce-n8n` (`http://n8n:5678/webhook/...`; local test header auth if configured)
     - `mushroomprocess-commerce-admission` (local loopback/internal test endpoint when order operator is tested; otherwise unconfigured)
   - Optional REST API datasources (`mushroomprocess-cash-n8n`, `mushroomprocess-n8n`): leave unconfigured unless testing those legacy flows.
   - Import `MushroomProcess/appsmith/MushroomProcess.json` into the workspace, then import a **second time** into the same application and confirm no duplicate datasource records are created and saved local bindings survive (MushroomProcess `#159`). Run read-only probes `Lots_qLots`, `Fulfillment_qFulfillmentStage`, and `Inventory - Commerce Mapping_qCatalogList`.
3. **Import SignatureGate application**:
   - Pre-provision PostgreSQL datasource `signaturegate-postgres` (host `signaturegate-postgres`, port `5432`, database `signaturegate`, least-privilege or local `SIG_DB_USER`/`SIG_DB_PASSWORD`).
   - Verify `SignatureGate/appsmith/EXPORT_PROVENANCE.json` matches `sha256sum SignatureGate/appsmith/"Rooted Psyche Membership Ops.json"` (`ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370`), then import `SignatureGate/appsmith/Rooted Psyche Membership Ops.json` and rebind/verify datasources per `SignatureGate/INSTALL.md` (and `SignatureGate/scripts/appsmith-rebind-datasource.mjs` where needed).
   - Sign in as `SG_TEST_ADMIN_EMAIL`, cold-load an authorized Directory Manager view, and verify an unauthorized Donations Reviewer view denies access.
4. **ERPNext (`http://127.0.0.1:18086`)**: Sign in as `Administrator` with `ERPNEXT_ADMIN_PASSWORD` from `$DEPLOY_DIR/.env`, complete the setup wizard with synthetic organization details, and open an Item form to confirm `item_commerce.js` loads cleanly.
5. **n8n (`http://127.0.0.1:15678`)**: Complete owner setup; verify the three imported catalog workflows appear inactive.

### 3.9 Private routing and optional selected-service HTTPS publication

- **Default (private-only development, no public exposure)**: Keep using direct SSH tunnels or loopback relays via `python3 "$HOME/RootedOps/scripts/private_upstream.py"`. Do not copy historical manual `/usr/local/lib/rootedops-test3/` scripts.
- **Optional (explicitly authorized HTTPS for active baseline services only)**: Never call `publish` without `--services` when optional profiles (`authentik`, `mailflow`, `omnigent`) are disabled. Pass only the active baseline services:

```bash
export TEST3_PUBLIC_IPV4="REPLACE_WITH_TEST3_IPV4"
export CERTBOT_EMAIL="REPLACE_WITH_OPERATOR_EMAIL"
ACTIVE_SERVICES=(erpnext appsmith n8n nocodb documenso listmonk dank-wordpress rootedpsyche-wordpress tymeslot rallly)
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" dns \
  --deployment "$DEPLOY_DIR" --expected-ip "$TEST3_PUBLIC_IPV4" --live \
  --services "${ACTIVE_SERVICES[@]}"
# Only after ALL initial accounts in Step 3.8 are claimed and DNS matches:
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" publish \
  "$DEPLOY_DIR" --expected-ip "$TEST3_PUBLIC_IPV4" --email "$CERTBOT_EMAIL" \
  --accounts-configured --services "${ACTIVE_SERVICES[@]}"
```

- **Expected result**: Selected active services resolve to `TEST3_PUBLIC_IPV4`, pass HTTP preflight, install vhosts, and pass `certbot renew --dry-run`.

---

## Stage 4 — Operational acceptance and return to the worker pool

### 4.1 Verify external credential isolation

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" audit-credentials --deployment "$DEPLOY_DIR"
ls -la /mnt/GoogleDrive-* 2>/dev/null || echo "NO_FALLBACK_MNT_DIRS_OK"
```

- **Expected result**: `"ok": true`, `"problems": []`, zero secrets printed, and `NO_FALLBACK_MNT_DIRS_OK`.
- **Stop condition**: Any non-empty external key, enabled external sync flag, or `/mnt/GoogleDrive-*` fallback directory.

### 4.2 Run local-only synthetic backup validation (zero production backup access)

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
mkdir -p "$HOME/test3-backups"
chmod 700 "$HOME/test3-backups"
sudo env \
  BACKUP_TEST_DEPLOYMENT="$DEPLOY_DIR" \
  BACKUP_REMOTE_ROOT_OVERRIDE=":local:$HOME/test3-backups" \
  BACKUP_PREFIX_OVERRIDE="test3-grouped" \
  SKIP_BACKUP_PRUNE="true" \
  BACKUP_QUIESCE_MODE="grouped" \
  bash "$HOME/RootedOps/backup/backup-stack.sh"

LATEST_SNAP=$(readlink -f "$HOME/test3-backups/test3-grouped/latest")
(cd "$LATEST_SNAP" && sudo sha256sum --check --quiet SHA256SUMS)
sudo python3 "$HOME/RootedOps/scripts/recovery_bundle.py" validate "$LATEST_SNAP"
```

- **Expected result**: `Backup complete: :local:.../test3-backups/test3-grouped/<TIMESTAMP>`, `sha256sum --check` exits 0, and `recovery_bundle.py validate` passes with zero errors and zero remote Google Drive traffic.

### 4.3 Reboot acceptance and evidence registration

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
sudo reboot
```

After Test3 comes back online (reconnect as `rootedops`):

```bash
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" audit-credentials --deployment "$DEPLOY_DIR"
# Register the local synthetic backup root in the recovery artifact registry:
python3 "$HOME/RootedOps/scripts/recovery_artifact_cleanup.py" add-root "$HOME/test3-backups"
python3 "$HOME/RootedOps/scripts/recovery_artifact_cleanup.py" register \
  --resource-id "test3-clean-backup-validation" \
  --owner-run-id "test3-clean-rebuild" \
  --kind backup_staging \
  --state completed \
  --path "$HOME/test3-backups/test3-grouped" \
  --published --accepted \
  --notes "Initial clean-install local backup validation snapshot"
```

- **Expected result**: All baseline containers return to running/healthy state after reboot, local encryption keys and internal network isolation persist, and recovery artifacts carry explicit ownership.

### 4.4 Return Test3 to the shared development worker pool

- **Where / As whom**: Operator workstation and each authorized native AI worker host (`ai-dank`, `ai-edanks`, `ai-rooted`).
- **Procedure**:
  1. Share the verified Test3 ed25519 host key fingerprint from Step 2.1.
  2. On each authorized worker host, clear the old Test3 entry and verify the new host key interactively:

```bash
ssh-keygen -R appsmith-test3.dankmushrooms.net
ssh rootedops@appsmith-test3.dankmushrooms.net 'hostname && whoami'
```

  3. Coordinate repository-specific worker GitHub access separately through the approved Omnigent worker credential procedure.
  4. Announce that Test3 is back in the shared development pool.

---

## Post-installation acceptance checklist

- [ ] Ubuntu 24.04 LTS, UFW active, only approved SSH public keys installed, strict host-key verification confirmed.
- [ ] `host_recovery.py validate` and `status` pass; all generated networks remain `internal: true` and all published ports bind `127.0.0.1` only.
- [ ] ERPNext has all 6 apps installed (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), serves `item_commerce.js` via image-baked `/home/frappe/frappe-bench/assets` (`sites/assets` symlink, zero anonymous asset volumes), and survives container recreation without manual repair.
- [ ] MushroomProcess manifest schema (`clean_install_apps.py mp-init`), restricted roles (`066`/`074`), companion verification scripts, and double-import Appsmith datasource bindings pass.
- [ ] SignatureGate schema (`clean_install_apps.py sg-init`), terminology seeds, Directory Manager bootstrap, and packaged Appsmith export pass authorized/denied checks.
- [ ] Both WordPress sites and offline reviewed WooCommerce initialize with 5 tracked MU plugins verified and commerce webhooks/payments/Ecwid disabled.
- [ ] Approved Git-managed n8n workflows imported with fixed IDs and verified `active: false`.
- [ ] `clean_install_apps.py audit-credentials` passes with zero external credentials and zero `/mnt/GoogleDrive-*` fallback directories.
- [ ] Local-only synthetic `backup-stack.sh` snapshot passes `SHA256SUMS` and `recovery_bundle.py validate`.
- [ ] Post-reboot `status` confirms clean recovery and approved workers connect with verified host keys.

# Test3 clean bare-metal reinstallation

Use this operator runbook to reconstruct an isolated, credential-free RootedOps development environment on the Test3 Linode (`appsmith-test3.dankmushrooms.net`) from pinned Git source, generated local secrets, application schemas, and published application artifacts.

This procedure uses the single maintained RootedOps deployment entrypoint (`scripts/host_recovery.py` delegating to `scripts/deployment_orchestrator.py` and the merged C.6 `scripts/commerce_release.py --component-interface` component): **plan and preflight → single apply or safe resume → independent verify → bounded manual/browser steps → acceptance**. You do not need to run individual component installers during normal execution.

For the v1 component interface contract, datasource/workflow tables, and the separate full-data disaster recovery acceptance plan, see [Deployment orchestration](../engineering/specifications/deployment-orchestration.md). For production data restoration, follow [Backup and recovery](backup-and-recovery.md) instead.

## Lifecycle modes at a glance

| Lifecycle mode | Flag / Entrypoint | External credentials & writers | Primary section |
| --- | --- | --- | --- |
| **Clean installation** (this runbook's main path) | `host_recovery.py deploy-plan --mode fresh-install` → `deploy-apply` → `deploy-verify` | Generated local secrets only; external credentials absent and disabled; zero active stock/catalog writers | [Stages 1–6](#stage-1--pre-reimage-preservation-and-approval) |
| **In-place upgrade** (existing deployment) | `host_recovery.py deploy-plan --mode in-place-upgrade --backup-receipt ...` → `deploy-apply` → `deploy-verify` | Existing `.env` credentials preserved (rotation refused); forward migrations applied via C.6 `commerce-release`; no auto-activation | [In-place upgrade procedure](#in-place-upgrade-procedure) |
| **Full-data disaster recovery** (from backup bundle) | `full_restore.py` + `host_recovery.py deploy-plan --mode full-data-recovery --recovery-bundle ...` → `deploy-apply` → `deploy-verify` | All production writers fenced; activation refused on isolated recovery targets | [Full-data disaster recovery summary](#full-data-disaster-recovery-summary) |
| **Optional explicitly authorized activation** | `host_recovery.py deploy-activate <plan.json> --component commerce-release --policy-sha256 <64-hex> --authorize` | Never run automatically; refused on isolated Test3 without an explicit isolated policy override | [Optional activation and fencing](#optional-explicitly-authorized-activation-and-fencing) |

## Scope, component status, and estimates

| Layer | Components | Clean Test3 status |
| --- | --- | --- |
| Required baseline infrastructure | Ubuntu 24.04 LTS, Docker Engine & Compose v2, Nginx, UFW, fail2ban, `python3-venv`, Appsmith (`v2.4.2`), PostgreSQL, NocoDB, n8n (`3.6.8`), ERPNext/HRMS/ESS + `rootedops_payroll` + `rootedops_commerce` (pinned `frappe/erpnext:version-16` digest, image-baked `/home/frappe/frappe-bench/assets` symlink, `webserver_host`/`webserver_port` configured for v16 Socket.IO), Documenso (`v2.20.0` + test P12), Listmonk, Tymeslot, Rallly (pinned `26927f47`), Mailpit SMTP sink | Locally functional with generated secrets |
| Required application schemas & C.6 commerce artifacts | MushroomProcess schema (`migration_manifest.py`, merged C.6 migrations 103–105, 157 tables), restricted roles (`066`/`074`, `mp_shipping_worker` kept `NOLOGIN`), synthetic recipe fixture & Appsmith export; SignatureGate schema (`db/schema.sql`, 40 tables), seeds, initial Directory Manager & provenance-checked Appsmith export; Dank & Rooted Psyche WordPress + pre-approved SHA-256 offline WooCommerce ZIP; C.6 `commerce-release` (migrations/grants/ERPNext/WordPress MU plugins/Git-managed n8n catalog workflows imported inactive) | Installed and verified by a single `deploy-apply` run |
| Optional profiles (disabled by default) | Authentik (`identity`), MailFlow (`mail`), LibreChat / LibreChat Kids (AI keys blank), Omnigent (`omnigent`) | `COMPOSE_PROFILES=""`; opt-in separately |
| Intentionally unavailable external integrations | Google OAuth, Clover/payments, USPS shipping/postage, Google Drive/rclone board mounts (read-only local fixtures), external SMTP, AI provider keys, Dell inference tunnel, remote backups, production commerce timers | Absent and disabled; never copy production credentials |
| Concurrent / deferred workstreams | OrgWorks, custom MailFlow images, repeatable Omnigent rollout (`#300`/`#309`), worker GitHub access (`#295`) | Separately managed; do not merge unfinished branches |

**Capacity and duration estimates:**

- **Target Linode**: Ubuntu 24.04 LTS, 6 vCPU / 16 GiB RAM / 315 GiB disk (recommended >= 60 GiB free).
- **Measured isolated Test3 component timings**: Pinned ERPNext v16 custom image build `118s` cold / `2s` cached; 6-app `erpnext-bootstrap.sh` `170s`; coordinated MushroomProcess + SignatureGate + C.6 `commerce-release` (`postgres:16` + `n8n:3.6.8`) apply `< 25s`; pre-C.6 (`86a9f8b5`) → C.6 (`7de8ce3a`) upgrade `< 20s`.
- **Unmeasured full bare-metal operator estimate**: ~45–75 minutes end-to-end (Stage 1 preservation ~10–15 min, Stage 2 reimage & SSH ~10 min, Stages 3–4 bootstrap + `deploy-plan` + `deploy-apply` ~15–25 min, Stages 5–6 browser UI + acceptance ~15–25 min). Record every manual intervention during the actual rebuild so repeatable steps are moved into maintained tooling.

## Pre-reimage readiness checklist

- [ ] Production C.5.2 and C.6 acceptance complete and explicit operator authorization recorded for Test3 reimage.
- [ ] Maintenance window announced; no active worker or acceptance session requires current Test3.
- [ ] All active holds (`/home/rootedops/C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*` containers, `omnigent-test3`, `rootedops-full-test`, active systemd timers) signed off.
- [ ] Owner-aware host audit (`clean_install_apps.py audit-host`) completed with every dirty checkout, unpushed commit, linked worktree, and `.bundle` file individually preserved or attested.
- [ ] Off-host preservation verified by `clean_install_apps.py preserve-verify` (exact source SHA-256 match, bare-repo `git bundle verify` + `fetch`, Mac/Linux `SHA256SUMS`, and `preservation-receipt.json` `"ok": true`).
- [ ] Approved SSH public keys saved and verified (zero private keys, zero obsolete recovery keys).
- [ ] Exact 40-character approved Git commits (`RootedOps` PR `#306` merge commit on top of `517ac0b9`, `MushroomProcess` `7de8ce3abf735867084c1a53d1918c8b2a4b7eac`, `SignatureGate` `794ce97f976add7297fdc32addabafe9670c751a`) and pre-approved WooCommerce release ZIP SHA-256 recorded.

---

## Stage 1 — Pre-reimage preservation and approval

All Stage 1 commands are Mac (macOS) and Linux compatible (pure Python 3 stdlib hashing; no GNU `sha256sum` required). Set these variables once on your **operator workstation**:

```bash
export TEST3_HOST="appsmith-test3.dankmushrooms.net"
export TEST3_USER="rootedops"
export WORKSTATION_ROOTEDOPS="$HOME/RootedOps"
export PRESERVE_DIR="$HOME/test3-pre-reimage-$(date -u +%Y%m%dT%H%M%SZ)"
umask 077
mkdir -p "$PRESERVE_DIR"
```

### 1.1 Inspect active workloads, sessions, and holds

- **Where / As whom / Cwd**: Operator workstation (`$HOME`) → SSH to existing Test3 as `rootedops`.
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" '
  who
  sudo docker compose ls -a
  systemctl list-units --type=service,timer --state=active --no-pager | grep -E "rootedops|dank|omnigent" || true
  ls -la /home/rootedops/*IN-USE* 2>/dev/null || true
'
```

- **Expected result**: Complete list of active SSH sessions, Compose projects, active timers, and `*-IN-USE*` markers.
- **Stop condition**: Any active worker session or unsigned hold marker (such as `C5-CATALOG-ACCEPTANCE-IN-USE.txt`) exists.
- **Safe continuation**: Obtain sign-off from the owning operator before continuing; never kill active sessions or delete existing Test3 artifacts.

### 1.2 Run owner-aware host audit and recovery disk inventory (read-only)

- **Where / As whom / Cwd**: Operator workstation (`$HOME`) → SSH to existing Test3 as `rootedops` (streams read-only copies from workstation without modifying Test3).
- **Command**:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" 'sudo python3 - audit-host --home-root /home --bundle-dir /tmp --bundle-dir /home' \
  < "$WORKSTATION_ROOTEDOPS/scripts/clean_install_apps.py" \
  > "$PRESERVE_DIR/test3-host-audit.json"

ssh "${TEST3_USER}@${TEST3_HOST}" 'sudo python3 - --registry /tmp/nonexistent-reg.json inventory --scan-root /home/rootedops' \
  < "$WORKSTATION_ROOTEDOPS/scripts/recovery_artifact_cleanup.py" \
  > "$PRESERVE_DIR/test3-artifact-inventory.json"

python3 - "$PRESERVE_DIR/test3-host-audit.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
print(f"ok={d['ok']} errors={d['errors']} checkouts={d['checkout_count']} needs_preservation={d['needs_preservation_count']} bundles={len(d['bundles'])}")
for b in d["bundles"]:
    print(f"  [bundle] {b.get('size_bytes','?')} B sha256={str(b.get('sha256','ERR'))[:16]} :: {b['path']}")
for c in d["checkouts"]:
    if c["needs_preservation"] or c["status"] != "ok":
        print(f"  [{c['status']}] {c['kind']} owner={c['owner']} dirty={c.get('dirty_count')} unpushed_br={c.get('unpushed_branch_commits')} unpushed_head={c.get('unpushed_head_commits')} :: {c['path']}")
PY
```

- **Expected result**: Complete inventory of every `.git` repo, linked worktree (`.git` file), and `*.bundle` across `/tmp` and `/home`, plus allocated-vs-apparent disk totals.
- **Stop condition**: `errors > 0` or any unreviewed item in `needs_preservation` or `bundles`.
- **Safe continuation**: Reconcile each flagged item individually in Step 1.3 (push branch to origin, copy bundle/archive off-host, or record an explicit operator attestation).

### 1.3 Transfer required artifacts without suppressing errors and verify off-host restorability

- **Where / As whom / Cwd**: Operator workstation (`$PRESERVE_DIR`).
- **Procedure**:
  1. Copy every required bundle (from `/tmp` and `/home` paths listed in `test3-host-audit.json`) and any needed dirty-checkout patch/archive/acceptance receipts into `$PRESERVE_DIR/artifacts/` using `scp` or `ssh ... tar` **without** `2>/dev/null || true`, and record each item in `$PRESERVE_DIR/manifest.json` (`{"items": [{"source_path": "...", "local_relpath": "artifacts/..."}]}`).
  2. For any `needs_preservation` item already pushed to remote or reviewed for discard, record an explicit operator entry in `$PRESERVE_DIR/attestations.json` (`{"attestations": [{"source_path": "...", "disposition": "already_pushed|reviewed_discard|preserved_separately", "reason": "...", "operator": "<name>"}]}`).
  3. Export and filter approved SSH public keys, then run `preserve-verify`:

```bash
ssh "${TEST3_USER}@${TEST3_HOST}" 'cat /home/rootedops/.ssh/authorized_keys' > "$PRESERVE_DIR/existing-authorized-keys.pub"
grep -Ev 'codex-test3-recovery-2026-12-01' "$PRESERVE_DIR/existing-authorized-keys.pub" > "$PRESERVE_DIR/approved-authorized-keys.pub"

python3 "$WORKSTATION_ROOTEDOPS/scripts/clean_install_apps.py" preserve-verify \
  --audit-json "$PRESERVE_DIR/test3-host-audit.json" \
  --preserve-dir "$PRESERVE_DIR" \
  --manifest-json "$PRESERVE_DIR/manifest.json" \
  --attestations-json "$PRESERVE_DIR/attestations.json" \
  --authorized-keys "$PRESERVE_DIR/approved-authorized-keys.pub"
```

- **Expected result**: Exit code `0`, `"ok": true`, `"problems": []`, Mac/Linux-compatible `$PRESERVE_DIR/SHA256SUMS`, and mode-`0600` `$PRESERVE_DIR/preservation-receipt.json`. Never copy production `.env`, production backup archives, or customer data for reuse on clean Test3.
- **Stop condition**: Non-zero exit or any entry in `"problems"`.
- **Safe continuation**: Transfer or attest every listed item and re-run `preserve-verify` until `"ok": true`. Do not reimage until `preservation-receipt.json` passes.

---

## Stage 2 — Fresh Ubuntu 24.04 and SSH provisioning

### 2.1 Reimage Test3 and record the new host key fingerprint

- **Where / As whom**: Linode Cloud Manager + Linode LISH console as `root`.
- **Procedure**: Rebuild Test3 with **Ubuntu 24.04 LTS** and your operator SSH public key only. Keep LISH open until Stage 3 completes. Run in LISH:

```bash
source /etc/os-release && printf 'OS=%s %s\n' "$ID" "$VERSION_ID"
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

- **Expected result**: `OS=ubuntu 24.04` and a single `SHA256:...` ed25519 fingerprint.
- **Stop condition**: Wrong OS version.
- **Safe continuation**: Re-select Ubuntu 24.04 LTS before continuing.

### 2.2 Provision `rootedops` and approved SSH public keys (strict host-key checking)

- **Where / As whom**: LISH console as `root`, then operator workstation.
- **Commands in LISH as `root`**:

```bash
adduser --disabled-password --gecos "RootedOps Operator" rootedops
usermod -aG sudo rootedops
install -d -m 700 -o rootedops -g rootedops /home/rootedops/.ssh
install -m 600 -o rootedops -g rootedops /dev/null /home/rootedops/.ssh/authorized_keys
passwd rootedops
```

- **Commands on operator workstation** (verify the exact SHA-256 fingerprint from Step 2.1 when prompted; never disable `StrictHostKeyChecking` or copy private SSH keys):

```bash
ssh-keygen -R "$TEST3_HOST"
scp "$PRESERVE_DIR/approved-authorized-keys.pub" "root@${TEST3_HOST}:/tmp/approved-authorized-keys.pub"
ssh "root@${TEST3_HOST}" 'install -m 600 -o rootedops -g rootedops /tmp/approved-authorized-keys.pub /home/rootedops/.ssh/authorized_keys && rm -f /tmp/approved-authorized-keys.pub'
ssh "${TEST3_USER}@${TEST3_HOST}" 'id && sudo -v && echo "ROOTEDOPS_SSH_AND_SUDO_OK"'
```

- **Expected result**: `ROOTEDOPS_SSH_AND_SUDO_OK` prints.
- **Stop condition**: Host fingerprint mismatch or `rootedops` sudo failure.
- **Safe continuation**: Keep LISH open, verify `/home/rootedops/.ssh/authorized_keys` (`0600`, `rootedops:rootedops`), and re-test.

---

## Stage 3 — Bootstrap host, commerce venv, and sealed deployment plan

Set these session variables once on the **new Test3 host as `rootedops`** (`cd "$HOME"`). Use the exact approved 40-character commits (merged C.6 baseline plus the approved PR `#306` merge commit) and the pre-approved WooCommerce ZIP SHA-256:

```bash
export APPROVED_ROOTEDOPS_SHA="REPLACE_WITH_APPROVED_40_CHAR_ROOTEDOPS_SHA"
export APPROVED_MP_SHA="7de8ce3abf735867084c1a53d1918c8b2a4b7eac"
export APPROVED_SG_SHA="794ce97f976add7297fdc32addabafe9670c751a"
export APPROVED_SG_APPSMITH_SHA256="ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370"
export WOO_VERSION="9.8.5"
export APPROVED_WOO_ZIP_SHA256="REPLACE_WITH_PREAPPROVED_64_HEX_WOOCOMMERCE_ZIP_SHA256"
export SG_TEST_ADMIN_EMAIL="test3-admin@example.invalid"
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
```

### 3.1 Clone pinned repositories, bootstrap Ubuntu host, prepare `.commerce-venv`, and fetch WooCommerce artifact

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`).
- **Command**:

```bash
git clone https://github.com/RayzorDuff/RootedOps.git "$HOME/RootedOps"
git -C "$HOME/RootedOps" checkout --detach "$APPROVED_ROOTEDOPS_SHA"
git clone https://github.com/RayzorDuff/MushroomProcess.git "$HOME/MushroomProcess"
git -C "$HOME/MushroomProcess" checkout --detach "$APPROVED_MP_SHA"
git clone https://github.com/RayzorDuff/SignatureGate.git "$HOME/SignatureGate"
git -C "$HOME/SignatureGate" checkout --detach "$APPROVED_SG_SHA"

sudo bash "$HOME/RootedOps/linode_bootstrap.sh" "$DEPLOY_DIR" --hostname-suffix=-test3
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" validate "$DEPLOY_DIR"

python3 -m venv "$HOME/RootedOps/.commerce-venv"
"$HOME/RootedOps/.commerce-venv/bin/pip" install --quiet 'psycopg[binary]==3.3.6'

mkdir -p "$HOME/reviewed-artifacts"
chmod 700 "$HOME/reviewed-artifacts"
curl -fsSL -o "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  "https://downloads.wordpress.org/plugin/woocommerce.${WOO_VERSION}.zip"
```

- **Expected result**: Docker, Compose v2, Nginx, UFW, fail2ban, and `python3-venv` installed; `$DEPLOY_DIR` prepared (`0700`) with generated local secrets, internal networks, read-only Board fixtures, test Documenso P12, and pinned ERPNext v16 inputs; `validate` passes; `.commerce-venv` has `psycopg 3.3.6` for C.6 `commerce-release`.
- **Stop condition**: `validate` fails, `$DEPLOY_DIR` already exists, or `pip` cannot install `psycopg[binary]==3.3.6`.
- **Safe continuation**: Before any container or volume exists, run `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" regenerate "$DEPLOY_DIR" --hostname-suffix=-test3`.

### 3.2 Generate and review the sealed deployment plan (read-only preflight)

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`).
- **Command**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-plan \
  --mode fresh-install \
  --deployment "$DEPLOY_DIR" \
  --environment-id test3-clean \
  --hostname-suffix -test3 \
  --repo "RootedOps=$HOME/RootedOps" \
  --repo "MushroomProcess=$HOME/MushroomProcess" \
  --repo "SignatureGate=$HOME/SignatureGate" \
  --sg-appsmith-sha256 "$APPROVED_SG_APPSMITH_SHA256" \
  --woo-zip "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  --woo-sha256 "$APPROVED_WOO_ZIP_SHA256" \
  --sg-admin-email "$SG_TEST_ADMIN_EMAIL" \
  --sg-admin-first-name "Test3" \
  --sg-admin-last-name "Admin" \
  --runtime-user rootedops
```

- **Expected result**: Sealed `$DEPLOY_DIR/deployment-state/deployment-plan.json` (mode `0600`) and `$DEPLOY_DIR/deployment-state/commerce-profile.json` created with:
  - Verified `plan_sha256`, exact 40-char repo revisions, pre-approved WooCommerce ZIP SHA-256, and canonical `commerce_profile_sha256` (scoped to isolated Test3 container/DB/URL names — never production `erp.danks.store` or production inbox paths).
  - All 6 unified components planned in topological order: `core-compose` → `mushroomprocess-db` → `signaturegate-db` → `wordpress-woo` → `commerce-release` (C.6) → `appsmith-artifacts`.
  - `"auto_activate": false`, `"isolation_required": true`, `"external_credentials.policy": "absent-disabled"`, and the enumerated list of manual browser steps.
- **Stop condition**: Any preflight blocker (dirty checkout, WooCommerce SHA-256 mismatch, missing `.commerce-venv` `psycopg`, missing provenance, or unavailable required component).
- **Safe continuation**: Fix the reported preflight blocker and re-run `deploy-plan`; nothing on the host was mutated.

---

## Stage 4 — Apply, verify, and confirm container persistence

### 4.1 Apply the sealed plan (single coordinated command; safe to resume or repeat)

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`).
- **Command**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-apply \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"
```

- **Expected result**:
  - `deploy-apply` acquires exclusive `target.lock`, re-verifies `plan_sha256`, repository commits, target identity, and sealed `runtime_binding` before every stage, and executes all 6 components in order:
    1. `core-compose`: runs provenance-checked `host_recovery.py start --resume`, builds pinned ERPNext v16 (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), starts all baseline services, and records `startup-receipt.json`.
    2. `mushroomprocess-db`: initializes MushroomProcess in `migration_manifest.py` order (157 tables, migrations 103–105 included), provisions restricted roles (`066`/`074`, `ROLE_PASSWORDS.sql`, never in argv), loads the synthetic example recipe, and verifies `"state": "initialized"`.
    3. `signaturegate-db`: initializes SignatureGate (`db/schema.sql`, 40 tables), loads terminology seeds, provisions Directory Manager (`$SG_TEST_ADMIN_EMAIL`), and verifies `"state": "initialized"`.
    4. `wordpress-woo`: initializes both WordPress sites idempotently, mounts the verified WooCommerce ZIP read-only into `dank-wordpress-cli` (`/run/rootedops-artifacts/woocommerce.zip:ro`), and verifies tracked MU plugins and disabled external commerce flags.
    5. `commerce-release` (C.6 `scripts/commerce_release.py --component-interface`): bound to the outer `plan_sha256` and `commerce_profile_sha256`; generates any missing internal commerce tokens, verifies MushroomProcess migrations (`current`), verifies ERPNext `rootedops_commerce` and WordPress MU plugins, installs Git-managed RootedOps catalog n8n workflows (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) with `active: false`, and verifies `writers_enabled: false`.
    6. `appsmith-artifacts`: verifies canonical MushroomProcess and SignatureGate export digests, provenance (`ee26d584...`), and zero embedded secrets.
  - `deploy-verify` independently reads back all 6 stages and reports `"ok": true`, `"writers_enabled": false`, and `"full_acceptance_complete": false` (until Stage 5 browser acceptance completes).
  - Re-running `deploy-apply` immediately afterwards skips every verified stage (`skipped_verified`) with zero unintended changes.
- **Stop condition**: Non-zero exit, `stage_apply_failed`, `target_or_config_drift`, `revision_drift`, or `missing_required_internal`.
- **Safe continuation**: Inspect `$DEPLOY_DIR/deployment-state/stages/<component>.json` (and `$DEPLOY_DIR/startup-failure.json` if `core-compose` failed) without deleting volumes, fix the root cause, and re-run the exact same `deploy-apply` command. Already-verified completed stages skip cleanly via live readback. Never run `deploy-activate` for production writers on clean Test3.

### 4.2 Verify ERPNext v16 assets and container recreation persistence

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`).
- **Command**:

```bash
core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
"${core[@]}" exec -T erpnext-backend bench --site erp-test3.dankmushrooms.net list-apps
"${core[@]}" exec -T erpnext-frontend curl -fsSI -H "Host: erp-test3.dankmushrooms.net" \
  http://127.0.0.1:8080/assets/rootedops_commerce/js/item_commerce.js | head -n 5
"${core[@]}" up -d --force-recreate --no-deps \
  erpnext-backend erpnext-websocket erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-frontend
"${core[@]}" exec -T erpnext-frontend curl -fsSI -H "Host: erp-test3.dankmushrooms.net" \
  http://127.0.0.1:8080/assets/rootedops_commerce/js/item_commerce.js | head -n 5
```

- **Expected result**: All 6 apps (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`) listed; `HTTP/1.1 200 OK` on `item_commerce.js` both before and after `--force-recreate` with zero runtime repair.
- **Stop condition**: Missing app, HTTP non-200, or anonymous volume created.
- **Safe continuation**: Inspect `erpnext-backend` and `erpnext-frontend` logs and verify the pinned `docker/erpnext-custom.Dockerfile` build.

---

## Stage 5 — Manual account, browser, and optional DNS/TLS steps

These steps cannot be automated headlessly on Community Edition / browser UIs and are explicitly enumerated in `deployment-plan.json`:

1. **Private SSH tunnels (operator workstation)**: look up loopback ports on Test3 via `python3 "$HOME/RootedOps/scripts/private_upstream.py"` (or `sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps`) and forward local SSH tunnels (`ssh -L ...`) to Appsmith, ERPNext, WooCommerce (`shop-test3`), and n8n.
2. **Appsmith CE browser setup & C.6 isolated workflow acceptance** (exact datasource bindings are printed in the `appsmith-artifacts` stage receipt and documented in [Deployment orchestration](../engineering/specifications/deployment-orchestration.md)):
   - Claim the initial Appsmith admin account using `$SG_TEST_ADMIN_EMAIL`.
   - Pre-provision the declared MushroomProcess datasources (`mushroomprocess-postgres`, `mushroomprocess-shipping`, `mushroomprocess-catalog`, `mushroomprocess-commerce-n8n`), import `MushroomProcess/appsmith/MushroomProcess.json`, import a **second time** into the same application to confirm zero duplicate datasources and preserved local bindings (`MushroomProcess` `#159`), and verify `Lots_qLots`, `Fulfillment_qFulfillmentStage`, and `Inventory - Commerce Mapping_qCatalogList`.
   - Pre-provision `signaturegate-postgres`, import `SignatureGate/appsmith/Rooted Psyche Membership Ops.json`, sign in as `$SG_TEST_ADMIN_EMAIL`, and verify authorized Directory Manager access and denied Donations Reviewer access.
   - **Normal isolated product-mapping & Publish & Activate Product walkthrough** (requires isolated ERPNext + WooCommerce + local n8n credentials configured on Test3): open an isolated synthetic product mapping in Appsmith `Inventory - Commerce Mapping`, record a synthetic ERPNext **Tax Classification** review in ERPNext, and run **Publish & Activate Product** against the isolated local WooCommerce store (`shop-test3.dankmushrooms.net`) only — never against production.
3. **ERPNext Setup Wizard**: sign in as `Administrator` with `ERPNEXT_ADMIN_PASSWORD` from `$DEPLOY_DIR/.env`, complete the wizard with synthetic organization details, and open an Item form to confirm `item_commerce.js` and the **Tax Classification** / **Edit Commerce Content** dialogs load.
4. **n8n owner setup**: claim the local owner account and verify the three imported catalog workflows (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) are present and inactive (`active: false`).
5. **Optional selected-service HTTPS publication** (skip for private-tunnel-only development):

```bash
export TEST3_PUBLIC_IPV4="REPLACE_WITH_TEST3_IPV4"
export CERTBOT_EMAIL="REPLACE_WITH_OPERATOR_EMAIL"
ACTIVE_SERVICES=(erpnext appsmith n8n nocodb documenso listmonk dank-wordpress rootedpsyche-wordpress tymeslot rallly)
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" dns \
  --deployment "$DEPLOY_DIR" --expected-ip "$TEST3_PUBLIC_IPV4" --live --services "${ACTIVE_SERVICES[@]}"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" publish \
  "$DEPLOY_DIR" --expected-ip "$TEST3_PUBLIC_IPV4" --email "$CERTBOT_EMAIL" \
  --accounts-configured --services "${ACTIVE_SERVICES[@]}"
```

---

## Stage 6 — Operational acceptance and return to the worker pool

### 6.1 Verify credential isolation and run local-only synthetic backup validation

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`).
- **Command**:

```bash
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" audit-credentials --deployment "$DEPLOY_DIR"
ls -la /mnt/GoogleDrive-* 2>/dev/null || echo "NO_FALLBACK_MNT_DIRS_OK"

mkdir -p "$HOME/test3-backups" && chmod 700 "$HOME/test3-backups"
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

- **Expected result**: `audit-credentials` returns `"ok": true` with zero external secrets and zero `/mnt/GoogleDrive-*` directories; local synthetic `backup-stack.sh` snapshot passes `SHA256SUMS` and `recovery_bundle.py validate` with zero remote Google Drive traffic.
- **Stop condition**: Any non-blank external credential, enabled external flag, or backup validation failure.

### 6.2 Reboot persistence, artifact registration, and worker pool return

- **Where / As whom**: New Test3 host as `rootedops`, then each authorized worker host (`ai-dank`, `ai-edanks`, `ai-rooted`).
- **Commands on Test3**:

```bash
sudo reboot
```

After reconnect as `rootedops`:

```bash
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify "$DEPLOY_DIR/deployment-state/deployment-plan.json"
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" audit-credentials --deployment "$DEPLOY_DIR"
python3 "$HOME/RootedOps/scripts/recovery_artifact_cleanup.py" add-root "$HOME/test3-backups"
python3 "$HOME/RootedOps/scripts/recovery_artifact_cleanup.py" register \
  --resource-id "test3-clean-backup-validation" --owner-run-id "test3-clean-rebuild" \
  --kind backup_staging --state completed --path "$HOME/test3-backups/test3-grouped" \
  --published --accepted --notes "Initial clean-install local backup validation snapshot"
```

- **Commands on each authorized native worker host** (verify exact Stage 2.1 fingerprint interactively):

```bash
ssh-keygen -R appsmith-test3.dankmushrooms.net
ssh rootedops@appsmith-test3.dankmushrooms.net 'hostname && whoami'
```

- **Expected result**: All baseline containers recover automatically across reboot, `deploy-verify` still passes with `writers_enabled: false`, external integrations remain inert, local backup snapshot is registered with run ownership, and authorized workers reconnect with strict host-key checking.

---

## In-place upgrade procedure

Use `--mode in-place-upgrade` to advance an existing RootedOps deployment (for example, from pre-C.6 MushroomProcess `86a9f8b5` to C.6 `7de8ce3a`) without rotating existing credentials or auto-activating writers.

- **Where / As whom / Cwd**: Target host as `rootedops` (`$HOME`).
- **Prerequisites**: A verified pre-upgrade backup receipt JSON (`$BACKUP_RECEIPT`), clean pinned Git checkouts, and an existing `.commerce-venv` with `psycopg`.
- **Commands**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-plan \
  --mode in-place-upgrade \
  --deployment "$DEPLOY_DIR" \
  --environment-id "<target-env-id>" \
  --hostname-suffix "<suffix-or-empty>" \
  --repo "RootedOps=$HOME/RootedOps" \
  --repo "MushroomProcess=$HOME/MushroomProcess" \
  --repo "SignatureGate=$HOME/SignatureGate" \
  --backup-receipt "$BACKUP_RECEIPT" \
  --runtime-user rootedops

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-apply \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"
```

- **Safeguards enforced**:
  - Refuses an empty MushroomProcess database or missing `--backup-receipt`.
  - Records SHA-256 fingerprints of all existing `.env` credentials before `apply` and fails closed (`unexpected_credential_rotation`) if any existing credential changes.
  - `mushroomprocess-db` delegates pending forward migrations (`103`–`105`) to C.6 `commerce-release` (which runs `deploy_latest_migrations.sh` with a pre-migration dump and `066`/`074` verification) and reconciles cleanly as `complete-verified` on repeat `deploy-apply`.
  - Refuses any unreviewed pending commerce step that appeared after `deploy-plan` (`Unreviewed pending operations`).
  - Preserves unrelated running services and never auto-activates writers.

---

## Full-data disaster recovery summary

Full-data disaster recovery from a production backup bundle is a separate operator procedure documented in [Backup and recovery](backup-and-recovery.md) and [Deployment orchestration](../engineering/specifications/deployment-orchestration.md#separate-full-data-disaster-recovery-acceptance-plan). After `scripts/recovery_bundle.py validate "$BUNDLE"` and `scripts/full_restore.py`, run the coordinated verification and fencing check against the restored deployment:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-plan \
  --mode full-data-recovery \
  --deployment "$DEPLOY_DIR" \
  --environment-id "<recovery-env-id>" \
  --hostname-suffix "-test3" \
  --repo "RootedOps=$HOME/RootedOps" \
  --repo "MushroomProcess=$HOME/MushroomProcess" \
  --repo "SignatureGate=$HOME/SignatureGate" \
  --recovery-bundle "$BUNDLE" \
  --runtime-user rootedops

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-apply \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"
```

- **Safeguards enforced**: Requires verified `SHA256SUMS` and `meta/recovery-inventory.json`; refuses empty-install `host_recovery.py start` when `RESTORE_STARTED` exists; verifies zero active stock/catalog writers (`writers_enabled: false`); refuses production writer activation (`activation_denied_on_isolated_target`).

---

## Optional explicitly authorized activation and fencing

Installation, upgrade, disaster recovery, and host reboot **never** activate external writers or scheduled stock/catalog jobs.

- **Explicit activation** (production or explicitly approved isolated target with a reviewed policy file SHA-256):

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-activate \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json" \
  --component commerce-release \
  --policy-sha256 "$REVIEWED_POLICY_SHA256" \
  --authorize
```

  On isolated `fresh-install` / `full-data-recovery` targets, `deploy-activate` fails closed (`activation_denied_on_isolated_target`) unless `--allow-isolated-policy` is explicitly passed AND the C.6 profile declares an approved isolated target (`.test` hosts only).

- **Immediate fencing / rollback** (stops timers and catalog sockets, unpublishes catalog n8n workflows, clears volatile authorization markers, and waits for active writer service drain; fails closed on `drain_timeout` or uncertainty):

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-fence \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json" \
  --reason "<operator-reason>"
```

---

## Sanitized isolated qualification transcript

Executed against isolated containers (`postgres:16`, `n8nio/n8n:3.6.8`, internal Docker networks, temporary workdirs, non-host `systemd_dir`/`run_dir`) on `appsmith-test3.dankmushrooms.net` without disturbing held services (`C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*`, `omnigent-test3`, `rootedops-full-test`), using merged `MushroomProcess` `7de8ce3a` and `SignatureGate` `794ce97f`:

```text
=== SCENARIO A: CLEAN INSTALL (REAL DeploymentOrchestrator + REAL C.6 commerce_release.py) ===
FRESH_PLAN_OK sha=e8390b09635bb60b stages=['mushroomprocess-db', 'signaturegate-db', 'commerce-release', 'appsmith-artifacts']
FRESH_APPLY_1_OK stages=[('mushroomprocess-db', 'applied'), ('signaturegate-db', 'applied'), ('commerce-release', 'applied'), ('appsmith-artifacts', 'skipped_verified')] auto_activated=False
FRESH_APPLY_2_REPEAT=[('mushroomprocess-db', 'skipped_verified'), ('signaturegate-db', 'skipped_verified'), ('commerce-release', 'skipped_verified'), ('appsmith-artifacts', 'skipped_verified')]
FRESH_VERIFY_OK=True c6_status=verified n8n=current mp_mig=current writers_enabled=False full_acceptance_complete=False
DRIFT_PROFILE_REFUSED=target_or_config_drift
ISOLATED_ACTIVATION_REFUSED=activation_denied_on_isolated_target
FRESH_FENCE_OK=True drained=True n8n_fenced=True
CLEANUP_CHECK_PS=0

=== SCENARIO B: PRE-C.6 IN-PLACE UPGRADE (86a9f8b5 -> 7de8ce3a, migrations 103-105) ===
PRE_C6_INIT= MP_INIT_OK tables=151
UPGRADE_PLAN_OK pending= ['mushroomprocess_migrations']
UPGRADE_APPLY_1_OK= [('mushroomprocess-db', 'verified_noop'), ('commerce-release', 'applied')]
UPGRADE_APPLY_2_REPEAT= [('mushroomprocess-db', 'skipped_verified'), ('commerce-release', 'skipped_verified')]
UPGRADE_POST_MP_DB= initialized tables= 157 missing= [] recipes_preserved= 2->2

=== SCENARIO C: SYNTHETIC FULL-DATA RECOVERY ===
DR_APPLY_OK= True auto_activated= False
DR_VERIFY_OK= True writers_enabled= False
DR_ACTIVATION_REFUSED= activation_denied_on_isolated_target
SCENARIOS_B_AND_C_PASSED_100_PERCENT
CLEANUP_CHECK_PS=0
```

Preserved native ERPNext v16 qualification evidence (earlier in PR `#306` on Test3): pinned custom image build (`118s` cold / `2s` cached), `mariadb:11.4` + `redis:7.2-alpine`, 6-app bootstrap (`170s`), 5 runtime containers running with `ANONYMOUS_VOLUMES=0`, HTTP `200` on `/api/method/ping`, `frappe-favicon.svg`, `item_commerce.js`, and `payroll_entry.js`, full destroy + recreate without runtime repair, and `backup/volume-tools.sh` validation of the v16 `erpnext_sites.tgz` archive.

---

## Remaining limitations and operator authorization gate

The following items **cannot** be executed on Test3 prior to an operator-authorized rebuild window because `/home/rootedops/C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*`, `omnigent-test3`, and `rootedops-full-test` currently hold host ports, systemd timers, and ~7 GiB RAM:

1. **Actual bare-metal Ubuntu 24.04 reimage & `linode_bootstrap.sh` run** (Stages 2–3.1).
2. **Full-stack simultaneous Compose startup + Stage 5 browser UI walkthrough** (Appsmith CE double-import `#159`, normal Appsmith Product/Lot mapping → ERPNext Tax Classification → isolated WooCommerce Publish & Activate Product, ERPNext Setup Wizard, n8n owner claim).
3. **Host reboot persistence check** (Stage 6.2 `sudo reboot` followed by `host_recovery.py status` and `deploy-verify`).
4. **Intentionally unavailable external integrations on clean Test3**: Google OAuth, Clover payments, USPS shipping/postage, Google Drive/rclone mounts, external SMTP, AI provider keys, Dell inference tunnel, and remote backup writes.

---

## Troubleshooting and individual component commands

Do not use these commands during the normal primary installation path; they are retained for targeted diagnostics if a single stage receipt in `$DEPLOY_DIR/deployment-state/stages/` reports a failure:

- Inspect MushroomProcess / SignatureGate 4-state DB status:
  `sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" inspect-mp-db --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" --docker-cmd "sudo docker"`
  `sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" inspect-sg-db --deployment "$DEPLOY_DIR" --sg-repo "$HOME/SignatureGate" --docker-cmd "sudo docker"`
- Inspect C.6 commerce release read-only plan:
  `sudo python3 "$HOME/RootedOps/scripts/commerce_release.py" --repo "$HOME/RootedOps" --mp-repo "$HOME/MushroomProcess" --dotenv "$DEPLOY_DIR/.env" --profile "$DEPLOY_DIR/deployment-state/commerce-profile.json" --python "$HOME/RootedOps/.commerce-venv/bin/python" plan`
- Inspect Appsmith export provenance and local datasource binding plan:
  `sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" appsmith-verify --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" --sg-repo "$HOME/SignatureGate"`

---

## Post-installation acceptance checklist

- [ ] Ubuntu 24.04 LTS, UFW active, only approved SSH public keys installed, strict host-key checking verified.
- [ ] Sealed `deployment-plan.json`, `commerce-profile.json`, and `apply-receipt.json` recorded with `"auto_activated": false`; repeat `deploy-apply` skips all 6 verified stages cleanly (`skipped_verified`).
- [ ] `deploy-verify` passes with `writers_enabled: false` and zero missing internal components.
- [ ] ERPNext has all 6 apps installed (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), serves `item_commerce.js` via image-baked `/home/frappe/frappe-bench/assets` (zero anonymous volumes), and survives `--force-recreate` without manual repair.
- [ ] `inspect-mp-db` (157 tables, C.6 migrations 103–105) and `inspect-sg-db` (40 tables) report `"state": "initialized"`; Appsmith CE double-import (`#159`), SignatureGate authorized/denied probes, and isolated Product Mapping → ERPNext Tax Classification → Publish & Activate Product walkthrough pass.
- [ ] Both WordPress sites and pre-approved SHA-256 offline WooCommerce pass `wordpress-woo` idempotently with 5 tracked MU plugins verified and external commerce flags disabled.
- [ ] Git-managed n8n catalog workflows (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) installed via C.6 `commerce-release` with fixed IDs and verified `active: false`.
- [ ] `audit-credentials` passes with zero external credentials and zero `/mnt/GoogleDrive-*` fallback directories.
- [ ] Local synthetic `backup-stack.sh` snapshot passes `SHA256SUMS` and `recovery_bundle.py validate`.
- [ ] Post-reboot `status` and `deploy-verify` pass and authorized workers connect with verified host keys.

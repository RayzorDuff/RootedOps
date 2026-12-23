# Test3 clean bare-metal reinstallation

Use this operator runbook to reconstruct an isolated, credential-free RootedOps development environment on the Test3 Linode (`appsmith-test3.dankmushrooms.net`) from pinned Git source, generated local secrets, application schemas, and published application artifacts.

This procedure uses the maintained coordinated RootedOps entrypoint (`scripts/host_recovery.py` + `scripts/clean_install_apps.py` + `scripts/deployment_orchestrator.py`): **plan and preflight → apply or resume → explicit manual/browser steps → acceptance**. For the shared v1 component interface, C.6 commerce integration handoff, detailed datasource/workflow tables, and the separate full-data disaster recovery acceptance plan, see [Deployment orchestration](../engineering/specifications/deployment-orchestration.md). For production data restoration, follow [Backup and recovery](backup-and-recovery.md) instead.

## Scope, component status, and estimates

| Layer | Components | Clean Test3 status |
| --- | --- | --- |
| Required baseline infrastructure | Ubuntu 24.04 LTS, Docker Engine & Compose v2, Nginx, UFW, fail2ban, Appsmith (`v2.4.2`), PostgreSQL, NocoDB, n8n, ERPNext/HRMS/ESS + `rootedops_payroll` + `rootedops_commerce` (pinned `frappe/erpnext:version-16` digest, image-baked `/home/frappe/frappe-bench/assets` symlink, `webserver_host`/`webserver_port` configured for v16 Socket.IO), Documenso (`v2.20.0` + test P12), Listmonk, Tymeslot, Rallly (pinned `26927f47`), Mailpit SMTP sink | Locally functional with generated secrets |
| Required application schemas & artifacts | MushroomProcess schema (`migration_manifest.py`), restricted roles (`066`/`074`), synthetic recipe fixture & Appsmith export; SignatureGate schema (`db/schema.sql`), seeds, initial Directory Manager & provenance-checked Appsmith export; Dank & Rooted Psyche WordPress + pre-approved SHA-256 offline WooCommerce ZIP; approved Git-managed n8n workflows imported inactive | Locally functional on synthetic fixtures |
| Optional profiles (disabled by default) | Authentik (`identity`), MailFlow (`mail`), LibreChat / LibreChat Kids (AI keys blank), Omnigent (`omnigent`) | `COMPOSE_PROFILES=""`; opt-in separately |
| Intentionally unavailable external integrations | Google OAuth, Clover/payments, USPS shipping/postage, Google Drive/rclone board mounts (read-only local fixtures), external SMTP, AI provider keys, Dell inference tunnel, remote backups | Absent and disabled; never copy production credentials |
| Concurrent / deferred workstreams | C.6 commerce adapters (`#235`), OrgWorks, custom MailFlow images, repeatable Omnigent rollout (`#300`/`#309`), worker GitHub access (`#295`) | Separately managed; do not merge unfinished branches |

**Capacity and duration estimates:**

- **Target Linode**: Ubuntu 24.04 LTS, 6 vCPU / 16 GiB RAM / 315 GiB disk (estimate: >= 60 GiB free).
- **Measured isolated Test3 component timings**: Pinned ERPNext v16 custom image build `118s` cold / `2s` cached; 6-app `erpnext-bootstrap.sh` `170s`; MushroomProcess + SignatureGate schema init `< 15s`.
- **Unmeasured full bare-metal operator estimate**: ~45–75 minutes end-to-end (Stage 1 preservation ~10–15 min, Stage 2 reimage & SSH ~10 min, Stages 3–4 plan + apply ~15–25 min, Stages 5–6 browser UI + acceptance ~15–25 min). Record every manual intervention during the actual rebuild so repeatable steps are moved into maintained tooling.

## Pre-reimage readiness checklist

- [ ] Production C.5.2 acceptance complete and explicit operator authorization recorded for Test3 reimage.
- [ ] Maintenance window announced; no active worker or C.6 acceptance session requires current Test3.
- [ ] All active holds (`C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `omnigent-test3`, active systemd timers) signed off.
- [ ] Owner-aware host audit (`clean_install_apps.py audit-host`) completed with every dirty checkout, unpushed commit, linked worktree, and `.bundle` file individually preserved or attested.
- [ ] Off-host preservation verified by `clean_install_apps.py preserve-verify` (exact source SHA-256 match, bare-repo `git bundle verify` + `fetch`, Mac/Linux `SHA256SUMS`, and `preservation-receipt.json` `"ok": true`).
- [ ] Approved SSH public keys saved and verified (zero private keys, zero obsolete recovery keys).
- [ ] Exact 40-character approved Git commits and reviewed WooCommerce release ZIP SHA-256 recorded.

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

- **Where / As whom**: Operator workstation -> SSH to existing Test3 as `rootedops`.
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
- **Stop condition**: Any active C.6/worker session or unsigned hold marker exists.
- **Safe continuation**: Obtain sign-off from the owning operator before continuing; never kill active sessions or delete existing Test3 artifacts.

### 1.2 Run owner-aware host audit and recovery disk inventory (read-only)

- **Where / As whom**: Operator workstation -> SSH to existing Test3 as `rootedops` (streams read-only copies from workstation without modifying Test3).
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

- **Expected result**: Complete inventory of every `.git` repo, linked worktree (`.git` file), and `*.bundle` across both `/tmp` and `/home`, plus allocated-vs-apparent disk totals.
- **Stop condition**: `errors > 0` or any unreviewed item in `needs_preservation` or `bundles`.
- **Safe continuation**: Reconcile each flagged item individually in Step 1.3 (push branch to origin, create a bundle/archive off-host, or record an explicit operator attestation).

### 1.3 Transfer required artifacts without suppressing errors and verify off-host restorability

- **Where / As whom**: Operator workstation (Mac or Linux).
- **Procedure**:
  1. Copy every required bundle (from `/tmp` and `/home` paths listed in `test3-host-audit.json`) and any needed dirty-checkout patch/archive/acceptance receipts into `$PRESERVE_DIR/artifacts/` using `scp` or `ssh ... tar` **without** `2>/dev/null || true`, and record each item in `$PRESERVE_DIR/manifest.json` (`{"items": [{"source_path": "...", "local_relpath": "artifacts/..."}]}`).
  2. For any `needs_preservation` item already pushed to remote or reviewed for discard, record an explicit operator entry in `$PRESERVE_DIR/attestations.json` (`{"attestations": [{"source_path": "...", "disposition": "already_pushed|reviewed_discard|preserved_separately", "reason": "...", "operator": "<name>"}]}`).
  3. Export and filter approved SSH public keys, then run `preserve-verify` to prove every copied artifact matches its source SHA-256, every `.bundle` verifies and fetches cleanly inside a bare Git repository, and SSH keys contain no private or obsolete keys:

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

## Stage 3 — Bootstrap host and review the sealed deployment plan

Set these session variables once on the **new Test3 host as `rootedops`** using the exact approved 40-character commits and pre-approved WooCommerce ZIP SHA-256:

```bash
export APPROVED_ROOTEDOPS_SHA="REPLACE_WITH_REVIEWED_40_CHAR_ROOTEDOPS_SHA"
export APPROVED_MP_SHA="86a9f8b52cc4956e2bdb9964f1fa61e285fec4f6"
export APPROVED_SG_SHA="794ce97f976add7297fdc32addabafe9670c751a"
export APPROVED_SG_APPSMITH_SHA256="ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370"
export WOO_VERSION="9.8.5"
export APPROVED_WOO_ZIP_SHA256="REPLACE_WITH_PREAPPROVED_64_HEX_WOOCOMMERCE_ZIP_SHA256"
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
```

### 3.1 Clone pinned repositories, bootstrap Ubuntu host, and download verified WooCommerce artifact

- **Where / As whom**: New Test3 host as `rootedops`.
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

mkdir -p "$HOME/reviewed-artifacts"
chmod 700 "$HOME/reviewed-artifacts"
curl -fsSL -o "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  "https://downloads.wordpress.org/plugin/woocommerce.${WOO_VERSION}.zip"
```

- **Expected result**: Docker, Nginx, UFW, and fail2ban installed; `$DEPLOY_DIR` prepared (`0700`) with generated local secrets, internal networks, read-only Board fixtures, test Documenso P12, and pinned ERPNext v16 inputs; `validate` passes.
- **Stop condition**: `validate` fails or `$DEPLOY_DIR` already exists.
- **Safe continuation**: Before any container or volume exists, run `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" regenerate "$DEPLOY_DIR" --hostname-suffix=-test3`.

### 3.2 Generate and review the sealed deployment plan (read-only preflight)

- **Where / As whom**: New Test3 host as `rootedops`.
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
  --woo-sha256 "$APPROVED_WOO_ZIP_SHA256"
```

- **Expected result**: Sealed `$DEPLOY_DIR/deployment-state/deployment-plan.json` (mode `0600`) created with verified `plan_sha256`, exact 40-char repo revisions, pre-approved WooCommerce ZIP SHA-256 verification, `"auto_activate": false`, `"isolation_required": true`, `"external_credentials.policy": "absent-disabled"`, and the enumerated list of manual browser steps.
- **Stop condition**: Any preflight blocker (dirty checkout, WooCommerce SHA-256 mismatch, missing provenance, or unavailable required component).
- **Safe continuation**: Fix the reported preflight blocker and re-run `deploy-plan`; nothing on the host was mutated.

---

## Stage 4 — Apply or safely resume

### 4.1 Start baseline containers, ERPNext v16, and verify container recreation

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" start "$DEPLOY_DIR" --resume
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"

core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
"${core[@]}" exec -T erpnext-backend bench --site erp-test3.dankmushrooms.net list-apps
"${core[@]}" exec -T erpnext-frontend curl -fsSI -H "Host: erp-test3.dankmushrooms.net" \
  http://127.0.0.1:8080/assets/rootedops_commerce/js/item_commerce.js | head -n 5
"${core[@]}" up -d --force-recreate --no-deps erpnext-backend erpnext-websocket erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-frontend
```

- **Expected result**: Provenance-checked `start --resume` acquires `start.lock`, records per-stage receipts under `$DEPLOY_DIR/start-stages/`, builds pinned ERPNext v16, initializes MariaDB/Redis and all 6 ERPNext apps (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), serves `item_commerce.js` HTTP `200`, and survives container recreation without manual repair.
- **Stop condition**: Non-zero exit or `$DEPLOY_DIR/startup-failure.json` written.
- **Safe continuation**: Inspect `$DEPLOY_DIR/startup-failure.json` and container logs without deleting volumes, fix the cause, and re-run `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" start "$DEPLOY_DIR" --resume` (already-verified completed stages skip via live readback).

### 4.2 Apply coordinated application initialization (MP, SG, WordPress/WooCommerce, n8n, Appsmith verify)

- **Where / As whom**: New Test3 host as `rootedops`.
- **Command**:

```bash
export SG_TEST_ADMIN_EMAIL="test3-admin@example.invalid"
n8n_cid=$(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps -q n8n)

# Run maintained idempotent application stages against the verified containers:
sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" mp-init \
  --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" \
  --provision-roles --load-example-recipe --docker-cmd "sudo docker"
sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" sg-init \
  --deployment "$DEPLOY_DIR" --sg-repo "$HOME/SignatureGate" \
  --admin-email "$SG_TEST_ADMIN_EMAIL" --admin-first-name "Test3" --admin-last-name "Admin" \
  --docker-cmd "sudo docker"
sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" wp-init \
  --deployment "$DEPLOY_DIR" \
  --woo-zip "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  --woo-sha256 "$APPROVED_WOO_ZIP_SHA256" --docker-cmd "sudo docker"
sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$n8n_cid" install
sudo python3 "$HOME/RootedOps/scripts/clean_install_apps.py" appsmith-verify \
  --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" --sg-repo "$HOME/SignatureGate"

# Re-verify end-to-end coordinated plan state via independent readback (repeat-safe no-op):
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-apply \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json" \
  --repo "RootedOps=$HOME/RootedOps" \
  --repo "MushroomProcess=$HOME/MushroomProcess" \
  --repo "SignatureGate=$HOME/SignatureGate" \
  --woo-zip "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  --woo-sha256 "$APPROVED_WOO_ZIP_SHA256" \
  --n8n-container "$n8n_cid"
```

- **Expected result**:
  - MushroomProcess initializes in manifest order with secret-safe role provisioning (`ROLE_PASSWORDS.sql`, never in argv) and 4-state DB readback reports `"state": "initialized"`.
  - SignatureGate initializes with terminology seeds and Directory Manager (`SG_TEST_ADMIN_EMAIL`).
  - Both WordPress sites initialize idempotently; `wp-init` mounts the verified WooCommerce ZIP read-only directly into `dank-wordpress-cli` (`/run/rootedops-artifacts/woocommerce.zip:ro`) and verifies tracked MU plugins and disabled commerce flags.
  - RootedOps catalog n8n workflows install with fixed IDs and remain inactive (`active: false`).
  - `appsmith-verify` confirms canonical export hashes and zero embedded secrets.
  - `deploy-apply` records durable verified stage receipts in `$DEPLOY_DIR/deployment-state/` with `"auto_activated": false`. Re-running `deploy-apply` skips every verified stage cleanly.
- **Stop condition**: Any stage fails closed (`partial_or_unknown` DB state, WooCommerce digest mismatch, repository revision drift, or failed readback).
- **Safe continuation**: Inspect the failed stage receipt under `$DEPLOY_DIR/deployment-state/stages/`, fix the root cause without deleting volumes, and re-run `deploy-apply` (or regenerate `deploy-plan` if a repository revision intentionally changed). Never run `deploy-activate` for production writers on clean Test3.

---

## Stage 5 — Manual account, browser, and optional DNS/TLS steps

These steps cannot be automated headlessly on Community Edition / external providers and are explicitly enumerated in the deployment plan:

1. **Private SSH tunnel (operator workstation)**: look up loopback ports or container IPs on Test3 via `scripts/private_upstream.py` and forward local tunnels to Appsmith, ERPNext, and n8n.
2. **Appsmith CE browser setup** (exact bindings printed by `appsmith-verify` and documented in [Deployment orchestration](../engineering/specifications/deployment-orchestration.md)):
   - Claim initial admin account using `SG_TEST_ADMIN_EMAIL`.
   - Pre-provision the declared MushroomProcess datasources, import `MushroomProcess/appsmith/MushroomProcess.json`, import a **second time** into the same application to confirm zero duplicate datasources and preserved local bindings (`MushroomProcess` `#159`), and verify `Lots_qLots`, `Fulfillment_qFulfillmentStage`, and `Inventory - Commerce Mapping_qCatalogList`.
   - Pre-provision `signaturegate-postgres`, import `SignatureGate/appsmith/Rooted Psyche Membership Ops.json`, sign in as `SG_TEST_ADMIN_EMAIL`, and verify authorized Directory Manager access and denied Donations Reviewer access.
3. **ERPNext Setup Wizard**: sign in as `Administrator` with `ERPNEXT_ADMIN_PASSWORD` from `$DEPLOY_DIR/.env`, complete the wizard with synthetic organization details, and open an Item form to confirm `item_commerce.js` loads.
4. **n8n owner setup**: claim the local owner account and verify the three imported catalog workflows remain inactive (`active: false`).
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

- **Where / As whom**: New Test3 host as `rootedops`.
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

- **Where / As whom**: New Test3 host as `rootedops`, then authorized worker hosts (`ai-dank`, `ai-edanks`, `ai-rooted`).
- **Commands on Test3**:

```bash
sudo reboot
```

After reconnect as `rootedops`:

```bash
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"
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

- **Expected result**: All baseline containers recover automatically across reboot, external integrations remain inert, local backup snapshot is registered with run ownership, and authorized workers reconnect with strict host-key checking.

---

## Post-installation acceptance checklist

- [ ] Ubuntu 24.04 LTS, UFW active, only approved SSH public keys installed, strict host-key checking verified.
- [ ] Sealed `deployment-plan.json` and `apply-receipt.json` recorded with `"auto_activated": false`; repeat `deploy-apply` skips all verified stages cleanly.
- [ ] ERPNext has all 6 apps installed (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), serves `item_commerce.js` via image-baked `/home/frappe/frappe-bench/assets` (zero anonymous volumes), and survives container recreation without manual repair.
- [ ] `inspect-mp-db` and `inspect-sg-db` report `"state": "initialized"`; Appsmith CE double-import (`#159`) and SignatureGate authorized/denied probes pass.
- [ ] Both WordPress sites and pre-approved SHA-256 offline WooCommerce pass `wp-init` idempotently with 5 tracked MU plugins verified and external commerce flags disabled.
- [ ] Git-managed n8n workflows installed with fixed IDs and verified `active: false`.
- [ ] `audit-credentials` passes with zero external credentials and zero `/mnt/GoogleDrive-*` fallback directories.
- [ ] Local synthetic `backup-stack.sh` snapshot passes `SHA256SUMS` and `recovery_bundle.py validate`.
- [ ] Post-reboot `status` passes and authorized workers connect with verified host keys.

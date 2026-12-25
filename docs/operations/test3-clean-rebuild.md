# Test3 clean bare-metal reinstallation

Use this operator runbook to reconstruct an isolated, credential-free RootedOps development environment on the Test3 Linode (`appsmith-test3.dankmushrooms.net`) from pinned Git source, generated local secrets, application schemas, and published application artifacts.

This procedure uses the single maintained RootedOps deployment entrypoint (`scripts/host_recovery.py` delegating to `scripts/deployment_orchestrator.py` and the merged C.6 `scripts/commerce_release.py --component-interface` component): **plan and preflight → single apply or safe resume → independent verify → ordered local browser/integration walkthrough → acceptance**. You do not need to run individual component installers during Stages 3–4.

For the v1 component interface contract, datasource/workflow tables, and the separate full-data disaster recovery acceptance plan, see [Deployment orchestration](../engineering/specifications/deployment-orchestration.md). For production data restoration, follow [Backup and recovery](backup-and-recovery.md) instead.

## Lifecycle modes at a glance

| Lifecycle mode | Flag / Entrypoint | External credentials & writers | Primary section |
| --- | --- | --- | --- |
| **Clean installation** (this runbook's main path) | `host_recovery.py deploy-plan --mode fresh-install` → `deploy-apply` → `deploy-verify` | Generated local secrets only; external credentials absent and disabled; zero active production writers | [Stages 1–6](#stage-1--pre-reimage-preservation-and-approval) |
| **In-place upgrade** (existing deployment) | `host_recovery.py deploy-plan --mode in-place-upgrade --backup-receipt ...` → `deploy-apply` → `deploy-verify` | Existing `.env` credentials preserved (rotation refused); ordered schema → stock identity → mandatory `066`/`074`/`104` role verification; no auto-activation | [In-place upgrade procedure](#in-place-upgrade-procedure) |
| **Full-data disaster recovery** (from backup bundle) | `full_restore.py` + `host_recovery.py deploy-plan --mode full-data-recovery --recovery-bundle ...` → `deploy-apply` → `deploy-verify` | All production writers fenced; activation refused on isolated recovery targets | [Full-data disaster recovery summary](#full-data-disaster-recovery-summary) |
| **Optional explicitly authorized activation** | `host_recovery.py deploy-activate <plan.json> --component commerce-release --policy-sha256 <64-hex> --authorize` | Never run automatically; refused on isolated Test3 without an explicit isolated policy override | [Optional activation and fencing](#optional-explicitly-authorized-activation-and-fencing) |

## Prerequisites, privileges, and operator-supplied values

Collect every value below **before** starting Stage 1. Never add `rootedops` to the `docker` group or run the entire procedure as `root`:

- **Non-root `rootedops` account** executes Git clones/checkouts, `.commerce-venv` creation, `audit-credentials`, and `recovery_artifact_cleanup.py` registration.
- **`sudo` (explicit privilege boundary)** is used only for host bootstrap (`linode_bootstrap.sh`), Docker/Compose orchestration (`host_recovery.py`, `install_n8n_workflows.py`, `provision_erpnext_integration_user.py`, `deploy_commerce_release_b.py`), and `backup-stack.sh`. Elevated n8n rollback exports pass `--backup-owner rootedops` so backups stay privately readable (`0600`) by `rootedops`.
- **Repository access**: `RayzorDuff/RootedOps`, `RayzorDuff/MushroomProcess`, and `RayzorDuff/SignatureGate` are cloned over public HTTPS (no SSH deploy keys or worker GitHub tokens are required on Test3 for read-only detached checkouts; if a repository is private in your environment, authenticate with a read-only personal/deploy token or off-host mirror before Stage 3).

| Operator-supplied value | How to obtain and verify before beginning |
| --- | --- |
| `APPROVED_ROOTEDOPS_SHA` | Exact 40-char commit SHA of merged RootedOps `main` including PR `#306` (reconciled on top of merged `main` `f56e8db42a498a8b07c874d36993b85d30df2dab`, incorporating C.6 PR `#310`, checkout PR `#311`, commerce refinement `#312`, Ecwid retirement `#313`/`#323`, paid standing completion `#314`/`#319`, n8n `--sudo-docker` `#316`, bounded gh access `#321`, and commerce standing/reboot recovery `#322`/`#325`). Confirm via `git ls-remote https://github.com/RayzorDuff/RootedOps.git refs/heads/main`. |
| `APPROVED_MP_SHA` | `7c854cd50177ccda9c37c2dcfcdd634282297893` (merged MushroomProcess `main`: C.6 PR `#197` migrations 103–105 + PR `#199` migration 106 catalog storefront details + PR `#206` migration 107 multi-lot harvest batches & QR scanning). |
| `APPROVED_SG_SHA` | `794ce97f976add7297fdc32addabafe9670c751a` (SignatureGate `main`, 40 tables). |
| `APPROVED_SG_APPSMITH_SHA256` | `ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370` (matches `SignatureGate/appsmith/EXPORT_PROVENANCE.json` at `32053d4fbe4f96bbe80383fec35b76c78e97af57`). |
| `WOO_VERSION` & `APPROVED_WOO_ZIP_SHA256` | Download `https://downloads.wordpress.org/plugin/woocommerce.${WOO_VERSION}.zip` (`9.8.5` or your reviewed pinned release) on your operator workstation before Stage 3, inspect the archive version header (`unzip -p woocommerce.${WOO_VERSION}.zip woocommerce/woocommerce.php \| head -n 30`), and record its exact 64-hex SHA-256 (`python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' woocommerce.${WOO_VERSION}.zip`). |
| `SG_TEST_ADMIN_EMAIL` | Synthetic test administrator email (e.g., `test3-admin@example.invalid`) used for SignatureGate Directory Manager and Appsmith CE initial admin. |
| `OPERATOR_NAME` | Your name/handle recorded in `browser-acceptance.json` after completing Stage 5. |
| `TEST3_PUBLIC_IPV4` & `CERTBOT_EMAIL` | Needed **only** if you execute optional Step 5.10 HTTPS publication (skip for SSH-tunnel-only development). Obtain `TEST3_PUBLIC_IPV4` from Linode Cloud Manager after Stage 2.1. |

## Scope, component status, and estimates

| Layer | Components | Clean Test3 status |
| --- | --- | --- |
| Required baseline infrastructure | Ubuntu 24.04 LTS, Docker Engine & Compose v2, Nginx, UFW, fail2ban, `python3-venv`, Appsmith (`v2.4.2`), PostgreSQL, NocoDB, n8n (`3.6.8`), ERPNext/HRMS/ESS + `rootedops_payroll` + `rootedops_commerce` (pinned `frappe/erpnext:version-16` digest, image-baked `/home/frappe/frappe-bench/assets` symlink, `webserver_host`/`webserver_port` configured for v16 Socket.IO), Documenso (`v2.20.0` + test P12), Listmonk, Tymeslot, Rallly (pinned `26927f47`), Mailpit SMTP sink | Locally functional with generated secrets |
| Required application schemas & C.6 commerce artifacts | MushroomProcess schema (`migration_manifest.py`, merged migrations 103–107), restricted roles (`066`/`074`, `mp_shipping_worker` kept `NOLOGIN`), synthetic recipe fixture & Appsmith export; SignatureGate schema (`db/schema.sql`, 40 tables), seeds, initial Directory Manager & provenance-checked Appsmith export; Dank & Rooted Psyche WordPress + pre-approved SHA-256 offline WooCommerce ZIP; C.6 `commerce-release` (ordered schema → stock identity → mandatory `066`/`074`/`104` role verification, grants, ERPNext/WP checks, `#322` `reboot_recovery` readback, Git-managed n8n catalog workflows imported inactive via `--sudo-docker`) | Installed and verified by a single `deploy-apply` run |
| Optional profiles & host services (disabled by default) | Authentik (`identity`), MailFlow (`mail`), LibreChat / LibreChat Kids (AI keys blank), Omnigent (`omnigent`), GitHub App credential broker (`#317`, synthetic fixture supported via `github_broker_recovery.py`; live install awaits PR `#328`) | `COMPOSE_PROFILES=""`; opt-in separately without blocking baseline |
| Intentionally unavailable external integrations | Google OAuth, Clover/payments, USPS shipping/postage, Google Drive/rclone board mounts (read-only local fixtures), external SMTP, AI provider keys, Dell inference tunnel, remote backups, production commerce timers, live GitHub App private key | Absent and disabled; never copy production credentials |
| Concurrent / deferred workstreams | GitHub App broker (PR `#328`), `#318` issue lifecycle (PR `#327`), MushroomProcess migration registry PR `#201` & admin settings PR `#205`, OrgWorks (`#181`), custom MailFlow images (`#180`), repeatable Omnigent rollout (`#300`/`#309`), dynamic catalog four-participant PR `#273` / `#326` | Separately managed; do not merge unfinished branches |

## Five-tier Test3 acceptance model

Distinguish clearly which acceptance tier each check belongs to:

1. **Tier 1 — Installer-only clean-host acceptance (no external credentials)**: Ubuntu 24.04 bootstrap (`linode_bootstrap.sh`), sealed `deploy-plan` / `deploy-apply` / `deploy-verify`, ERPNext v16 6-app build & `--force-recreate`, MushroomProcess (`7c854cd501`, migrations 103–107) & SignatureGate (`794ce97f`) schema + roles, WordPress/offline WooCommerce, inactive n8n workflows, Stage 5 local browser walkthrough, and `audit-credentials`.
2. **Tier 2 — Synthetic backup & restore acceptance (no external credentials)**: Local-only `backup-stack.sh` snapshot (`:local:$HOME/test3-backups`), `SHA256SUMS` + `recovery_bundle.py validate`, and synthetic GitHub App broker fixture (`github_broker_recovery.py prepare-synthetic`, `validate-backup`, `verify --after-restore --synthetic`, plus negative hygiene/secret-leak checks).
3. **Tier 3 — In-place upgrade acceptance**: Prior C.6 isolated upgrade evidence (`86a9f8b5` → `7de8ce3a`, migrations 103–105, existing C.5.2 `mp_stock_publisher` grant narrowing without credential rotation) remains valid for the C.6 core contract; advancing an existing database across newly merged migrations `106`–`107` (`7c854cd501`) and exercising `#322` commerce standing/reboot enrollment (`deploy_commerce_release_b.py enroll` / `standing` / `fence`) should be validated on the rebuilt Test3 target or dedicated synthetic upgrade fixture.
4. **Tier 4 — Interrupted installation & recovery acceptance**: Proven in deterministic + live Scenarios D/E (outer orchestrator stored-inner-plan & original dump retention across interruption, n8n import→republish resume, and two-phase `github_broker_recovery.py recover-interrupted-plan` separating local checkpoint recovery from fresh operator-authorized publication).
5. **Tier 5 — Separately authorized live-service qualification**: Live GitHub App broker 13-row qualification (once PR `#328` merges and a test App key is provisioned), live Clover/USPS/Google OAuth/external SMTP/remote Drive integrations — strictly outside the credential-free clean Test3 exercise.

**Capacity and duration estimates:**

- **Target Linode**: Ubuntu 24.04 LTS, 6 vCPU / 16 GiB RAM / 315 GiB disk (recommended >= 60 GiB free).
- **Measured isolated Test3 component timings**: Pinned ERPNext v16 custom image build `118s` cold / `2s` cached; 6-app `erpnext-bootstrap.sh` `170s`; coordinated MushroomProcess + SignatureGate + C.6 `commerce-release` (`postgres:16` + `n8n:3.6.8`) apply `< 25s`; pre-C.6 (`86a9f8b5`) → C.6 (`7de8ce3a`) upgrade with existing C.5.2 `mp_stock_publisher` + double interruption/resume `< 2 min`.
- **Unmeasured full bare-metal operator estimate**: ~55–90 minutes end-to-end (Stage 1 preservation ~10–15 min, Stage 2 reimage & SSH ~10 min, Stages 3–4 bootstrap + `deploy-plan` + `deploy-apply` ~15–25 min, Stages 5–6 local integration setup, browser walkthrough & acceptance ~20–35 min). Record every manual intervention during the actual rebuild so repeatable steps are moved into maintained tooling.

## Pre-reimage readiness checklist

- [ ] Production C.5.2 and C.6 acceptance complete and explicit operator authorization recorded for Test3 reimage.
- [ ] Maintenance window announced; no active worker or acceptance session requires current Test3.
- [ ] All active holds (`/home/rootedops/C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*` containers, `omnigent-test3`, `rootedops-full-test`, active systemd timers) signed off.
- [ ] Owner-aware host audit (`clean_install_apps.py audit-host`) completed with every dirty checkout, unpushed commit, linked worktree, and `.bundle` file individually preserved or attested.
- [ ] Off-host preservation verified by `clean_install_apps.py preserve-verify` (exact source SHA-256 match, bare-repo `git bundle verify` + `fetch`, Mac/Linux `SHA256SUMS`, and `preservation-receipt.json` `"ok": true`).
- [ ] Approved SSH public keys saved and verified (zero private keys, zero obsolete recovery keys).
- [ ] All operator-supplied values in the table above recorded and verified (exact 40-char SHAs and pre-approved WooCommerce ZIP SHA-256).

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
- **Commands in LISH as `root`** (note: do **not** add `rootedops` to the `docker` group):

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

- **Expected result**: `ROOTEDOPS_SSH_AND_SUDO_OK` prints and `id` shows `rootedops sudo` (not `docker`).
- **Stop condition**: Host fingerprint mismatch or `rootedops` sudo failure.
- **Safe continuation**: Keep LISH open, verify `/home/rootedops/.ssh/authorized_keys` (`0600`, `rootedops:rootedops`), and re-test.

---

## Stage 3 — Bootstrap host, commerce venv, and sealed deployment plan

Set these session variables once on the **new Test3 host as non-root `rootedops`** (`cd "$HOME"`), using the operator-supplied values recorded in the prerequisites table:

```bash
export APPROVED_ROOTEDOPS_SHA="REPLACE_WITH_APPROVED_40_CHAR_ROOTEDOPS_SHA"
export APPROVED_MP_SHA="7c854cd50177ccda9c37c2dcfcdd634282297893"
export APPROVED_SG_SHA="794ce97f976add7297fdc32addabafe9670c751a"
export APPROVED_SG_APPSMITH_SHA256="ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370"
export WOO_VERSION="9.8.5"
export APPROVED_WOO_ZIP_SHA256="REPLACE_WITH_PREAPPROVED_64_HEX_WOOCOMMERCE_ZIP_SHA256"
export SG_TEST_ADMIN_EMAIL="test3-admin@example.invalid"
export OPERATOR_NAME="REPLACE_WITH_YOUR_OPERATOR_NAME"
export DEPLOY_DIR="$HOME/RootedOps/.test-deployment"
```

### 3.1 Clone pinned repositories, bootstrap Ubuntu host, prepare `.commerce-venv`, and fetch WooCommerce artifact

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME`); `sudo` used only where required.
- **Command**:

```bash
# Non-root rootedops: clone pinned detached revisions
git clone https://github.com/RayzorDuff/RootedOps.git "$HOME/RootedOps"
git -C "$HOME/RootedOps" checkout --detach "$APPROVED_ROOTEDOPS_SHA"
git clone https://github.com/RayzorDuff/MushroomProcess.git "$HOME/MushroomProcess"
git -C "$HOME/MushroomProcess" checkout --detach "$APPROVED_MP_SHA"
git clone https://github.com/RayzorDuff/SignatureGate.git "$HOME/SignatureGate"
git -C "$HOME/SignatureGate" checkout --detach "$APPROVED_SG_SHA"

# Elevated host package & private config bootstrap
sudo bash "$HOME/RootedOps/linode_bootstrap.sh" "$DEPLOY_DIR" --hostname-suffix=-test3
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" validate "$DEPLOY_DIR"

# Non-root rootedops: create C.6 commerce virtualenv and fetch reviewed WooCommerce ZIP
python3 -m venv "$HOME/RootedOps/.commerce-venv"
"$HOME/RootedOps/.commerce-venv/bin/pip" install --quiet 'psycopg[binary]==3.3.6'

mkdir -p "$HOME/reviewed-artifacts"
chmod 700 "$HOME/reviewed-artifacts"
curl -fsSL -o "$HOME/reviewed-artifacts/woocommerce.${WOO_VERSION}.zip" \
  "https://downloads.wordpress.org/plugin/woocommerce.${WOO_VERSION}.zip"
```

- **Expected result**: Docker, Compose v2, Nginx, UFW, fail2ban, and `python3-venv` installed; `$DEPLOY_DIR` prepared (`0700`) with generated local secrets, internal networks, read-only Board fixtures, test Documenso P12, and pinned ERPNext v16 inputs; `validate` passes; `.commerce-venv` has `psycopg 3.3.6`.
- **Stop condition**: `validate` fails, `$DEPLOY_DIR` already exists, or `pip` cannot install `psycopg[binary]==3.3.6`.
- **Safe continuation**: Before any container or volume exists, run `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" regenerate "$DEPLOY_DIR" --hostname-suffix=-test3`.

### 3.2 Generate and review the sealed deployment plan (read-only preflight)

- **Where / As whom / Cwd**: New Test3 host as `rootedops` with `sudo` (`$HOME`).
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
  - `"auto_activate": false`, `"isolation_required": true`, `"external_credentials.policy": "absent-disabled"`, and the enumerated list of Stage 5 manual steps.
- **Stop condition**: Any preflight blocker (dirty checkout, WooCommerce SHA-256 mismatch, missing `.commerce-venv` `psycopg`, missing provenance, or unavailable required component).
- **Safe continuation**: Fix the reported preflight blocker and re-run `deploy-plan`; nothing on the host was mutated.

---

## Stage 4 — Apply, verify, and confirm container persistence

### 4.1 Apply the sealed plan (single coordinated command; safe to resume or repeat)

- **Where / As whom / Cwd**: New Test3 host as `rootedops` with `sudo` (`$HOME`).
- **Command**:

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-apply \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"
```

- **Expected result**:
  - `deploy-apply` acquires exclusive `target.lock`, re-verifies `plan_sha256`, repository commits, target identity, and sealed `runtime_binding` before every stage, and executes all 6 components in order:
    1. `core-compose`: provenance-checked `host_recovery.py start --resume`, builds pinned ERPNext v16 (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), starts all baseline services, and records `startup-receipt.json`.
    2. `mushroomprocess-db`: initializes MushroomProcess in `migration_manifest.py` order (157 tables, migrations 103–105 included), provisions restricted roles (`066`/`074`, `ROLE_PASSWORDS.sql`, never in argv), loads the synthetic example recipe, and verifies `"state": "initialized"`.
    3. `signaturegate-db`: initializes SignatureGate (`db/schema.sql`, 40 tables), loads terminology seeds, provisions Directory Manager (`$SG_TEST_ADMIN_EMAIL`), and verifies `"state": "initialized"`.
    4. `wordpress-woo`: initializes both WordPress sites idempotently, mounts the verified WooCommerce ZIP read-only into `dank-wordpress-cli` (`/run/rootedops-artifacts/woocommerce.zip:ro`), and verifies tracked MU plugins and disabled external commerce flags.
    5. `commerce-release` (C.6 `scripts/commerce_release.py --component-interface`): bound to outer `plan_sha256` and `commerce_profile_sha256`; generates missing internal tokens, verifies schema migrations, mandatory `066`/`074`/`104` role checks, ERPNext `rootedops_commerce`, and WordPress MU plugins; installs Git-managed RootedOps catalog n8n workflows (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) inactive (`active: false`); and proves `writer_state_determined: true` and `writers_enabled: false`.
    6. `appsmith-artifacts`: verifies canonical MushroomProcess and SignatureGate export digests, provenance (`ee26d584...`), and zero embedded secrets.
  - `deploy-verify` independently reads back all 6 stages and reports `"ok": true`, `"production_writers_enabled": false`, `"writer_state_determined": true`, and `"full_acceptance_complete": false` (until Stage 5 browser acceptance is completed and recorded).
  - Re-running `deploy-apply` immediately skips every verified stage (`skipped_verified`) with zero unintended changes.
- **Stop condition**: Non-zero exit, `stage_apply_failed`, `target_or_config_drift`, `revision_drift`, `writer_state_undetermined`, or `missing_required_internal`.
- **Safe continuation**: Inspect `$DEPLOY_DIR/deployment-state/stages/<component>.json` (and `$DEPLOY_DIR/startup-failure.json` if `core-compose` failed) without deleting volumes, fix the root cause, and re-run the exact same `deploy-apply` command.

### 4.2 Verify ERPNext v16 assets and container recreation persistence

- **Where / As whom / Cwd**: New Test3 host as `rootedops` with `sudo` (`$HOME`).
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

- **Expected result**: All 6 apps listed; `HTTP/1.1 200 OK` on `item_commerce.js` both before and after `--force-recreate` with zero runtime repair and zero anonymous asset volumes.
- **Stop condition**: Missing app, HTTP non-200, or anonymous volume created.
- **Safe continuation**: Inspect `erpnext-backend` and `erpnext-frontend` logs and verify the pinned `docker/erpnext-custom.Dockerfile` build.

---

## Stage 5 — Ordered local setup, integration provisioning, and browser acceptance

Execute these steps **in exact order**. Every step uses local generated credentials or freshly provisioned isolated Test3 identities — never copy production credentials, and leave all external provider integrations (Clover, USPS, Google OAuth, Google Drive, external SMTP, AI keys, production timers) disabled.

### 5.1 Discover private loopback ports and open SSH tunnels

- **Where / As whom**: First on **Test3** as `rootedops` (with `sudo`) to print exact loopback ports, then on your **operator workstation** to open the SSH tunnel.
- **Commands on Test3**:

```bash
core=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml")
dank=(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/dank-wordpress.yml")
echo "ERPNEXT_PORT=$("${core[@]}" port erpnext-frontend 8080 | awk -F: '{print $NF}')"
echo "APPSMITH_PORT=$("${core[@]}" port appsmith 80 | awk -F: '{print $NF}')"
echo "N8N_PORT=$("${core[@]}" port n8n 5678 | awk -F: '{print $NF}')"
echo "MAILPIT_PORT=$("${core[@]}" port mailpit 8025 | awk -F: '{print $NF}')"
echo "DANK_WP_PORT=$("${dank[@]}" port dank-wordpress 80 | awk -F: '{print $NF}')"
```

- **Command on operator workstation** (substitute the exact port numbers printed above if any differ from defaults):

```bash
export TEST3_HOST="appsmith-test3.dankmushrooms.net"
ssh -N \
  -L 18080:127.0.0.1:${ERPNEXT_PORT:-8080} \
  -L 18081:127.0.0.1:${DANK_WP_PORT:-8081} \
  -L 15678:127.0.0.1:${N8N_PORT:-5678} \
  -L 18082:127.0.0.1:${APPSMITH_PORT:-8082} \
  -L 18025:127.0.0.1:${MAILPIT_PORT:-8025} \
  "rootedops@${TEST3_HOST}"
```

- **Expected result**: Keep this terminal open; browser endpoints are now reachable locally at `http://127.0.0.1:18080` (ERPNext), `http://127.0.0.1:18081` (Dank WordPress/WooCommerce), `http://127.0.0.1:15678` (n8n), `http://127.0.0.1:18082` (Appsmith), and `http://127.0.0.1:18025` (Mailpit).
- **Stop condition**: Port lookup returns empty or SSH tunnel refuses bind.
- **Safe continuation**: Verify container health with `sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" status "$DEPLOY_DIR"` and choose unused local workstation ports if needed.

### 5.2 Complete ERPNext Setup Wizard (must precede ERPNext identity provisioning & Appsmith)

- **Where / As whom**: Test3 (non-root `rootedops`) to view the generated local admin password privately, then operator workstation browser.
- **Command on Test3**:

```bash
grep '^ERPNEXT_ADMIN_PASSWORD=' "$DEPLOY_DIR/.env"
```

- **Browser steps**:
  1. Open `http://127.0.0.1:18080` (with `Host: erp-test3.dankmushrooms.net` if your tunnel hits multi-site Nginx, or directly on the site default).
  2. Sign in as `Administrator` with `ERPNEXT_ADMIN_PASSWORD`.
  3. Complete the ERPNext Setup Wizard using **synthetic** organization details (for example: Company `Dank Test3 LLC`, Country `United States`, Currency `USD`, Timezone `America/Denver`, fiscal year current).
  4. Open **Item List → New Item** and confirm `item_commerce.js` loads with no console errors and the **Edit Commerce Content** / **Tax Classification** actions are available.
- **Expected result**: ERPNext desk loads cleanly with synthetic company defaults and `rootedops_commerce` client scripts active.
- **Stop condition**: Setup wizard fails or `rootedops_commerce` scripts missing.
- **Safe continuation**: Inspect `erpnext-backend` logs and re-verify Step 4.2 before continuing.

### 5.3 Complete isolated WordPress / WooCommerce setup & create local REST API key

- **Where / As whom**: Test3 (non-root `rootedops`) to read generated local WP admin login, then operator workstation browser, then Test3 to store ONLY local `shop-test3` API credentials in `$DEPLOY_DIR/.env`.
- **Command on Test3** (read generated local WP admin credentials created by Stage 4 `wordpress-woo`):

```bash
cat "$DEPLOY_DIR/wp-test-admins.env"
```

- **Browser steps**:
  1. Open `http://127.0.0.1:18081/wp-admin` and sign in with the `DANK_WP_ADMIN_USER` / `DANK_WP_ADMIN_PASSWORD` from `wp-test-admins.env`.
  2. Complete the minimal synthetic WooCommerce store setup (address in Colorado, USD). Keep **all** external payment gateways (Clover/Stripe/PayPal), live USPS/carrier plugins, and Jetpack **disabled**.
  3. Go to **WooCommerce → Settings → Advanced → REST API → Add key**, create a **Read/Write** key named `test3-local-catalog`, and copy the generated `ck_...` Consumer Key and `cs_...` Consumer Secret.
- **Command on Test3** (store the local isolated WooCommerce URL and Basic auth header in `$DEPLOY_DIR/.env` without putting secrets in shell history or argv):

```bash
python3 - "$DEPLOY_DIR/.env" <<'PY'
import base64, getpass, os, sys
from pathlib import Path
env_path = Path(sys.argv[1])
ck = getpass.getpass("Local shop-test3 Woo Consumer Key (ck_...): ").strip()
cs = getpass.getpass("Local shop-test3 Woo Consumer Secret (cs_...): ").strip()
assert ck.startswith("ck_") and cs.startswith("cs_"), "Invalid WooCommerce REST key format"
auth = "Basic " + base64.b64encode(f"{ck}:{cs}".encode()).decode()
lines = env_path.read_text().splitlines()
updates = {
    "COMMERCE_CATALOG_WOO_BASE_URL": "http://dank-wordpress:80",
    "COMMERCE_CATALOG_WOO_AUTHORIZATION": f'"{auth}"',
}
out, seen = [], set()
for line in lines:
    k = line.split("=", 1)[0] if "=" in line else ""
    if k in updates:
        out.append(f"{k}={updates[k]}")
        seen.add(k)
    else:
        out.append(line)
for k, v in updates.items():
    if k not in seen:
        out.append(f"{k}={v}")
tmp = env_path.with_suffix(".env.tmp")
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as h:
    h.write("\n".join(out) + "\n")
tmp.replace(env_path)
print("LOCAL_WOO_API_STORED_OK")
PY
```

- **Expected result**: `LOCAL_WOO_API_STORED_OK` prints; `$DEPLOY_DIR/.env` stays mode `0600` and targets only internal `http://dank-wordpress:80` (never production `dankmushrooms.net`).

### 5.4 Claim n8n local owner account

- **Where / As whom**: Operator workstation browser (`http://127.0.0.1:15678`).
- **Procedure**:
  1. Complete the local n8n owner registration screen using `$SG_TEST_ADMIN_EMAIL` and a freshly generated local password.
  2. Open **Workflows** and confirm the three imported RootedOps catalog workflows (`RoCatOutcomes001`, `RoCatRequests001`, `RoCatMetadata001`) are present and **inactive** (`active: false`).
- **Expected result**: Local n8n owner active; all 3 catalog workflows present and inactive.

### 5.5 Provision local ERPNext integration identities & isolated catalog endpoints

Never hand-create ERPNext integration users, roles, DocPerms, or API keys. Use the maintained provisioning and Release B tools strictly scoped to Test3 containers and `$DEPLOY_DIR/.env`:

- **Where / As whom / Cwd**: New Test3 host as `rootedops` with `sudo` (`$HOME/RootedOps`).
- **Commands**:

```bash
cd "$HOME/RootedOps"
ERP_SITE="erp-test3.dankmushrooms.net"
ERP_CONTAINER=$(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps -q erpnext-backend)
N8N_CONTAINER=$(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps -q n8n)
mkdir -p "$HOME/identity-receipts" && chmod 700 "$HOME/identity-receipts"

# 1. Provision least-privilege ERPNext catalog-metadata and catalog-requests identities
for prof in catalog-metadata catalog-requests; do
  id_args=(--profile "$prof" --user "${prof}@${ERP_SITE}" --site "$ERP_SITE" \
           --docker-container "$ERP_CONTAINER" --dotenv "$DEPLOY_DIR/.env")
  sudo python3 scripts/provision_erpnext_integration_user.py plan "${id_args[@]}"
  sudo python3 scripts/provision_erpnext_integration_user.py provision "${id_args[@]}" --receipt-dir "$HOME/identity-receipts"
  sudo python3 scripts/provision_erpnext_integration_user.py verify "${id_args[@]}"
done

# 2. Generate local catalog endpoint tokens and set private bridge URLs in $DEPLOY_DIR/.env
BRIDGE=$(sudo docker network inspect "$(sudo docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$N8N_CONTAINER" | awk '{print $1}')" --format '{{(index .IPAM.Config 0).Gateway}}')
N8N_NET=$(sudo docker network inspect "$(sudo docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$N8N_CONTAINER" | awk '{print $1}')" --format '{{(index .IPAM.Config 0).Subnet}}')
python3 - "$DEPLOY_DIR/.env" "$BRIDGE" <<'PY'
import os, secrets, sys
from pathlib import Path
env_path, bridge = Path(sys.argv[1]), sys.argv[2]
cur = dict(line.split("=", 1) for line in env_path.read_text().splitlines() if "=" in line and not line.startswith("#"))
updates = {
    "COMMERCE_CATALOG_REQUESTS_URL": f"http://{bridge}:8104",
    "COMMERCE_CATALOG_METADATA_URL": f"http://{bridge}:8105",
    "COMMERCE_CATALOG_REQUESTS_TOKEN": cur.get("COMMERCE_CATALOG_REQUESTS_TOKEN") or secrets.token_urlsafe(32),
    "COMMERCE_CATALOG_METADATA_TOKEN": cur.get("COMMERCE_CATALOG_METADATA_TOKEN") or secrets.token_urlsafe(32),
}
lines = env_path.read_text().splitlines()
out, seen = [], set()
for line in lines:
    k = line.split("=", 1)[0] if "=" in line else ""
    if k in updates:
        out.append(f"{k}={updates[k]}")
        seen.add(k)
    else:
        out.append(line)
for k, v in updates.items():
    if k not in seen:
        out.append(f"{k}={v}")
tmp = env_path.with_suffix(".env.tmp")
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as h:
    h.write("\n".join(out) + "\n")
tmp.replace(env_path)
print("LOCAL_CATALOG_TOKENS_READY_OK bridge=", bridge)
PY

# 3. Review UFW/bind plan, install ONLY catalog-metadata and catalog-requests, and enable with reviewed digests
sudo python3 scripts/deploy_commerce_release_b.py plan --in-place-upgrade --dotenv "$DEPLOY_DIR/.env" \
  --components catalog-metadata catalog-requests --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"
# Review and apply any firewall.commands printed by plan (admitting ONLY $N8N_NET to $BRIDGE:8104-8105), then:
sudo python3 scripts/deploy_commerce_release_b.py install --in-place-upgrade --dotenv "$DEPLOY_DIR/.env" \
  --components catalog-metadata catalog-requests --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"

for comp in catalog-metadata catalog-requests; do
  SHA=$(sudo python3 scripts/deploy_commerce_release_b.py catalog-status --component "$comp" | python3 -c 'import json,sys; print(json.load(sys.stdin)["projection_sha256"])')
  sudo python3 scripts/deploy_commerce_release_b.py enable-catalog --component "$comp" --confirm-projection-sha256 "$SHA"
done

# 4. Recreate n8n so it receives the 4 local COMMERCE_CATALOG_* variables
sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" up -d n8n
```

- **Expected result**: Both ERPNext identities pass `verify`, both isolated catalog sockets pass sandbox self-test + `/v1/health`, and `n8n` restarts with the local endpoint URLs/tokens. **Production stock, order, notification, carrier, and payment timers remain uninstalled and unauthorized.**
- **Stop condition**: Any `provision_erpnext_integration_user.py` permission error or `deploy_commerce_release_b.py plan` blocker.
- **Safe continuation**: Resolve reported blockers (e.g., add the scoped `ufw allow` rule for `$N8N_NET` only) and re-run `plan` → `install` → `enable-catalog`.

### 5.6 Safely publish local catalog workflows (isolated Test3 only)

- **Where / As whom / Cwd**: New Test3 host as `rootedops` with `sudo` (`$HOME/RootedOps`).
- **Command**:

```bash
N8N_CONTAINER=$(sudo docker compose --env-file "$DEPLOY_DIR/.env" -f "$DEPLOY_DIR/core.yml" ps -q n8n)
sudo python3 scripts/install_n8n_workflows.py --container "$N8N_CONTAINER" publish \
  --workflow-id RoCatOutcomes001 --workflow-id RoCatMetadata001
# Wait ~1 minute and confirm RoCatMetadata001 records a successful Item Group refresh in n8n Executions, then:
sudo python3 scripts/install_n8n_workflows.py --container "$N8N_CONTAINER" publish \
  --workflow-id RoCatRequests001
```

- **Expected result**: All three isolated local catalog workflows publish in dependency order (`RoCatOutcomes001` first) and execute against local `erp-test3` + `shop-test3` only. Notice that `production_writers_enabled` remains `false`; these workflows are strictly isolated local synthetic catalog workers.
- **Stop condition**: `publish` reports missing sub-workflow or n8n Executions show `disabled`/`failed`.
- **Safe continuation**: Check `sudo python3 scripts/deploy_commerce_release_b.py catalog-status --component catalog-metadata` and confirm `n8n` was recreated in Step 5.5.

### 5.7 Appsmith CE setup, datasource bindings, and double-import verification (`#159`)

- **Where / As whom**: Test3 (non-root `rootedops`) to print the sanitized datasource binding plan and read local generated DB passwords privately, then operator workstation browser (`http://127.0.0.1:18082`).
- **Commands on Test3**:

```bash
python3 "$HOME/RootedOps/scripts/clean_install_apps.py" appsmith-verify \
  --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" --sg-repo "$HOME/SignatureGate"
grep -E '^(MP_BRIDGE_DB_|MP_SHIPPING_OPERATOR_PASSWORD|MP_CATALOG_OPERATOR_PASSWORD|SIG_DB_)' "$DEPLOY_DIR/.env"
```

- **Datasource bindings to pre-provision in Appsmith CE** (from the output above — never production hosts or passwords):

| Datasource name | Type / Host | Database / URL | User / `.env` password key |
| --- | --- | --- | --- |
| `mushroomprocess-postgres` | PostgreSQL `mushroomprocess-bridge-postgres:5432` | `mushroomprocess_test` | `MP_BRIDGE_DB_USER` / `MP_BRIDGE_DB_PASSWORD` |
| `mushroomprocess-shipping` | PostgreSQL `mushroomprocess-bridge-postgres:5432` | `mushroomprocess_test` | `mp_shipping_operator` / `MP_SHIPPING_OPERATOR_PASSWORD` |
| `mushroomprocess-catalog` | PostgreSQL `mushroomprocess-bridge-postgres:5432` | `mushroomprocess_test` | `mp_catalog_operator` / `MP_CATALOG_OPERATOR_PASSWORD` |
| `mushroomprocess-commerce-n8n` | Authenticated API / REST | `http://n8n:5678` | Internal n8n webhook URL (no external creds) |
| `signaturegate-postgres` | PostgreSQL `signaturegate-postgres:5432` | `signaturegate` | `SIG_DB_USER` / `SIG_DB_PASSWORD` |

- **Browser steps**:
  1. Open `http://127.0.0.1:18082` and claim the initial Appsmith CE admin account using `$SG_TEST_ADMIN_EMAIL`.
  2. Pre-provision the four MushroomProcess datasources listed above, test each connection, and import `$HOME/MushroomProcess/appsmith/MushroomProcess.json`.
  3. **Repeat-import verification (`MushroomProcess` `#159`)**: import `MushroomProcess.json` a **second time** into the same application and verify zero duplicate datasources were created and all local bindings were preserved.
  4. Verify `Lots_qLots`, `Fulfillment_qFulfillmentStage`, and `Inventory - Commerce Mapping_qCatalogList` execute cleanly on the synthetic MushroomProcess data.
  5. Pre-provision `signaturegate-postgres`, import `$HOME/SignatureGate/appsmith/Rooted Psyche Membership Ops.json`, sign in as `$SG_TEST_ADMIN_EMAIL`, and verify authorized Directory Manager access and denied Donations Reviewer access.

### 5.8 Functional isolated commerce walkthrough (Product/Lot → ERP Tax Classification → Publish & Activate)

- **Where / As whom**: Operator workstation browser via the active Step 5.1 SSH tunnels.
- **Procedure**:
  1. **Product/Lot mapping**: In Appsmith `MushroomProcess` → **Inventory - Commerce Mapping**, confirm the Item Group dropdown is populated (refreshed by `RoCatMetadata001`). Create a synthetic Product/Lot mapping request for a test item (e.g., `TEST3-SKU-001`) and wait for `RoCatRequests001` to process it. Confirm an ERPNext `Item`, `Commercial Product Content`, `Item Price`, `Commerce Channel Mapping`, and an isolated **draft** product in `shop-test3` (`http://127.0.0.1:18081/wp-admin`) were created.
  2. **ERP-backed Tax Classification**: Open the synthetic Item in ERPNext (`http://127.0.0.1:18080`), open **Edit Commerce Content** to save synthetic published content, then open **Tax Classification** and record a synthetic tax classification review under your operator account (confirm recorded reviews display separately from a new review).
  3. **Publish & Activate Product**: Return to Appsmith **Inventory - Commerce Mapping**, submit **Publish & Activate Product** for `TEST3-SKU-001`, and verify that one operator submission verifies ERPNext content/price/tax classification, publishes and activates the product on isolated `shop-test3`, and reads back cleanly with zero editorial drift.
- **Expected result**: End-to-end synthetic Product/Lot → ERPNext Tax Classification → isolated WooCommerce Publish & Activate Product succeeds with zero external/production traffic.
- **Stop condition**: Request remains stuck in `failed` or references any production hostname.
- **Safe continuation**: Inspect the n8n execution log (`http://127.0.0.1:15678`) and `journalctl -u 'rootedops-catalog-*'` on Test3; fix the local binding and retry.

### 5.9 Fence local catalog workflows (optional quiet posture) & record verified browser acceptance

- **Where / As whom / Cwd**: New Test3 host as `rootedops` (`$HOME/RootedOps`).
- **Procedure**:
  1. **If returning Test3 to quiet pre-authorization posture** (recommended before Stage 6 backup validation and `deploy-verify`), fence the local catalog endpoints and unpublish the local workflows (proving in-flight n8n executions drained):

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-fence \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json" \
  --reason "Stage 5 isolated browser walkthrough complete; returning Test3 to quiet posture"
```

  2. **Record verified browser acceptance evidence** bound to the exact current repository revisions, host profile, and Appsmith export SHA-256 (note: `full_acceptance_complete` never becomes `true` from export hash alone):

```bash
sudo "$HOME/RootedOps/.commerce-venv/bin/python" "$HOME/RootedOps/scripts/commerce_release.py" \
  --repo "$HOME/RootedOps" \
  --mp-repo "$HOME/MushroomProcess" \
  --dotenv "$DEPLOY_DIR/.env" \
  --profile "$DEPLOY_DIR/deployment-state/commerce-profile.json" \
  --state-dir "$DEPLOY_DIR/deployment-state/commerce-release" \
  record-browser-acceptance \
  --operator "$OPERATOR_NAME" \
  --notes "Stage 5 Appsmith double-import, Product/Lot mapping, ERP Tax Classification, and isolated Publish & Activate Product verified"

sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-verify \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json"
```

- **Expected result**: `deploy-verify` returns `"ok": true`, `"writer_state_determined": true`, `"production_writers_enabled": false`, `"appsmith_browser_acceptance_required": false`, and `"full_acceptance_complete": true`.

### 5.10 Optional selected-service HTTPS publication

Skip this step for SSH-tunnel-only development. If public Test3 HTTPS hostnames are required:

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

### 6.1b Synthetic GitHub App broker recovery & negative hygiene validation (Tier 2, credential-free)

Validate the GitHub App credential broker (`#317`) and `#318` lifecycle recovery contract without any live GitHub App credentials or private keys:

- **Where / As whom / Cwd**: New Test3 host as non-root `rootedops` (`$HOME/RootedOps`).
- **Command**:

```bash
python3 scripts/github_broker_recovery.py inventory
python3 scripts/github_broker_recovery.py prepare-synthetic --output-dir "$HOME/test3-broker-synthetic"
python3 scripts/github_broker_recovery.py validate-backup "$HOME/test3-broker-synthetic/github-broker-backup.json"
python3 scripts/github_broker_recovery.py verify \
  --config "$HOME/test3-broker-synthetic/etc/github-broker/config.json" \
  --state-dir "$HOME/test3-broker-synthetic/state" \
  --run-dir "$HOME/test3-broker-synthetic/run" \
  --after-restore --synthetic
python3 scripts/github_broker_recovery.py recover-interrupted-plan \
  --task-id test3-synthetic-1 --workspace "$HOME/workspaces/rootedops-test" \
  --repository RayzorDuff/RootedOps --account ai-dank
rm -rf "$HOME/test3-broker-synthetic"
```

- **Expected result**: All commands return `"ok": true`; `prepare-synthetic` verifies an ephemeral RSA test key (`0600`), non-secret `github-broker-backup.json` with zero secret leaks and zero active assignments, and `--after-restore --synthetic` returns `"status": "verified"`. (Live GitHub App broker activation remains separately gated until PR `#328` merges and an approved test App key is provisioned.)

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

- **Expected result**: All baseline containers recover automatically across reboot, `deploy-verify` still passes with `production_writers_enabled: false` and `full_acceptance_complete: true`, external integrations remain inert, local backup snapshot is registered with run ownership, and authorized workers reconnect with strict host-key checking.

---

## In-place upgrade procedure

Use `--mode in-place-upgrade` to advance an existing RootedOps deployment (including pre-C.6 MushroomProcess `86a9f8b5` with an existing C.5.2 `mp_stock_publisher` login and broader grants → C.6 `7de8ce3a`) without rotating working credentials or auto-activating writers.

- **Where / As whom / Cwd**: Target host as `rootedops` with `sudo` (`$HOME`).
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
  - Executes C.6 commerce upgrade in strict order: (1) verified pre-migration `pg_dump -Fc` + `pg_restore --list` backup retained across interruptions, (2) schema migrations (`--skip-verify` after verifying each migration's read-only check SQL) with `migration_roles_unchecked=True`, (3) `stock_publisher_identity` (`provision_stock_publisher.py provision` narrowing old C.5.2 grants without rotating working credentials), and (4) mandatory final `mushroomprocess_role_verification` (`066_shipping_verify_roles.sql`, `074_catalog_verify_roles.sql`, and `104_stock_publisher_verify.sql`).
  - Interruptions between schema migration, stock identity reconciliation, and final role verification retain the original backup, stored plan, and `migration_roles_unchecked=True` so resuming the exact same plan never skips final role verification.
  - Records SHA-256 fingerprints of all existing `.env` credentials before `apply` and fails closed (`unexpected_credential_rotation`) if any existing credential changes.
  - Replaced n8n workflow rollback exports are written with `--backup-owner <runtime_user>` (`0600`) and `n8n_republish` state survives interruptions between import and republication.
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

- **Safeguards enforced**: Requires verified `SHA256SUMS` and `meta/recovery-inventory.json`; refuses empty-install `host_recovery.py start` when `RESTORE_STARTED` exists; verifies `writer_state_determined: true` and zero active production writers/unauthorized workflows; refuses production writer activation (`activation_denied_on_isolated_target`).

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

- **Immediate fencing / rollback** (stops timers and catalog sockets, unpublishes catalog n8n workflows, proves both systemd writer services AND in-flight n8n SQLite executions drained, clears volatile authorization markers, and fails closed on `drain_timeout` or `quiescence_uncertain`):

```bash
sudo python3 "$HOME/RootedOps/scripts/host_recovery.py" deploy-fence \
  "$DEPLOY_DIR/deployment-state/deployment-plan.json" \
  --reason "<operator-reason>"
```

---

## Sanitized isolated qualification transcripts

All isolated runtime tests below executed on `appsmith-test3.dankmushrooms.net` as ordinary non-Docker-group `rootedops` (`GROUPS=rootedops sudo`) against ephemeral containers (`postgres:16`, `n8nio/n8n:3.6.8`) with zero disturbance to held services (`C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*`, `omnigent-test3`, `rootedops-full-test`), using merged `MushroomProcess` `7de8ce3a` and `SignatureGate` `794ce97f`:

### Previously accepted component evidence (preserved)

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
CLEANUP_CHECK_PS=0
```

Preserved native ERPNext v16 qualification evidence: pinned custom image build (`118s` cold / `2s` cached), `mariadb:11.4` + `redis:7.2-alpine`, 6-app bootstrap (`170s`), 5 runtime containers running with `ANONYMOUS_VOLUMES=0`, HTTP `200` on `/api/method/ping`, `frappe-favicon.svg`, `item_commerce.js`, and `payroll_entry.js`, full destroy + recreate without runtime repair, and `backup/volume-tools.sh` validation of v16 `erpnext_sites.tgz`.

### Newly completed remediation evidence (Scenarios D & E)

```text
OPERATOR_USER=rootedops GROUPS=rootedops sudo
=== SCENARIO D: PRE-C.6 UPGRADE WITH EXISTING C.5.2 mp_stock_publisher & DOUBLE INTERRUPTION ===
D_PRE_C6_INIT= MP_INIT_OK tables=151
D_OLD_C52_DIRECT_SELECT_RECIPES= 2
D1_PLAN_OK= True pending= ['mushroomprocess_migrations', 'stock_publisher_identity', 'mushroomprocess_role_verification'] pending_first= 1
D2_AFTER_SCHEMA_INTERRUPTION dump_exists= True dump_mode= 0o600 unchecked= True
D2_REPRO_UNRECONCILED_VERIFY_RC= 3 matches_8005935894= True
D3_AFTER_IDENTITY_INTERRUPTION pending= ['mushroomprocess_role_verification'] unchecked= True
D4_RESUME_APPLY_OK= True steps_mp= {'mushroomprocess_migrations': 'current', 'stock_publisher_identity': 'current', 'mushroomprocess_role_verification': 'applied'} dump_retained_identical= True unchecked_after= False
D4_CREDENTIAL_PRESERVED= True
D4_REPEAT_NOOP= {'mushroomprocess_migrations': 'current', 'stock_publisher_identity': 'current', 'mushroomprocess_role_verification': 'current'}
D4_ALLOWED_RPC_OK= True type= dict
D4_DENIED_TABLE_SELECT= InsufficientPrivilege
D4_DENIED_PRIV_FUNCTION= InsufficientPrivilege
CLEANUP_CHECK_PS=0
CLEANUP_CHECK_TARGET=0

=== SCENARIO E: NON-DOCKER-GROUP n8n UPDATE, ROLLBACK OWNERSHIP, INTERRUPT->RESUME & LIVE DRAIN FENCE ===
E1_PLAN_OK= True import_unpublished= ['RoCatMetadata001'] publish_again= ['RoCatMetadata001']
E2_ROLLBACK_EXPORT owner= rootedops mode= 0o600 old_sha_preserved= True
E2_MID_INTERRUPT state= pending import_unpublished= [] publish_again= ['RoCatMetadata001']
E3_RESUME_OK= True published_after= ['RoCatOutcomes001', 'RoCatMetadata001'] n8n_republish_cleared= True
E4_UNAUTH_PUBLISHED_REFUSED status= unexpected_published_workflows ok= False
E4_AUTH_LOCAL_WF_OK= True prod_writers= False
E5_FENCE_INFLIGHT_TIMEOUT status= drain_timeout still_active= ['n8n:RoCatMetadata001:1:running']
E5_FENCE_DRAINED_OK= True n8n_fenced= True n8n_drained= True
SCENARIO_E_PASSED_100_PERCENT
CLEANUP_CHECK_PS=0
```

---

## Remaining limitations and operator authorization gate

The following items **genuinely require the authorized clean Test3 rebuild** and cannot be run on current Test3 while `/home/rootedops/C5-CATALOG-ACCEPTANCE-IN-USE.txt`, `c5-*`, `omnigent-test3`, and `rootedops-full-test` hold host ports, systemd timers, and ~7 GiB RAM:

1. **Actual bare-metal Ubuntu 24.04 reimage & `linode_bootstrap.sh` execution** (Stages 2–3.1).
2. **Full-stack simultaneous Compose startup + Stage 5 browser walkthrough** (ERPNext Setup Wizard, isolated WooCommerce REST key, n8n owner claim, local `catalog-metadata`/`catalog-requests` endpoint provisioning, Appsmith CE double-import `#159`, Product/Lot mapping → ERPNext Tax Classification → isolated `shop-test3` Publish & Activate Product, and `record-browser-acceptance`).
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
- Inspect in-flight n8n executions directly:
  `sudo python3 "$HOME/RootedOps/scripts/install_n8n_workflows.py" --container "$N8N_CONTAINER" executions --workflow-id RoCatOutcomes001 --workflow-id RoCatMetadata001 --workflow-id RoCatRequests001`
- Inspect Appsmith export provenance and local datasource binding plan:
  `python3 "$HOME/RootedOps/scripts/clean_install_apps.py" appsmith-verify --deployment "$DEPLOY_DIR" --mp-repo "$HOME/MushroomProcess" --sg-repo "$HOME/SignatureGate"`

---

## Post-installation acceptance checklist

- [ ] Ubuntu 24.04 LTS, UFW active, `rootedops` not in `docker` group, only approved SSH public keys installed, strict host-key checking verified.
- [ ] Sealed `deployment-plan.json`, `commerce-profile.json`, and `apply-receipt.json` recorded with `"auto_activated": false`; repeat `deploy-apply` skips all 6 verified stages cleanly (`skipped_verified`).
- [ ] ERPNext has all 6 apps installed (`frappe`, `erpnext`, `hrms`, `employee_self_service`, `rootedops_payroll`, `rootedops_commerce`), serves `item_commerce.js` via image-baked `/home/frappe/frappe-bench/assets` (zero anonymous volumes), and survives `--force-recreate` without manual repair.
- [ ] Stage 5 executed in order: SSH tunnels → ERPNext Setup Wizard → `shop-test3` WooCommerce local REST key → n8n owner claim → `provision_erpnext_integration_user.py` (`catalog-metadata` & `catalog-requests`) + isolated catalog endpoints → bounded local workflow publication → Appsmith CE double-import (`#159`) & SignatureGate probes → Product/Lot mapping → ERPNext Tax Classification → isolated Publish & Activate Product.
- [ ] `record-browser-acceptance` recorded and `deploy-verify` passes with `"writer_state_determined": true`, `"production_writers_enabled": false`, and `"full_acceptance_complete": true`.
- [ ] `audit-credentials` passes with zero external credentials and zero `/mnt/GoogleDrive-*` fallback directories.
- [ ] Local synthetic `backup-stack.sh` snapshot passes `SHA256SUMS` and `recovery_bundle.py validate`.
- [ ] Post-reboot `status` and `deploy-verify` pass and authorized workers connect with verified host keys.

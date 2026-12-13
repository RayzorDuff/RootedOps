# Commerce Release B — Consolidated Production Deployment and Operations

This runbook defines the repeatable, Git-managed installation, migration, policy approval, activation, verification, and rollback procedure for **Commerce Release B**, consolidating RootedOps PRs `#244`, `#247`, `#248`, `#249`, `#250`, `#253` (and preserving Release A `#254`) with MushroomProcess PRs `#157`, `#158` (and preserving Release A `#160`, `#161`, `#162`).

Installation, policy approval, activation, and production verification are strictly separated. Installing Release B leaves all financial, catalog publication, and carrier writers inactive until explicitly authorized by the operator.

## 1. Compatibility and Prerequisites

- **RootedOps**: consolidated `release/commerce-release-b` branch (includes `#254` Release A admission operator deployment docs/verifier).
- **MushroomProcess**: consolidated `release/commerce-release-b` branch (includes `#162` Release A Appsmith datasource bindings and fulfillment/shipping UI, plus forward migrations `080`–`083`).
- **Release A preservation**: never overwrite installed Appsmith datasource credentials, shipping controls, retry confirmation, print-daemon business-ID hydration, or n8n webhook routes.
- **No recurring commercial tax subscriptions**: Colorado destination tax uses the official Colorado GIS adapter (`integrations/commerce/co_ttr.py`) and reviewed ERP classifications (`rootedops_commerce.item_tax_review`).

## 2. Six-Stage Operator Deployment Procedure

All deployment, verification, activation, acceptance, and rollback stages run through `scripts/deploy_commerce_release_b.py` using the established private `/opt/rootedops/.env` (`0600`, never printed or rotated).

### Stage 1 — Preflight (Read-Only)

Verify installed runtime versions, source revisions, private operator network binding (`127.0.0.1` or private bridge only), backup timer fence syntax, standalone operator drop-ins, and Appsmith datasource manifest alignment:

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py preflight \
  --dotenv /opt/rootedops/.env \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /opt/mushroomprocess \
  --operator-bind 127.0.0.1 \
  --appsmith-manifest /opt/mushroomprocess/appsmith/datasources.json
```

### Stage 2 — Installation (Writers Inactive)

Run on the target host:

```bash
set -euo pipefail
# 1. Stage RootedOps systemd units and project role-scoped .env files into tmpfs (/run/rootedops)
#    Writers remain fenced because no /run/rootedops/*-authorized markers are created and no timers are enabled.
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py install \
  --dotenv /opt/rootedops/.env \
  --roles operator receiver checkout-tax catalog-tax catalog-participant worker
sudo systemctl daemon-reload

# 2. Build / update the persistent ERPNext rootedops_commerce application (no live posting activated)
#    Follow the Frappe app update step in docs/operations/commerce.md, then run ERP migrations:
#    bench --site <erp-site> migrate

# 3. Apply forward-only MushroomProcess PostgreSQL migrations (080 through 083)
#    Verify role grants afterward with schema/pgsql/operations/074_catalog_verify_roles.inc:
#    for m in 080_catalog_tax_readiness.sql 081_catalog_tax_commit.sql \
#             082_catalog_activation_upsert.sql 083_catalog_tax_revocation.sql; do
#      psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" -f "schema/pgsql/$m"
#    done

# 4. Preserve and verify Appsmith datasource bindings using MushroomProcess Release A gates
#    python3 scripts/check_appsmith_deployment.py --artifact appsmith/MushroomProcess.json --phase pre-import ...
```

### Legacy Configuration Migration

Upgrade an existing `review`-mode `/etc/rootedops/commerce-order.json` without losing existing cutoffs, identities, or mappings, while keeping `automation_enabled`, `automatic_capture`, and `publication_enabled` set to `false`:

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py migrate-config \
  /etc/rootedops/commerce-order.json \
  /etc/rootedops/commerce-order.json.release-b
```

Inspect the diff privately, then atomically replace `/etc/rootedops/commerce-order.json` (`0600`).

### Pre-Activation Verification (Redacted Readiness Report)

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py verify \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /opt/mushroomprocess
```

Confirm `"all_units_match": true` and `"writers_fenced": true` before proceeding to policy approval.

### Operational Acceptance and Systemd Credential Boundary

After explicit component activation, run non-destructive operational acceptance:

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py accept \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /opt/mushroomprocess
```

All `DynamicUser=yes` units (`rootedops-order-operator.service`, `rootedops-order-receiver.service`, `rootedops-order-admission.service`, `rootedops-checkout-tax.service`, `rootedops-catalog-tax.service`, `rootedops-catalog-participant@.service`) load private JSON configuration through systemd `LoadCredential=`. `integrations/commerce/private_config.py` verifies the root-owned, non-writable `/run/credentials/<unit>.service` chain before accepting systemd's `0440` credential mode while continuing to reject any group- or world-readable files outside systemd's credential directory.

Backups must include persistent `/etc/rootedops/commerce-order.json` and `/opt/rootedops/.env` (`0600`), and must **never** include volatile `/run/rootedops/*-authorized` markers or `/run/rootedops/*.env` projections.

## 3. Phase 2 — Policy Approval and Private TLS Participant Bindings

1. **Private Authenticated TLS Bindings**:
   - Bind each of the four private catalog participants (`erp`, `worker`, `woo`, `checkout`) on a distinct authenticated HTTPS origin using `rootedops-catalog-participant@<party>.service` (`tls_cert`, `tls_key`, optional `tls_client_ca`, and unique `authorization` token >= 40 chars).
   - Configure `tls_ca_file` (and optional mTLS `tls_client_cert` / `tls_client_key`) in `/run/rootedops/catalog-tax.json`.
   - Keep `mp_catalog_operator` read-only for tax status (`mp_catalog_tax_status`) and `mp_catalog_worker` scoped strictly to `mp_catalog_tax_worker(jsonb)`.
2. **Catalog Migration and Ecwid Retirement Gates**:
   - Do **not** retire Ecwid solely because Release B is installed.
   - Reconcile the existing 24-product cohort and all remaining WooCommerce/ERP/MP identities using reviewed source evidence (`scripts/commerce_catalog_audit.py` and `scripts/commerce_catalog_tax.py snapshot` + `preview`), never SKU-only assumptions.
   - Preserve single physical inventory pool ownership in MushroomProcess and prevent duplicate availability publication across channels.
   - Ecwid retirement requires: (a) complete identity reconciliation with zero ambiguous mappings, (b) verified four-party catalog readiness commit in MP (`mp_catalog_tax_commits`), (c) verified live Woo checkout-to-fulfillment acceptance on ordinary paid and zero-balance orders, and (d) explicit operator sign-off.
3. **Tax and Geographic Safeguards**:
   - Keep explicit human review for new jurisdictions, unsupported rates, Colorado home-rule remittance, freight taxability (see `#245`), retail delivery fees, economic nexus thresholds (see `#246`), and liability account mappings.
   - Never treat a `$0` checkout balance as proof that all sales or use-tax obligations are satisfied.
   - Keep geographic and regulated-product restrictions (`rootedops_commerce.geographic_eligibility`, `#251`) independent and fail-closed.

## 4. Phase 3 — Christmas Gift Batch Policy and Existing Order Transition

To admit eligible Christmas gift orders automatically after one reviewed batch setup without per-order shell commands:

1. Prepare a private reviewed batch manifest (`0600`) and render the gift-only worker and ERP settings with `scripts/commerce_gift_policy.py`:

```bash
python3 /opt/rootedops/scripts/commerce_gift_policy.py \
  /etc/rootedops/commerce-order.json \
  /etc/rootedops/christmas-gift-batch.json \
  /run/rootedops/gift-staged
```
2. Verify that personal owner distributions (`owner_distribution`) remain explicitly distinct from business promotional expenses (`promotional_expense`), preserving inventory valuation, equity treatment, and potential use-tax review records.
3. **Existing production order transition**:
   - Never replay, alter, or re-post already-processed Christmas orders.
   - Set the policy `valid_from` / `cutoff` strictly after already-handled orders (or record their existing submitted ERP Sales Invoice references in the durable receipt register before enabling the timer) so the worker skips already-fulfilled receipts idempotently and admits only eligible new orders.

## 5. Phase 4 — Gated Activation and Verification

Compute the reviewed configuration SHA-256 and activate one component at a time:

```bash
POLICY_SHA=$(sudo sha256sum /etc/rootedops/commerce-order.json | awk '{print $1}')

# 1. Read-only operator API (verify via scripts/check_commerce_operator.py)
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component operator --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-order-operator.service

# 2. Webhook receiver and checkout tax verifier
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component receiver --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-order-receiver.service

sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component checkout-tax --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-checkout-tax.service

# 3. Four private catalog participants + catalog reconciliation timer
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component catalog-participants --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
for p in erp worker woo checkout; do sudo systemctl start "rootedops-catalog-participant@${p}.service"; done

sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component catalog-tax --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-catalog-tax.timer

# 4. Order admission timer (only after operator API, receiver, tax and catalog readiness are verified)
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component admission --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-order-admission.timer
```

## 6. Rollback, Interrupted Rollout Recovery, and Restore Fencing

### Immediate Rollback (Fence All Writers)

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py rollback --component all
sudo systemctl stop rootedops-order-admission.timer rootedops-catalog-tax.timer
sudo systemctl stop rootedops-order-admission.service rootedops-catalog-tax.service
for p in erp worker woo checkout; do sudo systemctl stop "rootedops-catalog-participant@${p}.service"; done
sudo systemctl stop rootedops-checkout-tax.service rootedops-order-receiver.service rootedops-order-operator.service
```

Because all authorization markers live in volatile `/run/rootedops/` (tmpfs) and no systemd unit contains `WantedBy=`, a host reboot or backup restore cannot inadvertently activate payments, catalog publication, or carrier purchasing.

### Interrupted Catalog Policy Recovery

If a catalog rollout is interrupted mid-flight (cohort edited concurrently or a participant failed after staging):

```bash
sudo STATE_DIRECTORY=/var/lib/rootedops-catalog-tax \
  /opt/rootedops/.commerce-venv/bin/python -B /opt/rootedops/scripts/commerce_catalog_reconcile.py \
  /run/rootedops/catalog-tax.json --recover "$JOB_SHA256" --rollback
```

This clears un-activated staged locks, rolls back any activated participant to its retained `previous` policy digest, and records a revocation in MushroomProcess (`mp_catalog_tax_revocations`) while keeping immutable commit history intact.

## 7. Expected Ordinary Order Operator Workflow

1. Customer completes WooCommerce Blocks checkout with pre-payment tax verification (`rootedops-checkout-tax.service`).
2. WooCommerce delivers an authenticated webhook to `rootedops-order-receiver.service` into the durable PostgreSQL inbox.
3. `rootedops-order-admission.timer` reconciles tax and payment (or reviewed zero-balance / gift batch policy), posts ERPNext Sales Invoice (and Payment Entry for positive-balance orders), and confirms the MushroomProcess inventory reservation.
4. The operator opens MushroomProcess **Product Fulfillment** in Appsmith, sees the confirmed reservation and read-only admission status, assigns physical lots/products, prints the label, and hands off to the carrier—with zero per-order shell commands.
5. Orders with unreviewed destinations, unavailable tax providers, unapproved coupons, or geographic restrictions fail closed into review with the earliest unmet prerequisite shown in Appsmith.

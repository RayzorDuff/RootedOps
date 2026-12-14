# Commerce Release B — Consolidated Production Deployment and Operations

This runbook defines the repeatable, Git-managed installation, migration, policy approval, activation, verification, and rollback procedure for **Commerce Release B**, consolidating RootedOps PRs `#244`, `#247`, `#248`, `#249`, `#250`, `#253`, `#256`, `#258` (preserving Release A `#254`) with MushroomProcess PRs `#157`, `#158`, `#163`, `#164`, `#165` (preserving Release A `#160`, `#161`, `#162` and the December 13 production Appsmith JavaScript fixes).

Installation, policy approval, activation, and production verification are strictly separated. Installing Release B leaves all financial, catalog publication, customer notification, postage ledger, and carrier writers inactive until explicitly authorized by the operator.

## 1. Compatibility and Prerequisites

- **RootedOps**: consolidated `release/commerce-release-b` branch (PR `#256`, incorporating PR `#258` customer notifications and synced with `main`).
- **MushroomProcess**: consolidated `release/commerce-release-b` branch (PR `#163`, incorporating `pretty-json.mjs` `#164`, Appsmith reconciliation `#165`, production reactive dependency fixes, and forward migrations `080`–`086`).
- **Release A and December 13 shipment preservation**:
  - Never overwrite installed Appsmith datasource credentials, print-daemon business-ID hydration, or production n8n webhook routes.
  - Preserve the already-installed standalone `/opt/rootedops-order-operator` runtime and its narrow `LoadCredential=commerce-order.json:/etc/rootedops/commerce-order-operator.json` unit configuration.
  - Preserve all five already-prepared December 13 Christmas shipments (their ERP documents, postage purchase histories, confirmed labels, and pending pickup records). Never replay, reassign inventory, re-purchase postage, or generate retrospective customer emails for historical shipments.
- **No recurring commercial tax subscriptions**: Colorado destination tax uses the official Colorado GIS adapter (`integrations/commerce/co_ttr.py`) and reviewed ERP classifications (`rootedops_commerce.item_tax_review`).

## 1a. Existing host discovery and fresh-host prerequisites

Run the read-only host plan from the Git checkout as root, using the existing private dotenv (not a copy committed to Git):

```bash
sudo python3 "$HOME/RootedOps/scripts/deploy_commerce_release_b.py" plan \
  --dotenv "$HOME/RootedOps/.env" \
  --roles operator receiver checkout-tax catalog-tax catalog-participant worker postage notifications
```

A nonzero exit means installation is blocked; it is not permission to remove markers, stop services or fabricate configuration. The plan reports missing runtime, role requirements, active units, authorization marker names and an occupied receiver port without printing secrets. Existing standalone operator unit is preserved during installation; its effective configuration and upgraded runtime must be separately verified. An existing receiver on 8102 requires a reviewed maintenance cutover, not a second listener. Drain shipping and other writers before installation; preserve existing financial and shipment identities.

Production host discovery (December 14): Git checkouts under the service account home, standalone operator under /opt/rootedops-order-operator with private bridge binding, legacy receiver on loopback 8102, separate /opt/mushroomprocess shipping runtime. /opt/rootedops and its commerce venv were absent. Private source configuration resides in the existing RootedOps dotenv and legacy pilot configuration; do not assume the new /etc files already exist. Build a root-owned runtime from pinned Git source outside home (ProtectHome=yes), install dependencies, review and migrate private configuration without printing values, then rerun plan. Fresh hosts require the same runtime and configuration prerequisites and no restored volatile markers. This plan does not provision those dependencies or replace a full restore test.

### Legacy credential migration and runtime discovery

The existing host has a separate `/opt/mushroomprocess/.shipping-venv` and a standalone operator virtual environment. Resolve effective service paths and credential source paths from systemd rather than assuming the example runtime or configuration filenames. The legacy receiver is an unmanaged listener; do not kill a PID from stale discovery output.

Inventory existing dotenv **names only** and private legacy configuration schema before constructing role projections. Existing deployments may use `COMMERCE_INBOX_DSN`, `COMMERCE_WOO_SECRET`, `MP_SYNC_WOO_AUTHORIZATION`, and `CLOVER_MERCHANT_ID` / `CLOVER_ACCESS_TOKEN`, whereas the Release B projector expects role-specific live names. Do not blindly alias credentials: verify database identity, least privilege, merchant scope, authentication contract and environment first. Preserve previous webhook secret rotation behavior where applicable. Never source arbitrary dotenv as shell code, print values, copy a broad legacy credential set to a restricted service, or reuse historical gift-only policy as an ordinary admission policy.

Use the existing protected backup and restore mechanisms to retain approved persistent configuration and runtime reconstruction instructions; do not persist volatile authorization markers. A verified Appsmith export checksum is one backup artifact, not evidence of complete recovery.

Non-blocking operational enhancements discovered during acceptance belong in GitHub issues, not the deployment patch (e.g. RayzorDuff/MushroomProcess#166 for carrier tracking evidence). Deployment defects that prevent safe installation remain in this follow-up.

The example /opt repository paths below are runtime paths, not necessarily Git checkouts. Use the actual source checkout for script invocation and the existing private dotenv; never copy the entire dirty checkout or untracked files into a runtime. Existing standalone operator and active legacy receiver must not be disrupted until a reviewed cutover is ready.

## 2. Pre-Deployment Backups (Mandatory)

Before running any migration, service update, or Appsmith import on production:

1. **PostgreSQL (`mushroomprocess-bridge-postgres`)**: take a consistent `pg_dump -Fc` backup of the MushroomProcess database to the operator backup directory (`0600`).
2. **ERPNext / MariaDB**: run `bench --site <erp-site> backup --with-files`.
3. **Private host configuration**: snapshot `/etc/rootedops/commerce-order.json`, `/etc/rootedops/commerce-order-operator.json`, `/etc/rootedops/shipping-production.env`, and `/opt/rootedops/.env` (`0600`). Never include volatile `/run/rootedops/*-authorized` markers in backups.
4. **Appsmith application export**: export the currently running production MushroomProcess application JSON from Appsmith UI and verify its SHA-256 checksum locally before importing Release B.

## 3. Six-Stage Operator Deployment Procedure

Deployment, verification, activation, acceptance, and rollback helpers are provided by `scripts/deploy_commerce_release_b.py` using the established private `/opt/rootedops/.env` (`0600`, never printed or rotated).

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

Run on the target host after operator approval of the exact pinned commit SHAs for RootedOps and MushroomProcess:

```bash
set -euo pipefail

# 1. Stage RootedOps systemd units and project role-scoped .env files into tmpfs (/run/rootedops).
#    Writers remain fenced because no /run/rootedops/*-authorized markers are created and no timers are enabled.
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py install \
  --dotenv /opt/rootedops/.env \
  --roles operator receiver checkout-tax catalog-tax catalog-participant worker postage notifications
sudo systemctl daemon-reload

# 2. Update the persistent ERPNext rootedops_commerce application (no live posting activated).
#    Follow the Frappe app update step in docs/operations/commerce.md, then run ERP migrations:
#    bench --site <erp-site> migrate

# 3. Apply forward-only MushroomProcess PostgreSQL migrations (080 through 086) in exact order:
for m in \
  080_catalog_tax_readiness.sql \
  081_catalog_tax_commit.sql \
  082_catalog_activation_upsert.sql \
  083_catalog_tax_revocation.sql \
  084_shipping_unit_display_size.sql \
  085_production_shipping_policy.sql \
  086_production_carrier_pickup.sql; do
  psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" -f "/opt/mushroomprocess/schema/pgsql/$m"
done

# 4. Grant permanent shipping policy administration to the reviewed shipping scope admin role
#    and verify restricted shipping and catalog roles:
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -v carrier_scope_role="$MP_CARRIER_SCOPE_ROLE" \
  -f /opt/mushroomprocess/schema/pgsql/operations/085_shipping_carrier_policy_grants.sql
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -f /opt/mushroomprocess/schema/pgsql/operations/066_shipping_verify_roles.sql
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -f /opt/mushroomprocess/schema/pgsql/operations/074_catalog_verify_roles.sql

# 5. Update the n8n workflow "MushroomProcess - Woo Pack and Dispatch - PGSQL.json"
#    so Commerce list returns persisted strain and size fallbacks for assigned units.
```

### Stage 2b — Appsmith Publication and Post-Publish Reconciliation

The canonical Release B application artifact is `MushroomProcess/appsmith/MushroomProcess.json`. It embeds all seven reactive-safe JavaScript modules (`shipping_ops.js`, `shipping_carrier_ops.js`, `shipping_delivery_ops.js`, `shipping_print_queue.js`, `carrier_pickup.js`, `catalog_mapping.js`, `woo_fulfillment_ui.js`), sets page-driven queries to `MANUAL` execution with store-scoped snapshots, and includes all UI alignment and formatting fixes.

1. **Pre-import datasource check**:

```bash
python3 /opt/mushroomprocess/scripts/check_appsmith_deployment.py \
  --artifact /opt/mushroomprocess/appsmith/MushroomProcess.json \
  --phase pre-import
```

2. **Import and publish in Appsmith CE v2.4.2**:
   - Use Appsmith's workspace **Import** (update existing application / preserve datasource bindings) with the reviewed `MushroomProcess/appsmith/MushroomProcess.json`.
   - Confirm existing datasource credentials are intact without altering secrets, then click **Deploy**.
3. **Browser verification**:
   - Open **Fulfillment**, **Shipment Preparation**, **Carrier Pickup**, **Delivery and Completion**, **Print Queue**, and **Inventory - Commerce Mapping** in the browser.
   - Verify zero `Reactive dependency misuse` errors, accurate local order timestamps, distinct Billing customer / Shipping recipient labels, persisted package size display (`1 oz`), aligned Print Queue modal buttons, and compact attempt table columns.
4. **Post-publish reconciliation**:
   - Export the published application privately to `~/Downloads/MushroomProcess-Release-B/post-publish-production.json` (never commit raw exports) and run `node scripts/pretty-json.mjs` against the canonical baseline to verify zero unintended drift.
5. **Operator clipboard helpers (complete Git JS files, if manual verification/paste is ever needed)**:

```bash
# Run from the reviewed MushroomProcess checkout on Mac:
pbcopy < appsmith/shipping_ops.js            # Shipment Preparation -> ShippingOps
pbcopy < appsmith/shipping_carrier_ops.js    # Carrier Pickup -> ShippingOps
pbcopy < appsmith/shipping_delivery_ops.js   # Delivery and Completion -> ShippingOps
pbcopy < appsmith/shipping_print_queue.js    # Print Queue -> ShippingPrintQueue
pbcopy < appsmith/carrier_pickup.js          # Carrier Pickup -> CarrierPickup
pbcopy < appsmith/catalog_mapping.js         # Inventory - Commerce Mapping -> CatalogMapping
pbcopy < appsmith/woo_fulfillment_ui.js      # Fulfillment -> WooFulfillment
```

### Legacy Configuration Migration

Upgrade an existing `review`-mode `/etc/rootedops/commerce-order.json` without losing existing cutoffs, identities, or mappings, while keeping `automation_enabled`, `automatic_capture`, and `publication_enabled` set to `false`:

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py migrate-config \
  /etc/rootedops/commerce-order.json \
  /etc/rootedops/commerce-order.json.release-b
```

Inspect the diff privately, ensure the customer notification cutoff (`cutoff_iso`) is set strictly **after** the five December 13 Christmas shipments (e.g. `2026-12-14T00:00:00Z`), then atomically replace `/etc/rootedops/commerce-order.json` (`0600`).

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

All `DynamicUser=yes` units (`rootedops-order-operator.service`, `rootedops-order-receiver.service`, `rootedops-order-admission.service`, `rootedops-checkout-tax.service`, `rootedops-catalog-tax.service`, `rootedops-catalog-participant@.service`, `rootedops-postage-reconciliation.service`, `rootedops-commerce-notifications.service`) load private JSON configuration through systemd `LoadCredential=`. `integrations/commerce/private_config.py` verifies the root-owned, non-writable `/run/credentials/<unit>.service` chain before accepting systemd's `0440` credential mode while continuing to reject any group- or world-readable files outside systemd's credential directory.

## 4. Phase 2 — Policy Approval, Permanent Shipping Policy, and Pickup Probe

1. **Private Authenticated TLS Bindings**:
   - Bind each of the four private catalog participants (`erp`, `worker`, `woo`, `checkout`) on a distinct authenticated HTTPS origin using `rootedops-catalog-participant@<party>.service` (`tls_cert`, `tls_key`, optional `tls_client_ca`, and unique `authorization` token >= 40 chars).
   - Keep `mp_catalog_operator` read-only for tax status (`mp_catalog_tax_status`) and `mp_catalog_worker` scoped strictly to `mp_catalog_tax_worker(jsonb)`.
2. **Permanent Ordinary Production USPS Shipping Policy (Migration 085)**:
   - Replaces single-box shell arming (`078`) with server-side ordinary production authorization across all eligible prepared, confirmed `danks.store` shipments while retaining explicit per-quote approval, expiry/version checks, spend limits, administrative pause/drain, and restored-host fail-closed behavior.
   - Check status and enable ordinary production mode with explicit spend caps (example: `$50.00` per box, `$250.00` daily):

```bash
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh status
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh enable-ordinary \
  --site-key danks.store \
  --max-box-cents 5000 \
  --max-daily-cents 25000 \
  --reason "Release B permanent ordinary production shipping"
```

   - Administrative pause / resume / drain controls remain immediately available:

```bash
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh pause --reason "Temporary hold"
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh resume --reason "Resume shipping"
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh drain --reason "Emergency drain"
```

3. **USPS Carrier Pickup Production Eligibility Probe (Migration 086)**:
   - Before authorizing automated production carrier pickup scheduling, run the read-only eligibility check against the live production USPS credentials without scheduling any pickup:

```bash
sudo systemd-run --wait --collect -p DynamicUser=yes \
  -p LoadCredential=shipping.env:/etc/rootedops/shipping-production.env \
  /opt/mushroomprocess/.venv/bin/python -B /opt/mushroomprocess/integrations/shipping/worker.py \
  --environment production --check-pickup-eligibility
```

   - Only if the probe confirms USPS production address eligibility and available pickup dates, add `MP_SHIPPING_USPS_PICKUP_ENABLED=true` and `MP_SHIPPING_USPS_PICKUP_PRODUCTION_AUTHORIZED=true` to `/etc/rootedops/shipping-production.env`. If USPS rejects automated pickup for the origin address, manual website pickup scheduling and manual drop-off fallback remain fully operational in **Carrier Pickup**.
4. **Postage Accounting and Owner Distributions**:
   - In ERPNext `site_config.json` (`commerce_mp_postage`), configure:
     - `ordinary_business_enabled: true` for ordinary positive commercial orders with linked Sales Invoices (posts to approved Postage & Shipping Expense / USPS Postage Clearing accounts).
     - Explicit `owner_distribution` rules mapping personal owner-distribution orders to an **Equity / Owner Drawing** account (`root_type = Equity`, never an Expense account). Personal gifts are never automatically classified as promotional business expenses; unconfigured zero-balance shipments remain cleanly held for operator/accountant review.
5. **Catalog Migration and Ecwid Retirement Gates**:
   - Do **not** retire Ecwid solely because Release B is installed.
   - Ecwid retirement remains gated on: (a) complete identity reconciliation with zero ambiguous mappings, (b) verified four-party catalog readiness commit in MP (`mp_catalog_tax_commits`), (c) verified live Woo checkout-to-fulfillment acceptance on ordinary paid and zero-balance orders, and (d) explicit operator sign-off.

## 5. Phase 3 — Gated Activation and Verification

Compute the reviewed configuration SHA-256 and activate one component at a time:

```bash
POLICY_SHA=$(sudo sha256sum /etc/rootedops/commerce-order.json | awk '{print $1}')

# 1. Read-only operator API (preserve existing standalone runtime if already verified)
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

# 5. Permanent postage reconciliation timer (acknowledges actual production postage cost events into ERPNext)
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component postage --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-postage-reconciliation.timer

# 6. Customer milestone notification timer (verify cutoff_iso > 2026-12-13 first!)
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py activate \
  --component notifications --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-commerce-notifications.timer
```

## 6. Rollback, Interrupted Rollout Recovery, and Restore Fencing

### Immediate Rollback (Fence All Writers)

```bash
sudo python3 /opt/rootedops/scripts/deploy_commerce_release_b.py rollback --component all
sudo systemctl stop \
  rootedops-order-admission.timer rootedops-catalog-tax.timer \
  rootedops-postage-reconciliation.timer rootedops-commerce-notifications.timer
sudo systemctl stop \
  rootedops-order-admission.service rootedops-catalog-tax.service \
  rootedops-postage-reconciliation.service rootedops-commerce-notifications.service
for p in erp worker woo checkout; do sudo systemctl stop "rootedops-catalog-participant@${p}.service"; done
sudo systemctl stop rootedops-checkout-tax.service rootedops-order-receiver.service rootedops-order-operator.service
/opt/mushroomprocess/scripts/shipping_carrier_policy.sh pause --reason "Rollback hold"
```

Because all authorization markers live in volatile `/run/rootedops/` (tmpfs), no systemd unit contains `WantedBy=`, and `scripts/commerce_restore.py` sets `enabled=false, paused=true, pause_reason='Restored environment fenced'` while stripping live payment/postage/notification keys, a host reboot or backup restore cannot inadvertently charge customers, purchase postage, or send live customer emails.

### Interrupted Catalog Policy Recovery

If a catalog rollout is interrupted mid-flight:

```bash
sudo STATE_DIRECTORY=/var/lib/rootedops-catalog-tax \
  /opt/rootedops/.commerce-venv/bin/python -B /opt/rootedops/scripts/commerce_catalog_reconcile.py \
  /run/rootedops/catalog-tax.json --recover "$JOB_SHA256" --rollback
```

## 7. Operator Acceptance Procedure — Final Three Christmas Orders

After Release B is installed and activated, the operator personally places the final three live Christmas orders through WooCommerce Blocks checkout. **Zero terminal commands, zero per-box shell arming, zero manual JSON staging, and zero Appsmith JS edits should be required.**

### Pre-Order Readiness Check
1. Confirm `rootedops-order-admission.timer`, `dank-usps-label@production.timer`, `rootedops-postage-reconciliation.timer`, and `rootedops-commerce-notifications.timer` are active.
2. Confirm `/opt/mushroomprocess/scripts/shipping_carrier_policy.sh status` reports `policy_mode: "ordinary_production"`, `enabled: true`, `paused: false`.
3. Confirm the five earlier December 13 shipments remain untouched and generated **zero** retrospective customer emails.

### Order Acceptance Matrix

| Case | Checkout Configuration | Accounting & Admission Verification |
|---|---|---|
| **Case A** | **Paid merchandise + free shipping coupon** | Woo webhook admitted automatically; Clover capture reconciled for merchandise + applicable tax; ERPNext Sales Order, Sales Invoice, and Payment Entry match exact captured payment; zero customer shipping revenue distinguished from actual USPS postage cost event. |
| **Case B** | **Free merchandise coupon (100% discount) + paid shipping** | Woo webhook admitted automatically; original merchandise rates and full merchandise discount preserved; Clover capture reconciled strictly for positive shipping + applicable freight/tax; ERPNext Payment Entry matches actual paid shipping only; actual USPS postage compared against customer shipping revenue. |
| **Case C** | **Paid merchandise + paid shipping (ordinary commercial order)** | Full merchandise, shipping, destination tax, fees, and Clover capture reconciled cleanly into native ERPNext Sales Order, Sales Invoice, and Payment Entry; inventory reserved and confirmed automatically. |

### End-to-End UI Workflow Check (Repeat for Cases A, B, and C)
1. **Order Received**: Verify WooCommerce order confirmation email arrives with accurate payment/discount summary.
2. **Product Fulfillment** (Appsmith): Confirm order appears automatically with correct local timestamp, distinct **Billing customer** and **Shipping recipient**, and confirmed inventory reservation. Assign physical unit(s) (`1 oz` size displayed accurately) and confirm **"We are preparing your order"** email is sent once (not duplicated on second unit assignment).
3. **Shipment Preparation** (Appsmith): Create box, save dimensions/weight/address, click **Request USPS Quote** (no shell arming!), inspect returned live USPS Ground Advantage quote, and click **Approve Exact Quote**. Verify live postage purchases automatically and box moves to print-ready state.
4. **Print Queue** (Appsmith): Verify aligned modal buttons and compact columns; send label to JADENS 4×6 printer, inspect physical label, check physical inspection confirmation, and click **Confirm Printed Label**.
5. **Carrier Pickup** (Appsmith): Select all confirmed boxes together, schedule grouped USPS pickup (or record manual website confirmation if origin address uses manual fallback). Confirm **"Ready for shipment (pickup scheduled ...)"** email includes scheduled date, carrier, tracking number, and contents while explicitly noting carrier custody has not yet occurred, and verify order is **not** marked shipped.
6. **Postage Ledger Acknowledgment**: Verify `rootedops-postage-reconciliation.timer` posts the actual carrier cost event to ERPNext and transitions box ledger status from *Awaiting ledger acknowledgment* to **Acknowledged** (no duplicate postings).
7. **Carrier Handover & Delivery** (**Delivery and Completion**): Once USPS physically takes custody, record actual handover and verify **"Order #... has shipped via USPS"** email is sent. Record verified delivery only upon carrier delivery evidence and verify **"Order #... has been delivered"** email is sent.

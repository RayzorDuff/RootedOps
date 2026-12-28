# Commerce Release B — Consolidated Production Deployment and Operations

This runbook defines the repeatable, Git-managed installation, migration, policy approval, activation, verification, and rollback procedure for **Commerce Release B**, consolidating RootedOps PRs `#244`, `#247`, `#248`, `#249`, `#250`, `#253`, `#256`, `#258` (preserving Release A `#254`) with MushroomProcess PRs `#157`, `#158`, `#163`, `#164`, `#165` (preserving Release A `#160`, `#161`, `#162` and the December 13 production Appsmith JavaScript fixes).

Installation, policy approval, activation, and production verification are strictly separated. Installing Release B leaves all financial, catalog publication, customer notification, postage ledger, and carrier writers inactive until explicitly authorized by the operator.

## 1. Compatibility and Prerequisites

- **RootedOps**: consolidated `release/commerce-release-b` branch (PR `#256`, incorporating PR `#258` customer notifications and synced with `main`).
- **MushroomProcess**: consolidated `release/commerce-release-b` branch (PR `#163`, incorporating `pretty-json.mjs` `#164`, Appsmith reconciliation `#165`, production reactive dependency fixes, and forward migrations `080`–`086`).
- **Release A and December 13 shipment preservation**:
  - Never overwrite installed Appsmith datasource credentials, print-daemon business-ID hydration, or production n8n webhook routes.
  - Preserve the private operator service and its narrow `LoadCredential=commerce-order.json:/etc/rootedops/commerce-order-operator.json` configuration.
  - Preserve all five already-prepared December 13 Christmas shipments (their ERP documents, postage purchase histories, confirmed labels, and pending pickup records). Never replay, reassign inventory, re-purchase postage, or generate retrospective customer emails for historical shipments.
- **No recurring commercial tax subscriptions**: Colorado destination tax uses the official Colorado GIS adapter (`integrations/commerce/co_ttr.py`) and reviewed ERP classifications (`rootedops_commerce.item_tax_review`).

## 1a. Existing host discovery and fresh-host prerequisites

Run the read-only host plan from the Git checkout as root, using the existing private dotenv (not a copy committed to Git):

```bash
sudo python3 "$HOME/RootedOps/scripts/deploy_commerce_release_b.py" plan \
  --dotenv "$HOME/RootedOps/.env" \
  --roles operator receiver checkout-tax catalog-tax catalog-participant worker postage
```

A nonzero exit means installation is blocked; it is not permission to remove markers, stop services or fabricate configuration. The plan reports missing runtime, role requirements, active units, authorization marker names and an occupied receiver port without printing secrets. Existing standalone operator unit is preserved during installation; its effective configuration and upgraded runtime must be separately verified. An existing receiver on 8102 requires a reviewed maintenance cutover, not a second listener. Drain shipping and other writers before installation; preserve existing financial and shipment identities.

Production runs directly from `/home/dankmushrooms/RootedOps` and
`/home/dankmushrooms/mushroomprocess` as user and group `dankmushrooms`.
Each checkout supplies its own virtual environment. Treat
`/home/dankmushrooms/RootedOps/.env` as the persistent infrastructure
configuration. Run `systemctl show` to verify the effective configuration,
including drop-ins. Keep the legacy receiver on loopback port 8102, the operator
on its existing private bridge and the USPS service on its existing timer.

For Test3 or another recovery host, discover the actual Git checkouts and
execution user before installing units. Pass `--runtime-root` and
`--runtime-user` before the deployment subcommand when the RootedOps path or
execution identity differs. The plan is read-only. On an active host it flags
a listener or running writer that a full installation could affect. Stage only
the fenced components required for ordinary admission on this production host.

### Ordinary production activation on the existing host

1. Record both deployed Git revisions, the MP migration level and the effective
   service definitions. Retain a restricted ERP site configuration and database
   backup, MP database backup, the live inbox dump and the RootedOps dotenv.
   Verify archive readability and retain the exact gift policies and digests.
   Keep volatile authorization markers out of rollback archives.
2. Confirm the legacy inbox has all five `financial_*` columns defined in
   `integrations/commerce/inbox.sql`. With approval for the inbox schema update,
   use the dedicated inbox schema owner to apply that existing idempotent SQL
   with a bounded lock timeout. Use the same database as the legacy receiver.
   Verify the operator can read an existing status using its restricted
   credential and that the receiver and USPS worker are healthy. On December
   15 the restored-dump rehearsal and production application preserved the
   existing inbox and delivery records. The operator login needed SELECT on
   `financial_attempts` and `financial_next_attempt_at`. Authenticated GET
   then succeeded from the existing MushroomProcess Appsmith network. This check
   uses GET and makes no changes to any order.
3. Reconcile the reviewed Woo product mappings against ERP Item review state,
   Woo native tax IDs, MP stock pools and, for the dynamic catalog, the exact
   readiness commit. Reuse reviewed identities. Compile an effective-dated
   ordinary tax policy with the approved collection and no-collection
   jurisdictions, methods, merchandise classes, GIS authorities, liability
   accounts, freight and Retail Delivery Fee dispositions. Record the
   reviewed seller-funded coupon scope and evidence. A positive balance
   requires the matched live Clover merchant, approved amount ceiling and
   verified capture. A zero balance requires an approved treatment and must
   produce no Payment Entry. Keep newly introduced gifts or promotions that
   require an individual decision in the guided workflow.
4. Store the approved policy in ERPNext with its historical channel policy
   history. Store prior routine policy versions in `commerce_routine_order_history`, keyed by policy ID, so the ERP shipment route can verify their completed checkout receipts.
   Project a single reviewed generation into the checkout and admission
   runtime credentials under `/run/rootedops`. Check the exact digests, the
   store key `danks.store`, the public Woo origin and the ERP tenant identity.
   Set a reviewed prospective admission cutoff. Do not work or replay
   historical orders to validate this rollout.
5. Project the worker and checkout environment with
   `scripts/commerce_order_worker_env.py`. On the ERP origin host,
   `COMMERCE_ERP_LOCAL_TLS=1` directs only the canonical ERP HTTPS connection
   to local nginx with normal certificate and hostname verification. Use the
   existing integration credential. Verify the checkout service behind an
   authenticated private HTTPS ingress for `/calculate`, `/verify` and
   `/health`. Test a synthetic exact address with the authorized GIS API,
   and fail closed on unsupported geography, stale policy or provider outage.
6. Review the product and jurisdiction scope, runtime configuration hashes,
   backup verification and isolated acceptance results. After explicit
   authorization, start the checkout verifier with its reviewed credential,
   confirm the digest from Woo, enable Woo enforcement and then start the
   admission timer for the reviewed cutoff. If verification fails, fence
   admission and follow the paired Woo/ERP policy rollback in
   [Commerce operations](commerce.md). Leave the receiver and operator up.

#### Customer pickup and free local delivery

On the published Woo Checkout block, use **WooCommerce → Settings →
Shipping → Local Pickup**. Review the existing enabled zero-cost location
and its complete physical address. Preserve its location index when keeping
the same location. Select Pickup with an eligible physical cart and confirm
that Woo attaches its native pickup address to the shipping line. A
zone-method listing does not show Blocks pickup. Verify the buyer can also
choose the existing zero-cost delivery inside the approved drawn area,
calculated USPS shipping, and coupon-authorized free shipping.

Enroll the actual Blocks method instance and exact pickup address in the
reviewed `pickup` policy. Checkout compares the selected Woo shipping-line
address with the enabled location, and the verifier compares that origin
with the reviewed policy before payment. Test with a customer shipping
address in a different jurisdiction. Qualification of the pickup origin is
independent of the cart’s destination. For paid freight, retain evidence of
the real free buyer alternative and separate invoice charge. Cover each
applicable authority and both a paid basket and a fully discounted basket
with paid shipping. Keep unsupported home-rule routes outside payment.

#### Catalog and accounting administration

Start with the reviewed initial mappings in **Inventory - Commerce Mapping**.
Use the existing ERP Item tax-review and commercial identity forms and the
mapping lifecycle controls to add, link, enable, pause or disable a product.
Enable the dynamic catalog only after the four participants independently
observe the same policy and active mapping generation. Give the checkout
role `COMMERCE_CHECKOUT_CATALOG_RUNTIME` pointing to the checkout participant’s
generated private runtime file. The verifier reads each atomic generation on
the next request. Keep that file separate from the fixed enrollment
credential. Apply lifecycle changes through the established mapping and
readiness workflow, preserving prior commitments and reservations on disable.

Record the approved automatic Clover ceiling in ERP
`commerce_routine_order.max_order_total`. Accounting administrators can update
the reviewed policy value through the existing ERP site administration
procedure without deploying application code. A signed checkout above the
ceiling stays in the inbox as `above_automatic_admission_limit`. Verify the
existing Clover capture and record its authorized accounting disposition.
If the reviewed policy changes to cover the exact order, use the separately
authorized exact-receipt retry. The worker reruns preflight before creating
financial documents or inventory holds.

Record the Colorado Retail Delivery Fee basis and effective year with the
reviewed tax policy. Reconcile the preceding Colorado calendar year at each
annual close using selling records and posting or tender crosswalks. Count
historical storefront imports and matched tenders only once.

WooCommerce sends customer-facing commerce mail through the existing
WordPress mailer. Keep the separate RootedOps notification transport
inactive during this rollout.

## 2. Pre-Deployment Backups (Mandatory)

Before running any migration, service update, or Appsmith import on production:

1. **PostgreSQL (`mushroomprocess-bridge-postgres`)**: take a consistent `pg_dump -Fc` backup of the MushroomProcess database to the operator backup directory (`0600`).
2. **ERPNext / MariaDB**: run `bench --site <erp-site> backup --with-files`.
3. **Private host configuration**: snapshot `/etc/rootedops/commerce-order.json`, `/etc/rootedops/commerce-order-operator.json`, `/run/rootedops/mp-shipping.env`, and `/home/dankmushrooms/RootedOps/.env` (`0600`). Never include volatile `/run/rootedops/*-authorized` markers in backups.
4. **Appsmith application export**: export the currently running production MushroomProcess application JSON from Appsmith UI and verify its SHA-256 checksum locally before importing Release B.

## 3. Six-Stage Operator Deployment Procedure

Deployment, verification, activation, acceptance, and rollback helpers are provided by `scripts/deploy_commerce_release_b.py` using the established private `/home/dankmushrooms/RootedOps/.env` (`0600`, never printed or rotated).

### Stage 1 — Preflight (Read-Only)

Verify installed runtime versions, source revisions, private operator network binding (`127.0.0.1` or private bridge only), backup timer fence syntax, standalone operator drop-ins, and Appsmith datasource manifest alignment:

```bash
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py preflight \
  --dotenv /home/dankmushrooms/RootedOps/.env \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /home/dankmushrooms/mushroomprocess \
  --operator-bind 127.0.0.1 \
  --appsmith-manifest /home/dankmushrooms/mushroomprocess/appsmith/datasources.json
```

### Stage 2 — Installation (Writers Inactive)

Run on the target host after operator approval of the exact pinned commit SHAs for RootedOps and MushroomProcess:

```bash
set -euo pipefail

# 1. Stage RootedOps systemd units and project role-scoped .env files into tmpfs (/run/rootedops).
#    Writers remain fenced because no /run/rootedops/*-authorized markers are created and no timers are enabled.
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py install \
  --dotenv /home/dankmushrooms/RootedOps/.env \
  --inbox-config "$REVIEWED_RECEIVER_CONFIG" \
  --roles operator receiver checkout-tax catalog-tax catalog-participant worker postage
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
  psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" -f "/home/dankmushrooms/mushroomprocess/schema/pgsql/$m"
done

# 4. Grant permanent shipping policy administration to the reviewed shipping scope admin role
#    and verify restricted shipping and catalog roles:
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -v carrier_scope_role="$MP_CARRIER_SCOPE_ROLE" \
  -f /home/dankmushrooms/mushroomprocess/schema/pgsql/operations/085_shipping_carrier_policy_grants.sql
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -f /home/dankmushrooms/mushroomprocess/schema/pgsql/operations/066_shipping_verify_roles.sql
psql -X -v ON_ERROR_STOP=1 "$MP_MIGRATION_DSN" \
  -f /home/dankmushrooms/mushroomprocess/schema/pgsql/operations/074_catalog_verify_roles.sql

# 5. Update the n8n workflow "MushroomProcess - Woo Pack and Dispatch - PGSQL.json"
#    so Commerce list returns persisted strain and size fallbacks for assigned units.
```

### Stage 2b — Appsmith Publication and Post-Publish Reconciliation

The canonical Release B application artifact is `MushroomProcess/appsmith/MushroomProcess.json`. It embeds all seven reactive-safe JavaScript modules (`shipping_ops.js`, `shipping_carrier_ops.js`, `shipping_delivery_ops.js`, `shipping_print_queue.js`, `carrier_pickup.js`, `catalog_mapping.js`, `woo_fulfillment_ui.js`), sets page-driven queries to `MANUAL` execution with store-scoped snapshots, and includes all UI alignment and formatting fixes.

1. **Pre-import datasource check**:

```bash
python3 /home/dankmushrooms/mushroomprocess/scripts/check_appsmith_deployment.py \
  --artifact /home/dankmushrooms/mushroomprocess/appsmith/MushroomProcess.json \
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
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py migrate-config \
  /etc/rootedops/commerce-order.json \
  /etc/rootedops/commerce-order.json.release-b
```

Inspect the diff privately, ensure the customer notification cutoff (`cutoff_iso`) is set strictly **after** the five December 13 Christmas shipments (e.g. `2026-12-14T00:00:00Z`), then atomically replace `/etc/rootedops/commerce-order.json` (`0600`).

### Pre-Activation Verification (Redacted Readiness Report)

```bash
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py verify \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /home/dankmushrooms/mushroomprocess
```

On an existing host, verify the admission and checkout units and their drop-ins separately. Existing operator and USPS authorization markers remain valid. Confirm the admission and checkout markers are absent before policy approval.

### Operational Acceptance and Systemd Credential Boundary

After explicit component activation, run non-destructive operational acceptance:

```bash
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py accept \
  --config /etc/rootedops/commerce-order.json \
  --mp-repo /home/dankmushrooms/mushroomprocess
```

The commerce units (`rootedops-order-operator.service`, `rootedops-order-receiver.service`, `rootedops-order-admission.service`, `rootedops-checkout-tax.service`, `rootedops-catalog-tax.service`, `rootedops-catalog-participant@.service`, `rootedops-postage-reconciliation.service`, `rootedops-commerce-notifications.service`) load private JSON configuration through systemd `LoadCredential=`. `integrations/commerce/private_config.py` verifies the root-owned, non-writable `/run/credentials/<unit>.service` chain before accepting systemd's `0440` credential mode while continuing to reject any group- or world-readable files outside systemd's credential directory.

## 4. Phase 2 — Policy Approval, Permanent Shipping Policy, and Pickup Probe

1. **Private Authenticated TLS Bindings**:
   - Bind each of the four private catalog participants (`erp`, `worker`, `woo`, `checkout`) on a distinct authenticated HTTPS origin using `rootedops-catalog-participant@<party>.service` (`tls_cert`, `tls_key`, optional `tls_client_ca`, and unique `authorization` token >= 40 chars).
   - Keep `mp_catalog_operator` read-only for tax status (`mp_catalog_tax_status`) and `mp_catalog_worker` scoped strictly to `mp_catalog_tax_worker(jsonb)`.
2. **Permanent Ordinary Production USPS Shipping Policy (Migration 085)**:
   - Replaces single-box shell arming (`078`) with server-side ordinary production authorization across all eligible prepared, confirmed `danks.store` shipments while retaining explicit per-quote approval, expiry/version checks, spend limits, administrative pause/drain, and restored-host fail-closed behavior.
   - Check status and enable ordinary production mode with explicit spend caps (example: `$50.00` per box, `$250.00` daily):

```bash
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh status
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh enable-ordinary \
  --site-key danks.store \
  --max-box-cents 5000 \
  --max-daily-cents 25000 \
  --reason "Release B permanent ordinary production shipping"
```

   - Administrative pause / resume / drain controls remain immediately available:

```bash
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh pause --reason "Temporary hold"
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh resume --reason "Resume shipping"
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh drain --reason "Emergency drain"
```

3. **USPS Carrier Pickup Production Eligibility Probe (Migration 086) and USPS Tracking Poller (Migration 089)**:
   - Before authorizing automated production carrier pickup scheduling, run the read-only eligibility check from the canonical production checkout without requiring live pickup scheduling flags or DB writes:

```bash
sudo systemd-run --wait --collect -p User=dankmushrooms -p Group=dankmushrooms \
  -p ProtectSystem=strict -p ProtectHome=tmpfs \
  -p BindReadOnlyPaths=/home/dankmushrooms/mushroomprocess/integrations/shipping \
  -p BindReadOnlyPaths=/home/dankmushrooms/mushroomprocess/.shipping-venv \
  -p LoadCredential=shipping.env:/run/rootedops/mp-shipping.env \
  /home/dankmushrooms/mushroomprocess/.shipping-venv/bin/python -B \
  /home/dankmushrooms/mushroomprocess/integrations/shipping/worker.py \
  --environment production --env-file /run/credentials/shipping.env --check-pickup-eligibility
```

   - Only if the probe confirms USPS production address eligibility and available pickup dates, add `MP_SHIPPING_USPS_PICKUP_ENABLED=true` and `MP_SHIPPING_USPS_PICKUP_PRODUCTION_AUTHORIZED=true` to `/home/dankmushrooms/RootedOps/.env` and re-project `/run/rootedops/mp-shipping.env`. If USPS rejects automated pickup for the origin address, manual website pickup scheduling and manual drop-off fallback remain fully operational in **Carrier Pickup**.
   - **Automated USPS Tracking (`dank-usps-tracking@production.timer`)** operates independently of postage purchase authority (`MP_SHIPPING_USPS_ENABLED` and `mp_shipping_carrier_config.paused` do not block tracking). Historical custody reconciliation (e.g., pre-tracking shipments) requires explicit `--tracking-orders <ids> --historical-reconciliation --suppress-woo-sync` authorization and preserves all existing manual operator handover evidence.
4. **Postage Accounting and Owner Distributions**:
   - Production MushroomProcess PostgreSQL database identity is **`mushroomprocess_bridge`** (`--production-database mushroomprocess_bridge`). Apply `config/commerce-postage-grants.sql` so the restricted accounting role holds `SELECT(id,provider,site_key,external_order_id,carrier_environment,last_error,created_at)` on `public.mp_shipping_boxes`.
   - In ERPNext `site_config.json` (`commerce_mp_postage`), configure:
     - `company`: `Dank Mushrooms, LLC`, `expense_account`: `Postage & Shipping Expense - DML`, `funding_account`: `USPS Postage Clearing - DML`, `cost_center`: `Dank Mushrooms Website - DML`, `auto_submit: false`.
     - `ordinary_business_enabled: true` for ordinary positive commercial orders with linked Sales Invoices.
     - Explicit `owner_distribution` rules mapping personal owner-distribution orders to an **Equity / Owner Drawing** account (`root_type = Equity`, never an Expense account). Personal gifts are never automatically classified as promotional business expenses; unconfigured zero-balance shipments remain cleanly held (`accounting_review_required`) for operator/accountant review without infinite retry loops.
5. **Customer Fulfillment Notifications (`config/commerce-notifications.example.json`)**:
   - **WooCommerce owns customer-facing emails and mail transport**: RootedOps (`integrations/commerce/shipment_notifications.py`) does **not** run an independent SMTP mailer or require separate SMTP credentials/mailboxes. It synchronizes validated MushroomProcess fulfillment events to WooCommerce via authenticated server-side REST requests (`POST /wp-json/rootedops/v1/orders/{id}/fulfillment-events` and `GET` reconciliation) using a dedicated WordPress Application Password stored in `COMMERCE_WOO_FULFILLMENT_AUTHORIZATION` (projected to `/run/rootedops/commerce-notifications.env` as `WOO_AUTHORIZATION`; distinct from WooCommerce `wc/v3` consumer-key `WOO_AUTHORIZATION`).
   - `wordpress/dank-mu-plugins/rootedops-fulfillment.php` registers native WooCommerce `WC_Email` milestone classes (`Order preparing`, `Shipment ready & tracking`, `Carrier handover / shipped`, `Shipment delivered` and the pickup and local delivery steps) that reuse WooCommerce's existing customer identity, templates, branding, and configured WordPress mailer while leaving normal WooCommerce order emails (`customer_processing_order`, `customer_completed_order`, etc.) intact.
   - Provision `/etc/rootedops/commerce-notifications.json` (`0600`) with `cutoff_iso` strictly **after** historical pre-activation orders (both `order_created_at` and milestone timestamps are enforced on both RootedOps and WooCommerce sides so historical orders never email when handover is reconciled later). `send_delivered_email` and `send_collected_email` turn the emails after delivery and pickup on. See [Emails to customers](commerce.md#emails-to-customers).
6. **Catalog Migration and Ecwid Retirement Gates**:
   - Do **not** retire Ecwid solely because Release B is installed.
   - Ecwid retirement remains gated on: (a) complete identity reconciliation with zero ambiguous mappings, (b) verified four-party catalog readiness commit in MP (`mp_catalog_tax_commits`), (c) verified live Woo checkout-to-fulfillment acceptance on ordinary paid and zero-balance orders, and (d) explicit operator sign-off.

## 5. Phase 3 — Gated Activation and Verification

Compute the reviewed configuration SHA-256 and activate one component at a time:

```bash
POLICY_SHA=$(sudo sha256sum /etc/rootedops/commerce-order.json | awk '{print $1}')
CHECKOUT_CONFIG_SHA=$(sudo sha256sum /run/rootedops/commerce-checkout-tax.json | awk '{print $1}')
ADMISSION_CONFIG_SHA=$(sudo sha256sum /run/rootedops/commerce-order.json | awk '{print $1}')

# 1. Read-only operator API (preserve existing standalone runtime if already verified)
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component operator --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-order-operator.service

# 2. Webhook receiver and checkout tax verifier
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component receiver --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-order-receiver.service

sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component checkout-tax --config /run/rootedops/commerce-checkout-tax.json \
  --confirm-policy-sha256 "$CHECKOUT_CONFIG_SHA"
sudo systemctl start rootedops-checkout-tax.service

# 3. Four private catalog participants + catalog reconciliation timer
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component catalog-participants --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
for p in erp worker woo checkout; do sudo systemctl start "rootedops-catalog-participant@${p}.service"; done

sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component catalog-tax --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-catalog-tax.timer

# 4. Order admission timer (only after operator API, receiver, tax and catalog readiness are verified)
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component admission --config /run/rootedops/commerce-order.json \
  --confirm-policy-sha256 "$ADMISSION_CONFIG_SHA"
sudo systemctl start rootedops-order-admission.timer

# 5. Permanent postage reconciliation timer (acknowledges actual production postage cost events into ERPNext)
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py activate \
  --component postage --config /etc/rootedops/commerce-order.json --confirm-policy-sha256 "$POLICY_SHA"
sudo systemctl start rootedops-postage-reconciliation.timer

# Customer milestone email uses the WooCommerce notification path.
```

Then [enroll the host once](commerce.md#enroll-a-host-once), so that an ordinary reboot
restores these components without another activation:

```bash
sudo python3 scripts/deploy_commerce_release_b.py enroll
sudo python3 scripts/deploy_commerce_release_b.py enroll --confirm-enrollment-sha256 "$REVIEWED_ENROLLMENT_SHA"
```

The unattended defaults for shipments, stock, zero-balance completion and quiet shops are described in [Ordinary operating policy](commerce.md#ordinary-operating-policy).

## 6. Rollback, Interrupted Rollout Recovery, and Restore Fencing

### Immediate Rollback (Fence All Writers)

```bash
sudo python3 /home/dankmushrooms/RootedOps/scripts/deploy_commerce_release_b.py rollback --component all
sudo systemctl stop \
  rootedops-order-admission.timer rootedops-catalog-tax.timer \
  rootedops-postage-reconciliation.timer rootedops-commerce-notifications.timer \
  rootedops-stock-publisher.timer rootedops-woo-scheduler.timer
sudo systemctl stop \
  rootedops-order-admission.service rootedops-catalog-tax.service \
  rootedops-postage-reconciliation.service rootedops-commerce-notifications.service \
  rootedops-stock-publisher.service rootedops-woo-scheduler.service
for p in erp worker woo checkout; do sudo systemctl stop "rootedops-catalog-participant@${p}.service"; done
sudo systemctl stop rootedops-checkout-tax.service rootedops-order-receiver.service rootedops-order-operator.service
/home/dankmushrooms/mushroomprocess/scripts/shipping_carrier_policy.sh pause --reason "Rollback hold"
```

`rollback` also removes the standing authorization, so a reboot does not bring the components back. To pause one component for a while, use [`hold`](commerce.md#pause-continue-and-revoke) instead. The USPS workers have their own authorization: use `hold` or `rollback` with `usps-label` and `usps-tracking`.

No commerce worker unit contains `WantedBy=`. After a boot, only `rootedops-commerce-resume.service` starts workers, and only those that this enrolled host was authorized to run. A restore fences the host first, and `scripts/commerce_restore.py` sets `enabled=false, paused=true, pause_reason='Restored environment fenced'` while stripping live payment/postage/notification keys, a backup restore cannot inadvertently charge customers, purchase postage, or send live customer emails.

### Restore an existing order inbox

After the protected inbox dump is restored and before application writers are
released, run the same fenced `install` path with the receiver or worker role
and the restored receiver configuration. This applies the checked-in schema
automatically to the exact dedicated inbox. Supply `--inbox-operator-env`
with the restricted status projection if the restored database already has
that status login. The upgrade grants only the two status columns, and the
restore still requires separate checkout and admission authorization.

### Interrupted Catalog Policy Recovery

If a catalog rollout is interrupted mid-flight:

```bash
sudo STATE_DIRECTORY=/var/lib/rootedops-catalog-tax \
  /home/dankmushrooms/RootedOps/.commerce-venv/bin/python -B /home/dankmushrooms/RootedOps/scripts/commerce_catalog_reconcile.py \
  /run/rootedops/catalog-tax.json --recover "$JOB_SHA256" --rollback
```

## 7. Owner acceptance for ordinary orders

After authorization and activation, the owner places three new orders on the
public storefront. Use the same reviewed cohort and an eligible shipping
destination for all three. Record references in the private acceptance log.

| Order | Checkout | Verify in ERPNext |
|---|---|---|
| A | Paid merchandise and authorized free shipping | Shipping charge is zero. The submitted Sales Order, Sales Invoice and Payment Entry reconcile to the actual Clover capture and reviewed tax. |
| B | Seller-funded 100% merchandise coupon and paid shipping | Merchandise subtotal and discount are retained. The positive total reflects paid freight and any applicable tax. The Payment Entry matches the actual Clover capture. |
| C | Paid merchandise and paid shipping | Merchandise, freight and taxes reconcile to the submitted Sales Order, Sales Invoice and the verified Clover Payment Entry. |

For each order, open **Product Fulfillment** and confirm the authenticated Woo
order appears with its confirmed reservation and is ready for physical
assignment. Verify repeat delivery and retries leave a single financial
document set and a single reservation. Use isolated fixtures for cancellation,
partial fulfillment, preserved reservations and zero-balance accounting. During
ordinary acceptance, stop at readiness for physical assignment. Use the
independently authorized shipping procedures for any subsequent label,
pickup or notification work.

## 8. Install or upgrade

Run as the deployment user from the canonical checkouts. Never run `git clean` on
production and never create copies under `/opt`.

```bash
cd /home/dankmushrooms/RootedOps
# Where the scoped stock publisher already runs, pause it until the end.
sudo systemctl stop rootedops-stock-publisher.timer
git -C ../mushroomprocess pull --ff-only origin main
git pull --ff-only origin main

python3 scripts/commerce_release.py plan
python3 scripts/commerce_release.py apply --confirm-plan-sha256 "$PLAN"
# Only where you paused it above. verify reports an authorized timer that is stopped.
sudo systemctl start rootedops-stock-publisher.timer
python3 scripts/commerce_release.py verify
```

`plan` changes nothing. It names each step as `current`, `pending`, `unconfigured`,
`manual` or `blocked`, and prints the `plan_sha256` that approves exactly these
revisions, this host profile and these steps. A blocked step says why.

`apply` runs only the pending steps, in this order:

| Step | What it runs |
| --- | --- |
| `internal_credentials` | generates missing internal keys of components whose external credentials are all present |
| `mushroomprocess_migrations` | verified private dump, then `deploy_latest_migrations.sh` with its role checks; a failed check runs again on the next apply |
| `stock_publisher_identity` | `provision_stock_publisher.py provision` |
| `completion_grants` | completion grants for the notifications login |
| `erpnext_app` | `erpnext/deploy.sh` for the commerce app only |
| `wordpress_plugins` | `deploy_wordpress.sh`, which keeps the Compose override and refuses another WordPress image |
| `host_services` | `deploy_commerce.sh` with a private inbox backup |
| `reboot_recovery` | nothing; `manual` names what a reboot would not bring back, for example a host that was not [enrolled](commerce.md#enroll-a-host-once) |
| `n8n_workflows` | import; only workflows that were published before are published again |

`host_services` also connects an already authorized checkout service to ERPNext
and restarts it; the plan announces this. It leaves the tax policy, its digest
and the authorization unchanged. ERPNext is updated first because the new service
asks it for [products at checkout](commerce.md#products-at-checkout).

It also renews the private runtime files of authorized components when `.env`
changed. The plan lists them under `settings_to_renew` by setting name, never by
value. See [Changed settings during an upgrade](#changed-settings-during-an-upgrade).

Before returning to a release without that connection, stop order admission and
finish the orders already placed: older workers and ERPNext apps cannot validate
evidence that names an ERPNext review.

If a step fails, `apply` stops and names a private log. Correct the cause and
repeat the same command: finished steps are skipped. Backups, the previous
`.env`, workflow exports and logs stay in `~/private-backups/commerce-release`.
Return a single part with its own procedure; restoring the MushroomProcess dump
discards later work and needs a separate decision.

No step authorizes or enables a writer. Scheduled work that was running continues
afterwards. Start a stock publisher that you paused after `apply` succeeds and
before `verify`. `verify` also fails for any other component that is authorized
but stopped, such as customer notifications, and names it under `attention`. If
you keep that component off on purpose, this is the only acceptable failure.
Activating new components
and the [stock and catalog cutover](commerce.md#move-from-the-previous-publisher)
stay separate, reviewed steps.

**Clean installation.** The same commands work without external credentials. A
part whose container or settings do not exist yet is reported as `unconfigured`
and skipped. Add the credentials later and run the three commands again. Another
host's container and database names go into a JSON file given with `--profile`;
`python3 scripts/commerce_release.py --help` and the `PROFILE` table in the
script list the names.

**Still done by a person.** `appsmith` is always `manual`: import the export that
the plan names, check the datasource bindings and publish, as in
[Stage 2b](#stage-2b--appsmith-publication-and-post-publish-reconciliation).
`erpnext_app` reports `image_note` when the running app is missing from the
persistent image; the app would then be lost when the containers are recreated.

### Changed settings during an upgrade

A running component uses a copy of its settings in `/run/rootedops`. When `.env`
changed since, it still works with the old value, and the next reboot would refuse
to start it. To see the differences without changing anything:

```bash
sudo python3 scripts/deploy_commerce_release_b.py projections --dotenv "$PWD/.env"
```

| Answer | Meaning |
| --- | --- |
| `refresh` | The upgrade renews these settings: API keys, tokens, secrets, database passwords, and carrier settings that enable nothing |
| `refused` | The change is wider: another database, login, origin, merchant or carrier account, a missing credential, or a function switched on. The upgrade stops before it changes anything. Review the change, then install and activate that component, or correct `.env` |
| `finishing`, `endpoints_to_start` | An earlier upgrade was interrupted. Run it again; it finishes these |

The upgrade stops the timers and endpoints first and waits for running work. It
keeps every authorization as it is, starts only what ran before, and records the
new files for the next reboot. A held component gets the new settings and stays
off. A component without an authorization is not touched. Local systemd overrides
are read and never written. An upgrade never switches carrier pickups on.

The upgrade cannot see whether a new API key belongs to the same user. When you
change an ERPNext key in `.env`, check it first with `verify` of the
[identity tool](identity-and-access.md#erpnext-integration-identities).

### Host services on their own

```bash
backup="$HOME/private-backups/upgrade-$(date -u +%Y%m%dT%H%M%SZ)"
bash scripts/deploy_commerce.sh --backup-dir "$backup" --dry-run
bash scripts/deploy_commerce.sh --backup-dir "$backup"
```

Use a fresh backup directory for every apply. The dry run checks the installed
units, active services, marker and policy pairs, private role projections and
inbox database identities. It does not take a backup or exercise writes.
The apply acquires the backup lock, stops only active admission, stock,
notification, WooCommerce scheduler and USPS timers, waits up to 300 seconds for their workers, then verifies a private
dump before schema changes. On timeout inspect the worker and retry after it
finishes. Never stop a running carrier or accounting worker to clear the gate.
Before the first schema, grant or installation attempt, failures restore only
the timers stopped by this run. After that boundary, a failed upgrade leaves
those schedules fenced, including on failed acceptance. Record the printed
timer list. Check schema, privileges, units and projections against the backup,
repair or roll back, then run the upgrade again. When it succeeds, it starts the
timers that the failed run had stopped, including customer notifications. Until
then customers receive no fulfillment emails. There is no automatic rollback.
`commerce_release.py verify` fails while an authorized worker is not running.

Upgrades never create, recreate or rotate ERPNext integration users. After an
ERPNext upgrade, run `verify` for each integration identity in use and create
any new one only with its reviewed profile, as described in
[ERPNext integration identities](identity-and-access.md#erpnext-integration-identities).

On an enrolled host, a reboot in the middle of an upgrade also leaves those timers
off until the repeated upgrade succeeds.

Backup and deployment both lock `.rootedops-backup.lock` under the exported
`LOCAL_STAGING_PARENT`, then the canonical dotenv value, defaulting to
`/var/tmp/rootedops-backups`. Use a literal absolute path and the same
override for both commands.

For a reviewed grant update append `--apply-postage-grants` to **both**
commands. The existing `mp_shipping_accounting` login must authenticate to
`mushroomprocess_bridge`. Investigate excess privileges separately. The
deployment does not provision roles or change passwords. Keep the canonical
private `.env` shell-compatible, for example
`MP_POSTAGE_DSN="dbname=mushroomprocess_bridge user=mp_shipping_accounting password='example only'"`.
Escape double quotes, dollar signs, backticks and backslashes for the outer
double-quoted shell value after applying libpq escaping. Backup and recovery
retain the original file. Python reads one quoting layer without shell expansion.

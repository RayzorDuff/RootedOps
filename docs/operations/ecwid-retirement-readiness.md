# Ecwid Retirement Readiness Dossier (Work Package G6)

**Current Status:** `NOT READY` — Keep Ecwid active until every preparation gate passes and coordinated cutover is explicitly authorized by the operator.

## 1. Two-Phase Retirement Model

Ecwid writer shutdown is a **coordinated cutover action**, not a prerequisite for retirement preparation.

- **Preparation phase (`--phase preparation`, default)**: Verifies Clover continuity, Google/Meta feed parity & cutover, customer account acceptance, historical accounting reconciliation, physical fulfillment acceptance, and persistent ERPNext image recovery **while keeping active Ecwid writers running**.
- **Cutover phase (`--phase cutover`)**: Enforces all preparation gates **plus** `MP_SYNC_ECWID_ENABLED=false`, deactivation of active Ecwid n8n writer workflows, final verified Ecwid archive (`SHA256SUMS`), and zero open Ecwid orders parsed directly from `ecwid-orders.json`.

## 2. Historical PR Reconciliation (#223–#237)

- Already integrated on `RootedOps main`:
  - Google/Meta commerce feeds (`#155`, originally PR #233): `integrations/commerce/channel_feeds.py`, `scripts/commerce_channel_feeds.py`, `docs/operations/google-meta-commerce-migration.md`, `tests/test_commerce_channel_feeds.py`.
  - Historical Ecwid import/reconciliation tools (`#131`): `scripts/commerce_history_*.py` (6 scripts).
  - Merged consolidated stabilization work: PRs `#223`, `#234`, `#236`, `#268`, `#269`, `#270`.

## 3. Active Ecwid Writers vs Read-Only Historical Support

### Active writers (keep running during preparation; disable ONLY at coordinated cutover)
1. `docker/docker-compose.yml`: `MP_SYNC_ECWID_ENABLED` (default `true`; set to `false` at cutover).
2. MushroomProcess n8n workflows:
   - `MushroomProcess - Commercial Inventory Sync - PGSQL.json` (Ecwid branch)
   - `MushroomProcess - Ecwid Catalog Sync - PGSQL.json`
   - `MushroomProcess - Ecwid Order Updated - PGSQL.json` / `MushroomProcess - Ecwid Order Updated.json`
3. Manual helper: `MushroomProcess/scripts/ecwid_inventory_publish.py` (do not run after cutover).

### Read-only historical support (RETAIN permanently after retirement)
- Provider-neutral records in MushroomProcess `ecommerce` / `ecommerce_orders` (`provider = 'ecwid'`).
- ERPNext `Commerce Source Archive`, `Commerce Channel Mapping` (`provider = 'ecwid'`), and `Commerce Order State` historical links.
- Retained `commerce_routine_order_history` entries and private Ecwid archives.

## 4. Executable Preparation Procedures & Private Evidence Artifacts

Store all generated JSON evidence privately under `~/private-backups/ecwid-retirement/` (`chmod 700`). Never commit private exports, customer PII, or merchant IDs to GitHub.

### 4.1 Final Archive Preview & Open-Order Inspection
```bash
mkdir -p ~/private-backups/ecwid-retirement/archive-preview && chmod 700 ~/private-backups/ecwid-retirement/archive-preview
# Export current Ecwid orders, products, and customers using existing private Ecwid read-only credentials,
# then compute SHA256SUMS and inspect open orders:
cd ~/private-backups/ecwid-retirement/archive-preview
sha256sum ecwid-orders.json ecwid-products.json ecwid-customers.json > SHA256SUMS
~/RootedOps/.commerce-venv/bin/python -c '
import json, pathlib
from scripts.commerce_ecwid_retirement_audit import verify_archive_manifest, inspect_open_ecwid_orders
d = pathlib.Path(".")
print(json.dumps({"manifest": verify_archive_manifest(d), "open_orders": inspect_open_ecwid_orders(d)}, indent=2))
'
```

### 4.2 Historical Accounting Reconciliation Preview & Decision List (#131)
Run read-only / dry-run reconciliation first; never post historical entries automatically or duplicate transactions already recorded via bank/clearing journals:
```bash
cd ~/RootedOps
~/RootedOps/.commerce-venv/bin/python scripts/commerce_history_audit.py --help
# Record reconciled summary (must have unresolved_items: [] and duplicate_postings: 0 before cutover)
# in ~/private-backups/ecwid-retirement/history-reconcile.json
```
Operator accounting decision list to resolve before sign-off:
- Cash tender receipts without matching bank deposits
- Clover tender IDs already represented in bank/clearing journal entries (do not duplicate)
- Partial refunds / credit notes and open unpaid balances
- Ambiguous processor matches requiring manual disposition

### 4.3 Google Shopping & Meta Catalog Feed Generation & Parity Comparison (#155)
```bash
cd ~/RootedOps
~/RootedOps/.commerce-venv/bin/python scripts/commerce_channel_feeds.py --help
# Follow docs/operations/google-meta-commerce-migration.md to generate Google Merchant Center XML
# and Meta catalog feeds, compare offer/retailer IDs against legacy Ecwid feeds, and verify
# exclusion of drafts/disabled items and stale stock.
# Record result in ~/private-backups/ecwid-retirement/feed-parity.json
```

### 4.4 Migrated Customer Account & Order History Acceptance (#156)
Verify using a real migrated customer test account (do NOT send bulk announcements or mass password resets yet):
- Public `/my-account/` loads over HTTPS.
- Lost password email delivers a valid HTTPS reset link via the existing WordPress mailer.
- Password setup and login succeed cleanly.
- Historical orders appear under the correct customer with zero cross-customer disclosure.
- Record verified results in `~/private-backups/ecwid-retirement/customer-acceptance.json`.

### 4.5 Written Merchant-Specific Clover Continuity Confirmation (#26)
Obtain written confirmation from Clover/merchant support BEFORE cancelling Ecwid confirming:
- Exact Ecwid-only subscription cancellation action
- Continued WooCommerce Clover ecommerce gateway entitlement
- Merchant ID and API credential continuity
- Clover POS continuity
- Refund, void, and historical transaction access
- Unchanged settlement, funding, remaining tier, and fees
Record reference in `~/private-backups/ecwid-retirement/clover-confirmation.json`.

### 4.6 Physical Fulfillment & Persistent Recovery Evidence (#127, #239, #264)
- Record completed end-to-end fulfillment acceptance for live orders 247–249 (assignment, postage, tracking, humanized Woo customer emails) in `fulfillment-acceptance.json`.
- Record promoted persistent ERPNext image (`rootedops-erpnext:version-16`) revision and isolated container recreation/migrate/test pass in `deployment-recovery.json`.

## 5. Automated Readiness Audit

```bash
# Preparation phase (Ecwid writers stay active):
~/RootedOps/.commerce-venv/bin/python ~/RootedOps/scripts/commerce_ecwid_retirement_audit.py \
  --phase preparation \
  --env-file ~/RootedOps/.env \
  --mp-repo ~/mushroomprocess \
  --clover-confirmation ~/private-backups/ecwid-retirement/clover-confirmation.json \
  --feed-parity-report ~/private-backups/ecwid-retirement/feed-parity.json \
  --history-reconcile-report ~/private-backups/ecwid-retirement/history-reconcile.json \
  --customer-acceptance-report ~/private-backups/ecwid-retirement/customer-acceptance.json \
  --fulfillment-acceptance-report ~/private-backups/ecwid-retirement/fulfillment-acceptance.json \
  --deployment-recovery-report ~/private-backups/ecwid-retirement/deployment-recovery.json

# Cutover phase (ONLY after all preparation gates are READY and operator authorizes shutdown):
~/RootedOps/.commerce-venv/bin/python ~/RootedOps/scripts/commerce_ecwid_retirement_audit.py \
  --phase cutover \
  --env-file ~/RootedOps/.env \
  --mp-repo ~/mushroomprocess \
  --archive-dir ~/private-backups/ecwid-retirement/final-archive \
  --clover-confirmation ~/private-backups/ecwid-retirement/clover-confirmation.json \
  --feed-parity-report ~/private-backups/ecwid-retirement/feed-parity.json \
  --history-reconcile-report ~/private-backups/ecwid-retirement/history-reconcile.json \
  --customer-acceptance-report ~/private-backups/ecwid-retirement/customer-acceptance.json \
  --fulfillment-acceptance-report ~/private-backups/ecwid-retirement/fulfillment-acceptance.json \
  --deployment-recovery-report ~/private-backups/ecwid-retirement/deployment-recovery.json
```

## 6. Coordinated Cutover & Rollback

### Cutover Sequence (Only after `--phase preparation` returns `READY` + explicit operator authorization)
1. Confirm zero open Ecwid orders and take the final protected Ecwid archive + `SHA256SUMS`.
2. Deactivate the Ecwid n8n writer workflows and set `MP_SYNC_ECWID_ENABLED=false` in `~/RootedOps/.env`.
3. Verify `--phase cutover` returns `READY` (exit `0`).
4. Remove/redirect any remaining Ecwid storefront links to WooCommerce (`https://dankmushrooms.net`).
5. Execute the confirmed Ecwid-only subscription cancellation (never touching Clover ecommerce/POS entitlements).

### Rollback
- Re-set `MP_SYNC_ECWID_ENABLED=true` and re-activate the Ecwid n8n workflows if cutover must pause before Ecwid subscription cancellation.
- Historical provider-neutral records remain preserved read-only regardless of Ecwid cancellation state.

### Required cutover captures

Include runtime-workflows.json and ecwid-orders.json in SHA256SUMS.
Both require destination, provenance, timezone-aware captured_at, complete true,
total and an items array. Use a fresh independently reviewed capture from each
live instance. Reconcile the total to the source inventory. A repository export
cannot clear the runtime gate. Set source to n8n-runtime and include each copy
by string instance and id, boolean active and role ecwid_writer, historical_reader,
shared_clover or shared_reporting. Treat mixed writers as writers until separated.
Orders need contiguous pages with offset, count and total, explicit final next
null, unique order IDs and both canonical statuses. Review all unresolved cases.
READY requires human review and conveys no cancellation authority.

### Persistent overlay

Supply APPROVED_BASE_ID from a reviewed image inspect and FLIT_WHEEL pointing
to flit_core-3.12.0-py3-none-any.whl. The Dockerfile checks the wheel SHA256
and installs offline. Use the overlay from the approved clean revision. Verify
the dry-run image IDs and source, test restore and preserve rollback before
supplying APPROVED_CANDIDATE_ID and APPROVED_BASE_ID. Service recreation also
requires separate approval and APPROVED_RECREATE_ID matching the candidate.

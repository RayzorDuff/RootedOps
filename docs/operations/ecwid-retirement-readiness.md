# Ecwid Retirement Readiness Dossier

**Status:** **NOT READY** (keep Ecwid active until every retirement gate below is verified and explicitly authorized by the operator).

---

## 1. Ecwid Dependency Inventory (Active Writers vs Read-Only Historical Support)

### Active / Capable Ecwid Writers (must be disabled cleanly at cutover)
| Component | Location | Current State | Retirement Action |
|---|---|---|---|
| n8n container default flag | `RootedOps/docker/docker-compose.yml` (`MP_SYNC_ECWID_ENABLED:-true`) | Enabled by default unless overridden in `.env` | Set `MP_SYNC_ECWID_ENABLED=false` in `.env` and recreate n8n at authorized cutover |
| Commercial Inventory Sync workflow | `MushroomProcess/n8n/workflows/MushroomProcess - Commercial Inventory Sync - PGSQL.json` | Gated by `MP_SYNC_ECWID_ENABLED` (`PUT https://app.ecwid.com/api/v3/...`) | Disable Ecwid write branches via `MP_SYNC_ECWID_ENABLED=false` |
| Ecwid Catalog Sync workflow | `MushroomProcess/n8n/workflows/MushroomProcess - Ecwid Catalog Sync - PGSQL.json` | Scheduled `PUT` writer | Deactivate workflow in n8n at cutover |
| Ecwid Order Updated workflow | `MushroomProcess/n8n/workflows/MushroomProcess - Ecwid Order Updated - PGSQL.json` | Webhook receiver (`ecwid/order_updated`) | Deactivate workflow after final Ecwid order closes |
| Operator stock publisher CLI | `MushroomProcess/scripts/ecwid_inventory_publish.py` | Manual CLI capable of `PUT` | Do not run after cutover; retain read-only preview |

### Historical Read-Only Support (MUST remain intact after retirement)
- `RootedOps/wordpress/dank-mu-plugins/rootedops-ecwid-history.php` — prevents historical imported orders from firing webhooks, customer emails, or stock restoration.
- `RootedOps/wordpress/themes/dank-storefront/functions.php` — legacy product URL redirects to WooCommerce product pages.
- `RootedOps/integrations/commerce/ecwid_migrate.py`, `ecwid_csv.py`, `history.py`, `cash_reconciliation.py`, `customer_review.py` — read-only historical reconciliation and shared helper utilities.
- `MushroomProcess` provider-neutral `mp_commerce_orders` / `ecommerce_orders` historical rows (`provider = 'ecwid'`) — never delete historical records.

---

## 2. Retirement Gate Checklist

Use `python3 scripts/commerce_ecwid_retirement_audit.py --env-file ... --mp-repo ... --archive-dir ... --attestations ...` to produce a deterministic `READY` / `NOT_READY` JSON report.

1. **Protected Final Ecwid Archive**
   - Capture final read-only exports (`ecwid-orders.json`, `ecwid-products.json`, `ecwid-customers.json`) in a `0700` private archive directory with verified `SHA256SUMS` (`sha256sum -c SHA256SUMS`).
2. **Open-Order Disposition**
   - Verify zero open/unfulfilled/unrefunded Ecwid orders remain.
3. **Historical Order & Accounting Reconciliation (RootedOps #131)**
   - Run `scripts/commerce_history_review.py` and `scripts/commerce_history_erp.py` in dry-run mode against protected exports.
   - Review and record operator accounting decisions for any historical orders, refunds, cash tenders, or Clover settlements already represented via bank journals so zero duplicate financial entries are posted.
   - Historical import must never replay inventory, gateway charges, postage, or customer emails.
4. **Google Shopping & Meta Commerce Replacement Feeds (RootedOps #155)**
   - Replacement feed tooling is implemented in `integrations/commerce/channel_feeds.py` and `scripts/commerce_channel_feeds.py`; follow `docs/operations/google-meta-commerce-migration.md` to generate feeds, run `diff-legacy`, verify Pixel/CAPI `content_id` alignment, and cut over Google Merchant Center & Meta Commerce Manager before disabling Ecwid feeds.
5. **Customer Account & Communication Readiness (RootedOps #156)**
   - Verify public My Account page, HTTPS lost-password email & reset link, login, and historical order visibility on `https://dankmushrooms.net` with zero cross-customer disclosure.
   - Generate the deduplicated purchaser-only announcement cohort and verify support/merchant reply routing before sending any customer announcement.
6. **Clover Merchant Continuity After Ecwid Cancellation (RootedOps #26)**
   - Obtain written merchant-specific Clover confirmation before cancelling Ecwid:
     - Exact Ecwid-only cancellation action does not terminate WooCommerce ecommerce gateway entitlement or `MERCH-ID` (`RSPJX8HT9WWG1`).
     - Clover POS, refunds/voids, historical transaction access, settlement/funding schedule, and remaining subscription tier/fees remain intact.
7. **Physical Fulfillment & Operational Acceptance**
   - Complete physical assignment, USPS quote/label/print/handover/tracking, and Woo-native customer email verification on live acceptance orders (`247`, `248`, `249`).
   - Confirm recurring stock publication and year-end policy renewal (`scripts/commerce_policy_renewal.py audit`).
8. **Deployment & Disaster Recovery Qualification (RootedOps #239, #264, #166)**
   - Promote verified persistent `rootedops-erpnext:version-16` image (`scripts/erpnext_image_candidate.sh --build` + `scripts/erpnext_promote_persistent_image.sh`) so `rootedops_commerce` survives container recreation without runtime `.pth` repair.
   - Confirm populated Test3 restore remains fenced against all live writers.

---

## 3. Cutover & Rollback Procedure

- **Cutover (only after `commerce_ecwid_retirement_audit.py` returns `READY` and operator approves)**:
  1. Deactivate Ecwid n8n workflows (`Ecwid Order Updated`, `Ecwid Catalog Sync`).
  2. Set `MP_SYNC_ECWID_ENABLED=false` in `/home/dankmushrooms/RootedOps/.env` and recreate n8n.
  3. Capture and checksum the final Ecwid archive.
  4. Execute the confirmed Ecwid-only cancellation action (never a full Clover account closure).
- **Rollback**:
  - Prior to Ecwid cancellation: re-set `MP_SYNC_ECWID_ENABLED=true`, recreate n8n, and re-enable the Ecwid workflows. Historical records remain untouched throughout.

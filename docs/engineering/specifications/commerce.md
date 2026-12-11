# Commerce contracts

ERPNext owns commercial Item/Item Price, customer/content and accounting identity. MushroomProcess owns sellable operational quantity and physical lineage. Provider/site/order/product identities remain crosswalk data; they must not replace canonical ERP or operational identity. Historical site-key conventions can differ across systems and must not be normalized by guessing.

The shared integration boundary preserves calling application, originating user/event, stable source key, durable ERP references, status and actionable failure. Retried identical work resolves the existing document; conflicting payloads require review. Financial identity is separate from channel order ID and payment processor transaction ID. Corrections/reversals preserve receipts and audit history.

Catalog import/projection preserves SKU/variant, media/SEO and immutable source provenance. Draft editorial projection must not become an inventory writer. Stock publication has explicit writer ownership, reservation adjustment, revision/replay protection and fail-closed mappings. Provider-specific authentication and external activation remain separate from the generic contracts.

Order intake, reservation confirmation/release, physical product assignment, partial shipment, dispatch acknowledgment, invoice/payment and settlement are distinct operations. A local assignment is not proof of carrier delivery, paid financial reconciliation or provider authorization. Unresolved mappings, uncertain external responses and duplicate/out-of-order events must remain visible and recoverable without silently duplicating stock or accounting.

Authority: `integrations/commerce/`, `erpnext/apps/rootedops_commerce/`, relevant `scripts/commerce_*` adapters and application-owned migrations/workflows. Generic runtime examples and validation fixtures remain in place. Historical catalog/order/provider acceptance and earlier API details are retained in the [source record index](../archive/README.md); they do not establish untested live scenarios.

## Shipping and actual-postage contracts

The 066 MP schema queues existing Woo/ERP shipment acknowledgements only at actual
handover. Each assignment retains its original movement reference, so partial and
multi-box dispatches use the existing retry contracts. Per-box tracking is copied
to the associated movement packages. The Woo compatibility plugin already displays
tracking and completes an order only when all purchased quantities have receipts.
Installed Woo native fulfillment API/version acceptance is still required before
replacing that bridge; this change does not infer installed capabilities.

Actual postage costs/refunds are independent from the customer-paid shipping
charge. `postage_reconciliation.py` reads immutable MushroomProcess migration 072
cost events from `public.mp_shipping_actual_cost_events` (`carrier_environment IN ('production', 'manual_actual')`)
and signs them; the ERP `rootedops_commerce.postage.record` boundary verifies
the signature, immutable provenance (`tem` and `unknown` are always rejected),
site/order scope, accounting role, company and USD posting accounts. It creates
**draft** Journal Entries only (`docstatus=0`; automated submission is prohibited)
using the existing durable external receipt registry. Same reference and payload
return the same ERP result; conflicting evidence needs reconciliation. Refunds
must refer to an acknowledged original purchase of the same amount, provenance
and company. No stock movement, Sales Invoice modification or revenue
recalculation occurs.

An accountant must review the shipping expense and funding/clearing account pair
before enabling configuration. The funding account depends on the approved USPS
Payments arrangement; do not assume ordinary website credit-card billing applies.
No account is created, selected or enabled by the example configuration. Draft
review/submission is separate from outbox acknowledgement. EPS/card settlement
reconciliation remains a separately documented follow-up increment.

MushroomProcess owns assignment, boxes, actual postage/refunds, label artifacts, printing and physical handover. RootedOps retains the quantity/tracking bridge and stock-neutral ERP fulfillment receipts. No new checkout rates, stock changes, revenue calculation, purchases or pickups are authorized. See the [operating procedure](../../operations/commerce.md#shipping-cost-reconciliation).

## Dynamic reviewed catalog mapping contract

`integrations/commerce/catalog_mapping.py` and `rootedops_commerce.catalog_mapping`
implement a versioned, explicitly reviewed catalog activation contract replacing
the fixed 24-product (`ecommerce_id` 62–85) cohort while keeping `legacy_24`
available for controlled cutover and rollback:

- `load_reviewed_cohort` reads active, paused, disable-pending, and order-admission
  mappings from MushroomProcess `public.mp_catalog_worker('active_cohort')`,
  enforcing unique `ecommerce_id`, `woo_id`, SKU, and `source_key` identities.
- `scripts/commerce_stock_publish_local.py` and `integrations/commerce/production_order.py`
  consume the same cohort revision, preserving `rootedops-fulfillment.php`
  stock-decrement, cutoff, and `_rootedops_source_key` protections.
- New product creation (`execute_new_product_request` + `rootedops_commerce.catalog_mapping.create_or_link_product`)
  establishes canonical ERPNext `Item`, `Commercial Product Content` (`Draft`),
  and positive reviewed `Item Price` before creating non-sellable WooCommerce
  drafts (`status=draft`, `stock_quantity=0`, `backorders=no`) with durable
  `idempotency_key` reconciliation on uncertain timeouts.
- Editorial drift detection (`detect_editorial_drift`) is strictly read-only,
  never writes live WooCommerce descriptions/SEO, never reverse-syncs into ERPNext,
  and protects WooCommerce storefront media. See
  [Inventory & Commerce Mapping](../../operations/commerce.md#inventory--commerce-mapping-catalog_modedynamic_reviewed).
- **Recurring commercial catalog publication (`MushroomProcess#86`)**: `rootedops_commerce` `0.3.12` (`catalog_publication.py` and extended `Commerce Channel Override`) + `integrations/commerce/catalog_publication.py` + `scripts/commerce_catalog_publish.py` implement reviewed initial reconciliation, digest-locked ERP backfill, recurring ERPNext-to-WooCommerce projection of shared titles, short/full descriptions, shared SEO metadata, base prices with explicit channel overrides, and commercial identifiers (SKU/GTIN) across simple products and variations with `context=edit` readback, durable SQLite receipts, revision-aware retries, and strict protection of WordPress imagery, physical stock, reservations, orders, and non-sellable draft status. See [Recurring Commercial Catalog Publication acceptance](../acceptance/recurring-catalog-publication.md) and [Goodie Bag January readiness](goodie-bag-readiness.md).

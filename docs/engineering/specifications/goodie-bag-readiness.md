# Goodie Bag — January Onboarding Readiness & Capability Discovery (Work Package H)

**Status:** Readiness & architecture preparation only. **No speculative Goodie Bag APIs are implemented.** Actual connector work remains deferred until the January onboarding process.

## 1. Multi-Provider Architectural Prerequisites (In Place)

The RootedOps + MushroomProcess catalog architecture already supports adding future providers without duplicating ERPNext catalog authority or MushroomProcess inventory authority:

- **ERPNext (`rootedops_commerce`)**:
  - `Commercial Product Content` owns canonical `public_title`, `short_description`, `full_description`, `seo_title`, `seo_description`, and `gallery` references once per `Item`.
  - `Commerce Channel Override` supports provider/site-key-scoped overrides (`provider="goodie_bag"`, `site_key=<assigned_store_key>`) for title, short/full description, SEO metadata, and channel price override without cloning ERP `Item` records.
  - `Commerce Channel Mapping` keys each external listing cleanly by `(provider, site_key, external_product_id, external_variation_id)` independently of WooCommerce or Ecwid.
- **MushroomProcess (`074_inventory_commerce_mapping.sql`)**:
  - `mp_catalog_channel_config`, `mp_catalog_mappings`, `mp_catalog_mapping_revisions`, and `mp_catalog_requests` are provider-neutral and enforce shared inventory pool ownership across channels so one physical pool is never silently double-sold.
- **RootedOps Projection Layer (`integrations/commerce/catalog_publication.py`)**:
  - `CatalogChannelAdapter` + `ADAPTERS` registry isolates provider-specific transport, pagination, batching, and readback behind a uniform contract (`capabilities`, `fetch_destinations`, `apply_batch`) while sharing reconciliation, conflict handling, durable receipts, and health reporting.

## 2. January Onboarding Capability Discovery Checklist

Before implementing any Goodie Bag connector, obtain written vendor documentation / API verification for every domain below:

### A. Initial Catalog & Image Ingestion
- [ ] Confirm whether Goodie Bag performs initial storefront scraping, accepts structured CSV/JSON feeds, or exposes an authenticated catalog write API.
- [ ] Verify stable external product and variation identifiers (how Goodie Bag assigns/preserves merchant SKU, UPC/GTIN, and parent/variant relationships).
- [ ] Confirm image ownership and ingestion rules: whether Goodie Bag consumes public WordPress media URLs (`https://dankmushrooms.net/wp-content/uploads/...`) or requires binary uploads, and whether re-syncs overwrite Goodie Bag-curated merchandising assets.
- [ ] Verify category/taxonomy mapping, allergen/perishability/expiration metadata requirements, and draft/hidden listing states prior to public activation.

### B. Subsequent Catalog Updates
- [ ] Confirm whether updates support partial field patches (`PATCH`/`PUT`), batch endpoints, rate limits, and idempotency keys.
- [ ] Verify readback semantics (can RootedOps read back exact published title, description, price, and status after write to detect drift?).
- [ ] Confirm handling of product disablement/delisting without breaking historical order references.

### C. Stock & Price Synchronization
- [ ] Confirm real-time vs scheduled inventory update latency and maximum update cadence.
- [ ] Verify whether Goodie Bag supports exact sellable quantity (`set` semantics) or only in-stock/out-of-stock toggles or mystery-bag/bundle quotas.
- [ ] **Oversell / Shared-Pool Safety Gate**: If Goodie Bag does not support atomic stock decrement or webhook notification fast enough for shared-pool safety with WooCommerce, require an explicit bounded allocation pool in MushroomProcess or manual quota allocation before enabling sales.
- [ ] Verify currency, base price vs discounted/surplus bundle pricing, and tax-inclusive vs tax-exclusive price semantics.

### D. Orders & Cancellations
- [ ] Confirm webhook vs polling order intake, payload signing/authentication, retry schedule, and idempotent order/line identifiers.
- [ ] Confirm customer identity fields (guest vs marketplace-masked customer emails) and pickup/delivery window metadata.
- [ ] Confirm cancellation, partial cancellation, and refund workflows (merchant-initiated vs buyer-initiated vs platform-initiated) and their impact on MushroomProcess reservations.

### E. Fulfillment
- [ ] Confirm fulfillment handoff flow (in-store pickup scan/PIN, local delivery, or shipping), required status callbacks (`ready_for_pickup`, `picked_up`, `completed`), and whether Goodie Bag expects tracking numbers.
- [ ] Confirm how MushroomProcess fulfillment stages map to Goodie Bag pickup/handover without breaking WooCommerce shipping isolation (`mp_shipping_*`).

### F. Settlements & Accounting
- [ ] Confirm payout frequency, marketplace commission/fee structure, sales tax collection/remittance responsibility (marketplace facilitator vs merchant), and downloadable settlement statement formats (CSV/API).
- [ ] Confirm ERPNext clearing/settlement account mapping and reconciliation contract (modeled after existing reviewed settlement drafts, keeping automated journal submission disabled until accepted).

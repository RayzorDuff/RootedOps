# Recurring Commercial Catalog Publication — Isolated Acceptance & Capacity Record (Work Package B)

**Date:** December 11, 2026  
**Primary Issue:** `RayzorDuff/MushroomProcess#86`  
**Related:** `RootedOps#2`, `RootedOps#222`, `MushroomProcess#145`, `RootedOps#26`, `RootedOps PR #223`, `RootedOps PR #227`, `MushroomProcess PR #146`

## 1. Native Isolated Acceptance Results

Executed against live isolated **ERPNext 16.13.0** (`erp-test3.dankmushrooms.net`, rolled back cleanly) and live isolated **WooCommerce 11.2.1** (`rootedops-woo-browser-e2e-wordpress-1` + `rootedops-fulfillment.php`, synthetic records deleted in cleanup):

| Check | Target | Verified Behavior | Result |
| --- | --- | --- | --- |
| Paginated ERP export | ERPNext 16.13.0 (`export_publication_catalog`) | Exported real 132 `Commerce Channel Mapping` records (`page1_count=25`), `Item`, `Commercial Product Content`, `Item Price`, `barcodes`, `channel_overrides` | **PASS** |
| Digest-locked ERP backfill & conflict guard | ERPNext 16.13.0 (`apply_reviewed_backfill`) | Populated blank `seo_description` on `00007`, replayed idempotently via `Commerce External Receipt`, refused non-empty overwrite without explicit conflict resolution, zero stock/price changes | **PASS** |
| Durable ERP receipt | ERPNext 16.13.0 (`record_publication_receipt`) | Recorded `Synced` status + timestamp on `Commerce Channel Mapping` | **PASS** |
| Batched Woo publication + readback + overrides | WooCommerce 11.2.1 (`publish_catalog`, `apply=True`) | Projected simple published product with `title` + `price_override` channel override, SEO meta (`_rootedops_seo_title`, `_rootedops_seo_description`), and GTIN (`global_unique_id` + `_rootedops_gtin`); preserved hidden `draft` product status; projected variation description, price, and GTIN; exact `context=edit` readback with zero protected field drift (`images`, `stock_quantity`, `status`, `tax_class` untouched) | **PASS** (`3 written`, `4 API calls`, `6.492s`) |
| Concurrent editorial & stock publication | WooCommerce 11.2.1 + `rootedops_mp_stock` | Editorial publication wrote override title/price/SEO while `rootedops_mp_stock` updated `stock_quantity` from `7` to `5`; both authorities preserved without cross-contamination | **PASS** |
| Idempotent replay | WooCommerce 11.2.1 | Immediate second `publish_catalog` run produced `0` writes, `0` API requests, `health_status="healthy"` | **PASS** |

## 2. Capacity Benchmarks: Offline Comparison vs. Batched Publication

Offline comparison capacity (pure CPU diffing) is reported separately from actual batched publication + destination readback + mid-batch crash recovery (`batch_size=25`, 50% changed items, 20% variations, 14% explicit channel overrides, simulated `TimeoutError` on the 3rd API call followed by clean restart recovery from durable SQLite ledger):

| Population | Offline Comparison | Offline Throughput | Changed Items | Written Before Crash | Written on Recovery | Total Verified | API Requests | Synthetic Pub Time | Post-Recovery Idempotent Writes |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **25** | `0.0005 s` | `47,710 items/s` | 12 | 10 | 2 | **12/12** | 7 | `0.020 s` (`615 items/s`) | 0 (`healthy`) |
| **100** | `0.0016 s` | `61,013 items/s` | 50 | 25 | 25 | **50/50** | 25 | `0.069 s` (`730 items/s`) | 0 (`healthy`) |
| **500** | `0.0075 s` | `66,881 items/s` | 250 | 25 | 225 | **250/250** | 117 | `0.294 s` (`851 items/s`) | 0 (`healthy`) |

**Live WooCommerce 11.2.1 Container API Latency Observation:**
- Real WordPress/WooCommerce REST batch + `context=edit` readback averaged `~1.62 s/API request` (`4` requests = `6.492 s` for 3 mixed simple + variation records).
- At `batch_size=25`, a steady-state 25-item delta (`~2–7` API calls) completes in under `15 s`; a worst-case 500-item catalog refresh with 250 updates (`117` API calls) projects to `~3–4 minutes`, well within a 15–30 minute scheduled cadence protected by `catalog-editorial.lock` and durable SQLite checkpoints.

## 3. Native WooCommerce 11.2.1 Findings Resolved Before Publication
1. **`context=edit` required on WooCommerce REST readback**: Default `context=view` applies `wpautop()` to `description`/`short_description` and resolves variation `tax_class="parent"` to `""`. `WooCommerceCatalogAdapter.fetch_destinations` explicitly passes `context=edit`.
2. **Variation `wc_format_content()` normalization**: `WC_REST_Product_Variations_Controller` wraps plain-text variation descriptions in `<p>...</p>\n` even under `context=edit`; `_fields_equal` accounts for exact `<p>`-wrapped equivalence while catching real text/HTML drift.
3. **Partial-batch crash isolation & receipt healing**: Simple-product chunks and per-parent variation chunks execute independently; if a prior run crashed after a remote write succeeded, the next run reconciles matching destination state and clears stale error receipts without redundant writes.

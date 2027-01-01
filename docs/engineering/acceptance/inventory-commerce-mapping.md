# Inventory & Commerce Mapping — Isolated Acceptance Record (Assignment A)

**Date:** December 11, 2026
**Issues:** `RayzorDuff/MushroomProcess#145`, `RayzorDuff/RootedOps#222`
**Coordinated Candidates:**
- MushroomProcess PR #146 (`feat/145-inventory-commerce-mapping` @ `6cecda16879be978ff465d56576bf00d32674d86`)
- RootedOps PR #227 (`feat/222-inventory-commerce-mapping` @ `3665005ead30bb602b5fda08f559f8e3f9065612`)

## Isolated Native Acceptance Matrix

All checks ran in isolated disposable/rolled-back test environments with zero production changes:

| Surface | Target Environment | Verified Behaviors | Result |
| --- | --- | --- | --- |
| PostgreSQL 16 + Restricted Roles | Disposable PG16 (`001`–`074`, `mp_catalog_operator`, `mp_catalog_worker`) | Exact 24-product cohort (`62`–`85`) idempotent bootstrap, 25th mapping draft/activation, concurrent stale-revision conflict (1 winner / 1 rejection), `066`/`073`/`074` role isolation, `pg_dump -Fc` / `pg_restore` | **PASS** |
| Native ERPNext 16.13.0 | Test3 `erp-test3.dankmushrooms.net` (Frappe 16.14 + MariaDB, rolled back) | `search_catalog` against 132 existing `Commercial Product Content` records, linking existing Item (`00007`), creating new canonical `Item` + `Commercial Product Content` (Draft) + `Item Price` + `Commerce External Receipt` idempotent replay, rejecting `$0` price / missing `tax_class`, `sync_channel_mapping` variation linkage | **PASS** |
| Native WooCommerce 11.2.1 + `rootedops-fulfillment.php` | Test3 isolated WooCommerce E2E container (cleaned up) | Non-sellable simple draft (`status=draft`, `catalog_visibility=hidden`), simulated timeout + retry without duplicate product creation, variable parent + variation draft creation, activation + `rootedops_mp_stock` stock write (`2`) & readback, open order reservation preserved across disablement + zero-stock write + `OrderReview` blocking new orders, safe rollback to `legacy_24` | **PASS** |
| Native Appsmith CE `v2.4.2` | Disposable Appsmith CE + PG16 + Playwright Chromium (`1440x960`) | Native 20-page import, `mushroomprocess-catalog` datasource test/save (`mp_catalog_operator`), publish, `Inventory Mappings`, `Unmapped Inventory` (+ zero-stock toggle), `Synchronization & Activity` (+ durable requests), physical unit drill-down (eligible & excluded), 5 trusted ERP/Woo admin links, `Mapping Editor` preview | **PASS (0 console/page errors)** |
| Automated CI | GitHub Actions | MushroomProcess PR #146 (**15/15**), RootedOps PR #227 (**11/11**), 316/316 RootedOps commerce Python tests, 6/6 PHP checks | **PASS** |

## Coordinated promotion

The preceding results describe earlier candidate revisions. Use the
[release rehearsal](commerce-release.md) for current sequencing, migration
075 and rollback gates. The installed stock publisher writes to WooCommerce.
Do not invoke it as a preview. Compare protected snapshots offline first.
Do not revert to static mappings while any original identity differs or
an outstanding commitment or unverified listing remains.

## Remaining Environment Boundaries
- Direct SSH to the production Linode host was unavailable from the isolated execution environment; pre-flight inspection must be executed by the operator on Linode.
- Production editorial projection (`ERPNext -> live WooCommerce`) is delivered separately in Work Package B (`MushroomProcess#86`).

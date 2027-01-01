# Administrator orders and cash: isolated acceptance

Scope: RootedOps #320. RootedOps `ea231067bd9cc2cf7d6f751f56a0007b7a726a92` with MushroomProcess `77f38035666fb25c1623716dc81394750f04cd45`. All orders, products and addresses are synthetic and use ordinary gourmet merchandise. Mail is captured, not sent. No production or shared test system was used.

| Requirement | Native WooCommerce | PostgreSQL 16, order worker and MushroomProcess schema | Native ERPNext 16.13 |
| --- | --- | --- | --- |
| Administrator order, cash already received | Tax from the reviewed service; no release without verified tax; no payment date | Waits for the receipt unless the method is approved; posted once | Draft order, then one invoice and one payment |
| Cash on delivery | Offered only for named methods and with an approved gateway | Prepared unpaid for approved methods; handover refused before the receipt | Same document contract |
| Payment at pickup | Tax of the one enabled location; the email states the amount due | Same contract | Same document contract |
| Prepaid shop orders | Existing suites pass | Existing suites pass | Existing suites pass |
| Discounted and zero-balance orders | Existing suites pass | Existing suites pass | Existing suites pass |
| Repeated, partial or second receipt | Repeats change nothing; others are refused | Posted once | Same documents returned; others are refused |
| Cancellation | A cancelled order accepts no cash | Stock is released, nothing is posted, also while cash is off | Not applicable |
| Return from On hold | An unchanged order keeps its evidence; a changed order does not | Can still be paid | Not covered |
| Completion | Refused while unpaid; runs once after the receipt | Separate key and scope | Not applicable |

The same suites run in CI after integration with RootedOps main `f56e8db42a498a8b07c874d36993b85d30df2dab` (reboot recovery and Ecwid closeout) and MushroomProcess `e9a5ee3ac66f1c9b022ab30ec48f4c2715265875`. That revision adds multiple-lot harvest, QR scanning and application settings, and carries the cash orders as migration 109; it was 107 before the integration.

**Hyphenated shipping method compatibility follow-up, 2026-12-27.** RootedOps PR `#340` (`c172095cb316032ef3a0bd995585ed734d914ace`) and MushroomProcess PR `#212` (`d54a89cee41748cd90f4527dc2833e5958c3ff9b`, forward-only migration `111_cash_deferral_shipping_methods.sql`, no Appsmith export change) align both cash policy validation (`integrations/commerce/cash_orders.py`) and PostgreSQL deferral validation (`public.mp_commerce_cash_deferrals.shipping_method`) to accept valid hyphenated WooCommerce shipping method identifiers such as `szbd-shipping-method:5` alongside `pickup_location:0`, while rejecting malformed identifiers, preserving exact instance allowlisting and unpaid parcel prohibition, and retaining pre-existing deferral rows across `110 -> 111` forward upgrades.

**Post-AgentWorks combined integration and native Appsmith rehearsal, 2026-12-26.** Following integration with RootedOps main `b90a56c773dd250532b3c943ffca3e5fb9db2122` (AgentWorks infrastructure upgrade) and MushroomProcess `bf0441dd41300c0ab5d92611ec1948676224e566` (PRs #209, #201, #202, #203, #195, and #211, adding migration `110_lifecycle_state_reconciliation` and resolving a Harvest JSObject cyclic dependency caught during rehearsal), the canonical export (`appsmith/MushroomProcess.json`, SHA-256 `cc357c5419f3e9429d2d42d290c078d59116e09805e3b5511432e8c2783824ad`) passed isolated native Appsmith CE 2.4.2 rehearsal on disposable GitHub runners (MushroomProcess Actions run `52008077851`). Forward upgrade from migration 106 through `107`–`110` succeeded via `scripts/deploy_latest_migrations.sh` with non-owner least-privilege role grants (`settings_role_grants.sql`, `lifecycle_state_reconciliation_role_grants.sql`, and migration 107 batch-harvest grants). Import into an empty Appsmith instance, datasource binding, re-import into the same application preserving every datasource ID/binding without duplicates, and publication succeeded with all 1,168 unpublished and 1,168 published queries and scripts matching the committed export. In Chromium Playwright browser checks (zero reactive/cyclic dependency console errors across all 21 pages):

- **Product Fulfillment** cash controls verified full-amount/confirmation gating, double-click idempotent receipt recording, unpaid-without-approved-method holding, card-order absence of cash controls, reload persistence, and DB refusal of collection before receipt and acceptance afterward.
- **Inventory - Reconcile** verified `Fruiting Chamber` expected state (`Fruiting`), confirmed Colonizing → Fruiting correction without double-counting, and declined correction preserving unresolved discrepancy.
- **Harvest** verified manual Colonizing → Fruiting confirmation preserving entered weight/notes, multi-lot batch submission (`Harvest 2 Lots`) recording per-lot Flush #1 provenance, and simulated QR URL entry (`btnQrLookup` / `btnQrClear`) triggering state correction and activating/clearing QR context.
- **Administration → Settings** verified reading migration 110 and forecasting settings, authorized administrator write with audit history, and DB-layer refusal of unauthorized writes under the non-owner role.
- All 6 QR-enabled pages rendered QR controls; post-run DB invariants confirmed lifecycle corrections created no harvest events, products, print jobs, payment records, or fabricated biological transition timestamps.

**Native Appsmith rehearsal, 2026-12-25.** The earlier merged export (SHA-256 `502053570bd3eab3839e5417fbb6bab3b9bf543cebce8c8aada8d2c5b03d1aa2`) was imported into an empty Appsmith CE 2.4.2 on disposable GitHub runners, bound, imported again into the same application, and published. Migrations 107 to 109 were applied with the deployment helper to PostgreSQL 16. The WooCommerce list and admission answers were synthetic. All 1,135 queries and scripts equalled the export before and after publishing, and the second import kept every datasource binding. In a real browser the cash controls stayed off without the confirmation or for a partial amount, a double click recorded one receipt, and a card order showed no cash controls. The database refused collection before the receipt and accepted it afterwards.

The WooCommerce, PostgreSQL and ERPNext suites ran separately and exchanged recorded or simulated responses for the cash steps.

## Not covered

- One order passing through all connected systems.
- The Product Fulfillment page on the test3 host or against the real n8n list and admission services.
- Physical camera QR scanning and printed-label scanning (rehearsal exercised simulated QR URL text entry and lookup controls).
- The WooCommerce order screen in a browser; its calculation and save hooks were tested in WordPress.
- Production settings, real mail and real cash.

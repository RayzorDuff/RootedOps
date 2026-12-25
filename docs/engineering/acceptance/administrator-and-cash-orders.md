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

**Native Appsmith rehearsal, 2026-12-25.** The merged export (SHA-256 `502053570bd3eab3839e5417fbb6bab3b9bf543cebce8c8aada8d2c5b03d1aa2`) was imported into an empty Appsmith CE 2.4.2 on disposable GitHub runners, bound, imported again into the same application, and published. Migrations 107 to 109 were applied with the deployment helper to PostgreSQL 16. The WooCommerce list and admission answers were synthetic. All 1,135 queries and scripts equalled the export before and after publishing, and the second import kept every datasource binding. In a real browser the cash controls stayed off without the confirmation or for a partial amount, a double click recorded one receipt, and a card order showed no cash controls. The database refused collection before the receipt and accepted it afterwards.

The WooCommerce, PostgreSQL and ERPNext suites ran separately and exchanged recorded or simulated responses for the cash steps.

## Not covered

- One order passing through all connected systems.
- The Product Fulfillment page on the test3 host or against the real n8n list and admission services.
- The WooCommerce order screen in a browser; its calculation and save hooks were tested in WordPress.
- Production settings, real mail and real cash.

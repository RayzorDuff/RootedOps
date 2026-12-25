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

The same suites run in CI after integration with RootedOps main `f56e8db42a498a8b07c874d36993b85d30df2dab` (reboot recovery and Ecwid closeout) and MushroomProcess `563c05acbf77a286067856a7dd1765de6d93f6cd`. That revision adds multiple-lot harvest, QR scanning and application settings, and carries the cash orders as migration 109; it was 107 before the integration.

The WooCommerce, PostgreSQL and ERPNext suites ran separately and exchanged recorded or simulated responses for the cash steps.

## Not covered

- One order passing through all connected systems.
- The Product Fulfillment page in a running Appsmith; its logic was tested with simulated queries.
- The WooCommerce order screen in a browser; its calculation and save hooks were tested in WordPress.
- Production settings, real mail and real cash.

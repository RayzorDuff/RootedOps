# RootedOps 1.5.38 — shipping integration phase

Adds disabled-by-default, authenticated actual-postage and confirmed-refund
reconciliation from MushroomProcess #127, producing draft Journal Entries for
accounting review. Preserves customer shipping revenue, inventory authority and
existing order/payment/dispatch paths. Commerce application version 0.3.10.

Includes restricted MP cost-outbox grants, private configuration examples and a
read-only presence-only Woo USPS settings inventory. Reuse the existing approved
DANK MUSHROOMS developer application; do not change checkout credentials/rates.

No production DNS, deployment, purchase, pickup, printer or account changes.
Native Frappe endpoint, private Appsmith import, USPS access/payment confirmation
and physical barcode/fresh-host acceptance remain gates. See
[shipping operations](../../doc/commerce-shipping-operations.md) for commands,
permissions, backup/restore and rollback. Phase patch only; no Git tag.

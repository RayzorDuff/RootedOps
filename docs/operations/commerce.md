# Commerce integrations

Operate catalog, customers, orders, inventory and accounting as related but distinct services. ERPNext owns commercial/accounting identity; MushroomProcess owns physical quantity and lineage. WooCommerce and other channels are projections and event sources, not replacements for those authorities.

## Before enabling a connection

Review the exact store/site identity, product/variant/SKU mapping, credential scopes and intended switches. Keep historical imports distinct from live operational events. Do not replay archived orders as new purchases, fulfillment or accounting. Preserve historical provider/site keys even when a public hostname changes.

Use read-only source export and deterministic reconciliation before importing. Match exact reviewed IDs; ambiguous/missing mappings should remain actionable errors. Review content, media, price and tax configuration separately from stock. Editorial projection must not take ownership of inventory.

## Routine monitoring

Monitor customer sync results, durable order/event receipts, unresolved mappings, reservation state, stock publication revisions and failures. Confirm the single intended inventory writer. Do not clear a failed receipt or independently rerun an external mutation when the provider outcome is uncertain.

Physical Product/Lot assignment, partial shipment, dispatch, invoice/payment and settlement have independent acceptance and replay boundaries. Investigate those exact references rather than assuming a storefront "completed" flag proves every downstream step. Reconciliation should preserve original lineage and accounting history.

## Changes and external actions

Provider setup, payment collection/refunds, financial posting, customer notices, postage and carrier pickup require explicitly approved configuration and operational authority. Keep sandbox/mocked work separate. New USPS, Moov or device-payment development is not incorporated merely because related integration files exist.

The [commerce specification](../engineering/specifications/commerce.md) gives the maintained contracts. Migration tools remain under `integrations/commerce/`; use their current help/source and restricted private input directories. Existing staged-host safeguards are intentional, not values to bypass for a different live host. Production cutover needs a reviewed installation-specific plan, backups, rollback and provider acceptance; no universal "enable commerce" command is supplied.

## Accept new WooCommerce orders with a discount

Use the installed order worker's private configuration, credentials and environment. In the following commands, run from the RootedOps checkout with the existing worker Python environment and set `CONFIG` to the private worker JSON and `ORDER_ID` to the numeric Woo order ID. The review starts with an order already received through the authenticated webhook.

1. Run `python integrations/commerce/production_order.py review --config "$CONFIG" --order-id "$ORDER_ID"`. Verify Woo status, physical item identities and quantities, pre-discount merchandise, coupon allocation, actual shipping charge, destination, total and refunds. For a free checkout, verify that the payment method and transaction are empty in Woo. A paid timestamp can appear on a free checkout.
2. Review the destination tax quote even when Woo tax is zero. Use the configured quote provider, jurisdiction and approved ERP tax accounts. Match the order ID, destination hash and signed total. When a partial discount leaves uneven cents per unit, quote against the ERP draft rows in order, using the lower unit rate first and the one-cent-higher rate for the remaining units. Their quantities and amounts together equal the Woo line. The physical quantity remains on the original Woo line.
3. Use a worker ERP identity with both order and financial review permissions for the zero-balance path. Approve the individual order in the ERP site's private `commerce_live_order.approved_orders` map. For an eligible free checkout, set `zero_balance.commercial_sha256` to the digest from review, `zero_balance.treatment` to `owner_distribution` or `promotional_expense` as selected by accounting, and `zero_balance.review_reference` to the private reference for the accounting review. Record the purpose, valuation basis, disposition, and any required separate cost or equity entry in that review. The coupon does not determine accounting treatment. This integration does not post a valuation or journal entry. A personal gift should be reviewed as a personal distribution before using the promotional expense path.
4. Put the private quote in the reviewed cycle's quote directory as `$ORDER_ID.json` with mode 0600, or run `python integrations/commerce/production_order.py work-once --config "$CONFIG" --order-id "$ORDER_ID" --tax-quote "$QUOTE"` with the path in `QUOTE`. Use `status` and `ledger` with the same config and order ID to verify the completed receipt, linked draft Sales Order and held quantities. Correct review errors before replaying a failed receipt with its exact `--event-id`.
5. For a positive Clover balance, including zero-price merchandise with paid shipping, verify the real charge ID, total including shipping and tax, and posting date. Have the authorized reviewer submit the staged Sales Order before capture reconciliation. Use the existing approved capture cycle or `capture --config "$CONFIG" --order-id "$ORDER_ID" --charge-id "$CHARGE_ID" --posting-date "$POSTING_DATE"`. Approved cash sales follow the existing cash receipt path.
6. For a zero balance, accounting reviews and submits the staged Sales Order, then uses **Create → Sales Invoice** on that order. Keep the full original item quantities, zero line and document amounts, stock update off and POS off. Submit the invoice with zero outstanding. Put its exact name in the existing private ERP approval as `zero_balance.sales_invoice`. Run `python integrations/commerce/production_order.py zero-balance --config "$CONFIG" --order-id "$ORDER_ID"` using an ERP integration identity authorized for financial evidence. Expect an invoice and ERP evidence reference, with an empty Payment Entry. Repeat the same command if interrupted. It validates the latest completed webhook and links the same documents.
7. Check `ledger` for `reservation_confirmed=true`, then use **Product Fulfillment** in MushroomProcess. Assign actual Products and Lots, preserving remaining quantities for partial fulfillment. Use Shipment Preparation and the selected handoff path per the MushroomProcess runbook. For cancellations after assignment or ERP submission, reconcile assigned inventory and ERP documents explicitly. The Woo cancellation releases outstanding reservation quantities while preserving assignment and accounting history.

Apply the companion MushroomProcess migration and restricted worker grant before enabling zero-balance processing. In isolated staging, verify the actual submitted zero-value ERP documents, including line links, zero outstanding, and absence of stock ledger movements and payments. If the installed ERPNext build refuses the zero-value invoice, keep the order pending accounting review. The zero-balance command requires that native document evidence.

## MushroomProcess USPS label worker

Install only after operator approval and after MushroomProcess PR #130 and
migration 072 are available on the target. Provision its restricted database role
and keep the carrier capability disabled during setup. Put the reviewed
MushroomProcess checkout in root-owned `/opt/mushroomprocess` and install
`psycopg[binary]>=3.2,<4` into its `.shipping-venv` so the dynamic systemd user
can run the worker. WooCommerce checkout continues to use its existing rate plugin.

Keep the RootedOps `.env` private and use the carrier settings in `.env.example`.
Set the private worker DSN in `MP_SHIPPING_DATABASE_URL` using the restricted
worker credential. The projection excludes the standalone worker password,
master MID, printer secrets and unrelated configuration. The worker uses the
manifest MID for payment authorization.

Install the reviewed units from the RootedOps checkout:

```bash
sudo install -m 0644 config/systemd/dank-usps-label@.service /etc/systemd/system/
sudo install -m 0644 config/systemd/dank-usps-label@.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

The static timer has no boot installation target. A fresh or restored host has
neither the authorization marker nor the credential projection under `/run`.
Never persist, back up, or recreate those runtime files as part of restoration.
For a same-host restore, stop the timer, remove its marker and let any in-flight
service finish before replacing the database. Verify the restored carrier
capability is disabled before opening any new worker window.

For an approved acceptance window, choose the environment matching the private
`.env`, then stage the runtime files and start that instance manually. The example
below is for TEM. For production, also require explicit production authorization
in `.env` and the reviewed single-box scope in MushroomProcess.

```bash
shipping_environment=tem
sudo install -d -m 0700 /run/rootedops
sudo python3 scripts/commerce_shipping_worker_env.py .env /run/rootedops/mp-shipping.env
sudo install -m 0600 /dev/null "/run/rootedops/usps-${shipping_environment}-authorized"
sudo systemctl start "dank-usps-label@${shipping_environment}.timer"
```

At the end of the window, stop the timer, remove the marker, verify the running
service has drained, disable carrier capability and clear the box scope in the
database. Remove the credential projection and return the private enable and
authorization flags to false. Follow the
[MushroomProcess single-order acceptance procedure](https://github.com/RayzorDuff/MushroomProcess/blob/019509a268b79e025d38c147f1a4ba1a04eb4169/docs/operations/commerce.md#controlled-production-usps-label-acceptance)
for the authorized production charge, physical print and checkout rate comparison.
>>>>>>> origin/feature/mp-usps-worker

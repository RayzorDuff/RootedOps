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

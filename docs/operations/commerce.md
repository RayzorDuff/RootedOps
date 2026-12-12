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

## Shipping cost reconciliation

Actual carrier costs are separate from customer shipping revenue. This integration is disabled by default and creates draft journals only. Review the shipping expense and funding/clearing accounts with the accountant; the funding account depends on the approved payment arrangement. Native disposable ERP endpoint acceptance and carrier/provider approval remain required before deployment.

### Isolated configuration and verification

Use the normal repository-to-Frappe application/image deployment process. This
adds Python methods only; no DocType/schema migration is introduced. Keep
`commerce_mp_postage.enabled=false` until account review and staging tests pass.
Inject a private `commerce_mp_postage` object shaped like
`config/commerce-postage.example.json` into staging site_config.json. Never store
the configured secret in git, client JS or an Appsmith export. The ERP service
account needs the existing Accounts Manager/System Manager accounting permissions.
On the MP database, apply `config/commerce-postage-grants.sql` with
`-v accounting_role=YOUR_STAGING_ACCOUNTING_ROLE` as the migration owner. This
grants only cost reads/acknowledgements and box identity columns, without label
bytes or permission to fabricate purchase results. Use that role in MP_TEST_DSN.

After MP migration 066, using the existing disposable staging identities:

```sh
export COMMERCE_STAGING_ONLY=1
# Inject MP_TEST_DSN, ERP_AUTHORIZATION and COMMERCE_POSTAGE_EVIDENCE_KEY privately.
python3 integrations/commerce/postage_reconciliation.py \
  --erp-url "$STAGING_ERP_URL" --reference "$SYNTHETIC_COST_REFERENCE"
```

Verify the draft JE and repeat the exact reference: one ERP receipt/JE, one cost
acknowledgement. Test a timeout after ERP commit: retry must return the same draft.
Reconcile a confirmed refund after its original postage; verify reversed draft
entries and unchanged customer shipping revenue. Do not acknowledge a refund just
because USPS accepted a refund request. Production invocation is intentionally not
exposed by this CLI. No automated recurring worker is enabled here.

`config/commerce-shipping.env.example` describes distinct operator/carrier/print
configuration boundaries. Carrier keys and payment account details belong on the
private MP carrier worker, not in n8n/browser payloads. Private print header keys
must differ from Appsmith operator credentials. New MP service-role grants must be
reapplied after restoring dumps because backup-stack uses `--no-privileges`.

### USPS credential readiness

To investigate
the installed Woo plugin **without returning credential values**, run this
read-only script through WP-CLI in the authorized environment:

```sh
wp eval-file scripts/commerce_usps_readiness.php
```

It reports only public USPS plugin name/version, active status, hashed option
identities and credential-presence booleans. It makes no network request, changes
no option and does not export, rotate, regenerate or display keys. Actual storage
protection/validity is not inferred. A presence-only PHP harness verifies redaction
in CI. Installed credential presence and validity remain unverified. If credentials are present, configure
reuse privately on the server while preserving all Woo settings. Never paste them
into chat, issue comments or git. Reuse an existing approved application when available; do not create or rotate credentials merely to run this inventory.

### Rollback

Disable `commerce_mp_postage.enabled`, stop invoking the reconciler and restore the
previous application image/source through the normal workflow. Keep existing
draft JEs, external receipts and MP cost outbox rows as audit evidence; do not
delete them or restore an old whole database over live commerce data. Existing
order, payment, stock publication and shipment reconciliation paths are unchanged.

### Postage accounting configuration and production gate

RootedOps `.env.example` defines the disabled-by-default `COMMERCE_POSTAGE_*` and `MP_SHIPPING_ACCOUNTING_PASSWORD` contract (`COMMERCE_POSTAGE_ENABLED=false`, `COMMERCE_POSTAGE_AUTO_SUBMIT=false`). MushroomProcess migration `072` provides immutable `carrier_environment` provenance on `mp_shipping_boxes` and `mp_shipping_cost_events`, exposes `public.mp_shipping_actual_cost_events` filtered strictly to `('production', 'manual_actual')`, and enforces at the database trigger layer that non-production (`tem` / `unknown`) cost events can never be acknowledged for accounting. Both the RootedOps reconciler (`integrations/commerce/postage_reconciliation.py`) and the ERPNext endpoint (`rootedops_commerce.postage.record`) verify immutable `carrier_environment IN ('production', 'manual_actual')` and reject `tem`, `unknown`, or missing provenance before creating any draft Journal Entry. Production reconciliation creates **draft Journal Entries only** (`docstatus=0`, `COMMERCE_POSTAGE_AUTO_SUBMIT=false`); approval and submission remain manual ERP accounting steps. Draft acknowledgements require the exact amount and draft receipt status; they are not evidence of posting or settlement. TEM/synthetic journals belong exclusively in disposable staging ERP. Never book a card authorization hold as postage; EPS/card settlement reconciliation remains a separately documented follow-up increment.

## Commercial content reconciliation

Capture private ERPNext catalog records and WooCommerce edit-context products and variations before enabling any storefront content projection. Use a scoped ERP price list and the stable channel site key. Include disabled and unmapped Items, all WooCommerce statuses, and every page of products and child variations. The ERP input is an array of `rootedops_commerce.api.catalog` responses, with `item` and `mappings` and an absent or null `content` for Items without a content record. Flatten WooCommerce variations into the same array as products and add the parent product ID as `parent_id` on each variation.

```bash
python3 integrations/commerce/catalog_editorial_audit.py \
  --erp "$ERP_CATALOG_SNAPSHOT" --woo "$WOO_CATALOG_SNAPSHOT" \
  --site-key danks.store --output "$PRIVATE_EDITORIAL_REPORT"
```

The comparison reports unmapped records on both sides, missing destinations, missing ERP titles, mapping SKU mismatches and exact editorial differences including registered overrides. Variation descriptions are compared separately. Review formatting-only differences and reconcile input counts against source totals before interpreting matches. Empty ERP fields beside populated Woo fields require review before any backfill or publication. Keep the output private. Reconcile price, barcode, tax, media, inventory pools and sync eligibility separately before authorizing a live publisher.

## Recover an order whose MushroomProcess target already applied

Use the deployed order pilot launcher with its existing private configuration. Inspect `status --order-id` and `ledger --order-id` first. Match the authenticated receipt digest, the current Woo revision, the recorded MushroomProcess event, existing reservations and ERP state. A hold is distinct from a confirmed reservation, inventory assignment or handover. Resolve newer events, cancellations and contradictory destination evidence before retrying.

In an approved maintenance window, if the selected receipt is dead, use `replay --order-id <order-id> --event-id <sha256>` to requeue the same receipt. Use `work-once --order-id <order-id> --event-id <sha256> --tax-quote <reviewed-private-file>` to recover a pending receipt whose MushroomProcess target already applied and ERP target remains unfinished. The worker verifies the exact applied event and revision and preserves its existing hold. It uses the existing ERP source key and draft fingerprint to recover documents after an uncertain response. Check the returned receipts and query both destinations again. A processed attempt alone does not establish success.

Native preflight fills in and calculates an unsaved Sales Order using ERPNext's pricing methods. It does not test insert or submit hooks. Staging revalidates current policy and checks after insertion in the ERP request transaction. Keep manually approved financial treatment and document submission separate. For no-payment orders use the reviewed stock-neutral Sales Invoice and the existing zero-balance evidence step before assignment. Never substitute a Payment Entry for that step. If recovery fails, preserve both target receipts and the hold while investigating. Restore only the corresponding application and worker source during rollback. Keep the ledgers and holds intact.

## Admission and tax coverage review

Run the existing production order launcher with `admission-status --order-id <order-id>` to read the earliest unresolved prerequisite from the inbox and MushroomProcess. The status includes the authenticated receipt revision, current target work and financial references. It does not authorize physical assignment. The fulfillment workspace still enforces its own eligibility and shipping checks.

From the ERP installation owner account, run `scripts/commerce_tax_coverage.py` with the private site configuration, full approved classification policy and a protected list of Item codes from the currently reviewed catalog. The default mode reports coverage without changing classifications. Resolve conflicts, blocked POS items and unexpected installed entries before approval. For a new Item use a separately approved extension with the exact Item, class, reviewer and review reference. After separate approval apply the exact reviewed digest and repeat coverage after restore and before enabling an expanded catalog. This procedure only adds reviewed classes. Collection settings, tax amounts and destination evidence are separate.

The existing loopback inbox can expose admission status to an authorized server-side proxy when private order configuration enables `operator_admission_enabled` and the private worker projection supplies a distinct `COMMERCE_ORDER_OPERATOR_TOKEN`. Keep the token in the proxy or server datasource. Do not route the endpoint to public callers or put the credential in browser code. GET on `/operator/admission/<order-id>` returns redacted status. POST with an empty body on `/operator/admission/<order-id>/retry/<receipt-sha256>` can only queue the latest dead receipt with MP applied and ERP unfinished. It runs no target synchronously. Retain normal cycle approval and policy checks. Appsmith integration must enforce operator access and display explicit requeue confirmation.

For a reviewed free order, use `commerce_live_approve.py zero-review` with the exact order ID, current authenticated review digest, accounting treatment and review reference. After separate accounting submission, select the reviewed invoice with `zero-invoice`, the same digest and exact invoice name. These commands record approval only. The existing ERP attachment validates the current event, the submitted order and the stock-neutral invoice before issuing zero-balance evidence.

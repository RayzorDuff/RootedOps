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

The [commerce specification](../engineering/specifications/commerce.md) gives the maintained contracts, and the [Commerce Release B deployment runbook](commerce-release-b.md) provides the consolidated installation, migration, activation, verification and rollback procedure. Migration tools remain under `integrations/commerce/`; use their current help/source and restricted private input directories. Existing staged-host safeguards are intentional, not values to bypass for a different live host. Production cutover needs a reviewed installation-specific plan, backups, rollback and provider acceptance; no universal "enable commerce" command is supplied.

## Reboots, pauses and restores

An authorization belongs to the installed host, not to one boot. After you enroll a host once, an ordinary reboot, a provider's maintenance restart or a power loss brings back exactly the commerce components that were authorized and running, without another approval.

### Enroll a host once

Activate and start the components first, as described for each one in this guide. Then review and record what runs now:

```bash
cd /home/dankmushrooms/RootedOps
sudo python3 scripts/deploy_commerce_release_b.py enroll
sudo python3 scripts/deploy_commerce_release_b.py enroll --confirm-enrollment-sha256 "$REVIEWED_ENROLLMENT_SHA"
sudo python3 scripts/deploy_commerce_release_b.py standing
```

The first command changes nothing. Do not run this during a backup. Check three parts of its answer:

- `components` lists each unit as `running` or `held`. Only `running` units start after a reboot. Installing a policy file is never enough to be listed.
- `needs_a_decision` must be empty. It names every component that is authorized or was approved earlier and that a reboot would no longer start. The enrollment is refused until you correct the reason, or leave the component out on purpose: add `--drop COMPONENT` to both commands.
- `not_covered` gives the reason. It names an authorized component that a reboot could not rebuild, for example a runtime file that differs from `.env`.
- `forgets` names components of an earlier enrollment that are no longer authorized.

Later activations with `activate` or `enable-catalog` are recorded by themselves; their answer says `survives_reboot`. `enroll` is refused while a backup runs or an upgrade is unfinished, because their paused timers would be recorded as held. Run it again after you create an authorization by hand, which applies to the order operator and the USPS workers, and after a change to the host firewall tables named `rootedops_*`.

### What happens after a reboot

`rootedops-commerce-resume.service` waits for Docker, the databases and WordPress, and tries again until they answer. It builds the private files in `/run/rootedops` from `.env` and the approved policies, compares them with what you approved, and then starts the components. A component stays off, while the others continue, when any of these changed since its approval:

- its policy, its credentials in `.env`, or a private file that its unit or an override in `/etc/systemd/system` names;
- its database: another server, a recreated database, or one that is older than when commerce last used it.

`sudo python3 scripts/deploy_commerce_release_b.py standing` shows this before and after a reboot. `python3 scripts/commerce_release.py verify` includes it under `reboot_recovery`. Both only read. After a changed credential in `.env`, run the [upgrade](commerce-release-b.md#changed-settings-during-an-upgrade): it renews the runtime files. For any other change, review it, then install and activate that component again. When a database was really replaced, follow [After a restore](#after-a-restore).

```bash
systemctl status rootedops-commerce-resume.service
sudo journalctl -b -u rootedops-commerce-resume.service
sudo python3 scripts/deploy_commerce_release_b.py standing
```

The order operator's firewall rule names the address of the Appsmith container. If that address changed with the reboot, the operator page cannot connect until you repeat the [admission binding](#appsmith-admission-binding).

### Pause, continue and revoke

```bash
sudo python3 scripts/deploy_commerce_release_b.py hold --component stock       # off now and after every reboot
sudo python3 scripts/deploy_commerce_release_b.py resume --component stock     # on again
sudo python3 scripts/deploy_commerce_release_b.py rollback --component stock   # no longer authorized; stop its unit too
```

A run that had already started finishes. A `hold` or `rollback` during a backup or upgrade is kept: neither starts that component again. A plain `systemctl stop` or `start` is noticed at an orderly shutdown and kept, but not when power is lost, so use `hold` for a pause that has to last. `hold` and `resume` also accept `usps-label` and `usps-tracking`.

An upgrade that failed or was interrupted keeps its timers off, also after a reboot. Repeat the upgrade; it starts them when it succeeds. A reboot during a backup starts what the backup had stopped, once the containers run again.

### After a restore

Data that was restored may not know about payments, stock changes, emails or labels that already happened. `backup/restore-stack.sh` and the recovery scripts therefore fence the host first. If you restore data in any other way, do it yourself before you change anything:

```bash
sudo python3 scripts/deploy_commerce_release_b.py fence --reason "restore of the MushroomProcess database"
```

This removes every authorization, stops all commerce units and waits for running work. Nothing starts and nothing can be activated, also after reboots, until you have reconciled the data and released the fence with `enroll`. The release authorizes nothing: activate each component again, and enroll once more for those that you authorize by hand.

A new installation, a rebuilt host and a copy of the disk on another machine start nothing, because the record belongs to one operating system installation on one machine. This relies on the hardware serial that the provider assigns (`/sys/class/dmi/id/product_serial`). Before the first boot of a copy whose serial you have not compared, and before the first boot of an older image of the whole disk on the same machine, fence it, because such a host cannot recognize itself. Create the fence from the provider's rescue system, with the disk mounted at `/mnt`:

```bash
sudo install -d -m 0700 /mnt/var/lib/rootedops-commerce
sudo touch /mnt/var/lib/rootedops-commerce/fenced
```

## Reviewed legacy admission and accounting recovery

Use the [Release B procedure](commerce-release-b.md) for new routine orders within a reviewed policy. The following commands recover orders on the earlier reviewed pilot path.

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
and keep the carrier capability disabled during setup. Use the reviewed MushroomProcess checkout in
`/home/dankmushrooms/mushroomprocess`. Install `psycopg[binary]>=3.2,<4` into
its `.shipping-venv` and run the service as `dankmushrooms` with read-only
binds for the worker and its environment. WooCommerce checkout continues to use its existing rate plugin.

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
On an [enrolled host](#reboots-pauses-and-restores) an ordinary reboot restores a
running production worker; the TEM instance always needs a new window.
For a same-host restore, `fence` the host before replacing the database. Verify the restored carrier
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

After MP migration 072, using the existing disposable staging identities:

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
because USPS accepted a refund request.

### Reviewed production invocation

Use only after native acceptance and separate operational approval. Keep the
ERP production policy disabled until approved. Accounting reviews the cost event
before adding its immutable reference under `production_policy.approved_references`
in the private ERP site configuration. The v1 entry binds `order_id` and
`box_id` as strings and sets `classification` to `business_postage`. Personal
distributions and unclear classifications stay in accounting review. A confirmed
refund requires its own approval and must match the original order, box, accounts,
provenance and amount. Keep `auto_submit` disabled.

Use the restricted accounting database role from the staging procedure and load
its private connection into `MP_POSTAGE_DSN`. Inject the ERP API authorization and
postage evidence key through the private service environment. Invoke once per
approved reference with the independently verified database identity:

```sh
python3 integrations/commerce/postage_reconciliation.py \
  --erp-url https://erp.danks.store --production-database "$MP_REVIEWED_DATABASE" \
  --reference "$REVIEWED_COST_REFERENCE"
```

The invocation reads the stored ERP receipt and Journal Entry independently
before acknowledging the cost event in MP. If readback times out, retry the same
approved reference. If the receipt differs or the journal has been changed,
submitted or cancelled before acknowledgment, send it to accounting for
reconciliation. The journal draft remains separate from approval, posting and
EPS funding or settlement.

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

RootedOps `.env.example` defines the disabled-by-default `COMMERCE_POSTAGE_*` and `MP_SHIPPING_ACCOUNTING_PASSWORD` contract (`COMMERCE_POSTAGE_ENABLED=false`, `COMMERCE_POSTAGE_AUTO_SUBMIT=false`). MushroomProcess migration `072` provides immutable `carrier_environment` provenance on `mp_shipping_boxes` and `mp_shipping_cost_events`, exposes `public.mp_shipping_actual_cost_events` filtered strictly to `('production', 'manual_actual')`, and enforces at the database trigger layer that non-production (`tem` / `unknown`) cost events can never be acknowledged for accounting. Both the RootedOps reconciler (`integrations/commerce/postage_reconciliation.py`) and the ERPNext endpoint (`rootedops_commerce.postage.record`) verify immutable `carrier_environment IN ('production', 'manual_actual')` and reject `tem`, `unknown`, or missing provenance before creating any draft Journal Entry. Production reconciliation creates **draft Journal Entries only** (`docstatus=0`, `COMMERCE_POSTAGE_AUTO_SUBMIT=false`); approval and submission remain manual ERP accounting steps. Draft acknowledgements require the exact reference, amount, carrier provenance and draft receipt status; they are not evidence of posting or settlement. TEM/synthetic journals belong exclusively in disposable staging ERP. Never book a card authorization hold as postage; EPS/card settlement reconciliation remains a separately documented follow-up increment.

## Commercial content reconciliation

Capture private ERPNext catalog records and WooCommerce edit-context products and variations before enabling any storefront content projection. Use a scoped ERP price list and the stable channel site key. Include disabled and unmapped Items, all WooCommerce statuses, and every page of products and child variations. The ERP input is an array of `rootedops_commerce.api.catalog` responses, with `item` and `mappings` and an absent or null `content` for Items without a content record. Flatten WooCommerce variations into the same array as products and add the parent product ID as `parent_id` on each variation.

```bash
python3 integrations/commerce/catalog_editorial_audit.py \
  --erp "$ERP_CATALOG_SNAPSHOT" --woo "$WOO_CATALOG_SNAPSHOT" \
  --site-key danks.store --output "$PRIVATE_EDITORIAL_REPORT"
```

The comparison reports unmapped records on both sides, missing destinations, missing ERP titles, mapping SKU mismatches and exact editorial differences including registered overrides. Variation descriptions are compared separately. Review formatting-only differences and reconcile input counts against source totals before interpreting matches. Empty ERP fields beside populated Woo fields require review before any backfill or publication. Keep the output private. Reconcile price, barcode, tax, media, inventory pools and sync eligibility separately before authorizing a live publisher.
## Historical orders and draft rehearsal

For the current Ecwid reconciliation, missing-record import and draft accounting, follow [Ecwid retirement](ecwid-retirement-readiness.md#3-reconcile-history-131). The text below describes the earlier one-time import and its offline review tools.

Keep the legacy cutover runner disconnected. Its Sales Order preview alone cannot establish accounting completeness. Use a protected directory (0700, files 0600, encrypted backup) and preserve original bytes. Before retirement export all dates and statuses from Ecwid Orders, Customers and Catalog, including variations/media. Supplement incomplete CSV using existing authorized paginated order detail. Record store, filters, timezone, page counts, distinct stable customer/order/line/product IDs, original numbers and dates, options, discounts, tax, shipping, totals by currency, fulfillment, tender captures, reversals and refund IDs/dates. Repeat the delta through cutoff, compare counts and totals and run sha256sum on each raw file. Restore and verify independently.

Normalize source.json, woo.json and erp.json according to commerce_history_cutover.compile_orders. Include currency and orderNumber. Prepare review.json following tests/test_commerce_history_review.py. archive_sha256 is the canonical digest of normalized source. Preserve the raw manifest separately. Verify crosswalks including guest, merged and privileged users without changing accounts. Require confirmed variation/UOM links. Reconcile company, open dates, revenue, shipping, AR, tax, cash, clearing and previous migration identities against invoices, receipts, journals, bank and reconciliation records before declaring empty accounting_matches. Keep existing matches out for accountant review. Compare MP holds and dispatches separately. Never admit historical work automatically.

Run offline with a new directory for each review.

~~~sh
python3 scripts/commerce_history_review.py "$PRIVATE"
python3 scripts/commerce_history_review.py "$PRIVATE" --approved "$DIGEST"
~~~

Review packet.json privately. Compare order counts, line extensions, allocations, outstanding invoices, advances and tender references. Open orders remain drafts. Cancellations retain provenance only in ERP receipts. Refunds require separate original invoice, tax allocation and credit review before draft insertion. Payment drafts are unallocated pending invoice approval. Do not post or reuse a clearing voucher twice.

Only on disposable egress-blocked fixtures, mute emails, stop workers and take before counts. Pass the verified packet and digest to rootedops_commerce.history_drafts.rehearse inside a test transaction. Roll back on error. Exercise Woo orders through the native history fixture with the permanent MU guards installed. Read back IDs, totals, stock, mail, queues and draft fingerprints. After timeout inspect both receipts first, retry identical inputs only, quarantine drift. The offline apply interface requires isolated adapters. No production transport or automatic submission is enabled. Require end-to-end rehearsal and separate authorization before any live import.

Before preview, run `python3 scripts/commerce_history_inventory.py "$CUTOVER_ARCHIVE"` against each prior cutover directory. Feed reconcile() source keys into review.prior_receipts. Inventory both destination history_keys separately using Woo source keys and ERP identity hashes. Any prior hit requires reconciliation. Compare actual Woo metadata and lines against review.json, then follow Commerce Migration Identity to Sales Order and check docstatus, invoice links, payments, returns and GL. A missing draft does not authorize replacement. Preserve failed attempts and document any change of destination. Never erase prior evidence to make a preview pass.

For an independently verified complete prior pair, populate snapshot readback maps and review order prior with verified=true, source_hash (normalized order digest), woo_id, sales_order, payload_hash (original migration fingerprint) and draft_hash (history_drafts.fingerprint of the current draft). Review the original payload, customer, line amounts and dates against both destinations first. This path skips Woo entirely and retains the existing draft Sales Order. Never submit that draft in addition to a historical invoice. Partial pairs, linked invoices or altered drafts require investigation.

### Historical balance and credit decisions

A delivered order awaiting payment needs an independently documented balance_decision of confirmed_outstanding and a balance_evidence reference before invoice preparation. Investigate cash, card and prior journals first. Missing evidence means hold. Reconcile normalized corrections to the preserved raw archive.

After separate recognition and verification of the original invoice, use history_drafts.rehearse_credit only in a muted disposable transaction. Bind the source key, stable refund ID, invoice fingerprint, original line IDs and returned quantities, amount, charges, customer, company, currency and original refund date to an independent review. Require open period confirmation and an empty existing_matches review. Roll back on any mismatch. Only one exact return per invoice is supported. Separate refunds, amount-only concessions and unsupported tax allocations require manual accounting review. Never submit the credit or initiate a gateway refund from this path.
## Clover settlement (staging)

This draft-only procedure is not accepted for live merchant settlement. Use the most detailed available processor funding report or statement; an API
source must have the same merchant, settlement and bank trace evidence. No
merchant-specific funding API or actual export layout was established here.
The manual normalization path does not infer fees from gross less net.

1. Match one funding/deposit reference and bank row (trace/entry ID, date, and
   amount) to the reviewed merchant and currency. If the processor debits fees
   separately, match the separate fee debit and reference.
2. Retain the bank and processor originals privately, and use `sha256sum` on
   the reviewed funding source. Record each actual capture, fee, reversal, or
   classified adjustment. List POS/other Clover sales along with Woo sales
   when the deposit combines channels. Use ERP voucher references for the
   gross already booked per channel. The same ERP voucher may group lines within
   one batch if its GL matches their combined clearing amount. Split vouchers
   spanning batches require review.
3. The draft for a deposit debits Bank for net, debits merchant fee expense
   for actual withheld fees, clears the already-booked gross by channel, and
   records separately classified adjustments. A separately billed fee draft
   debits fee expense and credits Bank against its matched debit. Previously
   posted refund/chargeback clearing amounts reduce the clearing balance of a
   deposit. An unclassified adjustment or unbalanced batch stops.
4. ERP verifies company/currency and posted clearing GL before drafting the
   Journal Entry. Reimports return the same draft by merchant and funding
   reference. Reuse of an underlying bank, funding line or clearing voucher
   across batches stops for review. This path uses a dedicated ERP site and
   leaves the Journal Entry in draft.

Use a private JSON manifest with keys `merchant`, `environment` (`sandbox` or
`live` as source classification), `reference`, `currency`, `source`
(`funding_report`, `merchant_statement` or `verified_funding_api`),
`source_sha256`, `kind` (`deposit` or `separate_fee_debit`), `gross`, `net`, and
`bank` containing `reference`, `date`, `amount` and matching `kind`.
Normalize the private detail to the following columns. When channel clearing
was already posted, give a `DocType:ID` voucher reference.

```csv
kind,reference,channel,amount,erp_reference
capture,synthetic-woo-ref,woo,60.00,Payment Entry:SYN-WOO
capture,synthetic-pos-ref,pos,40.00,Journal Entry:SYN-POS
processing_fee,synthetic-fee-ref,,3.00,
reserve_withheld,synthetic-reserve-ref,,2.00,
```

Configure the reviewed policy with `merchant`, `environment`, `company`,
`currency`, `bank`, `fees`, `clearing_by_channel` and named `adjustments` with
`account` and `side`. Copy the policy into the private staging site setting
`commerce_clover_settlement_pilot` and add `enabled: true` only during the
staging test. Use a staging Accounts Manager credential in a private curl config.

```bash
python integrations/commerce/import_clover_funding.py \
  "$FUNDING_MANIFEST" "$FUNDING_DETAIL_CSV" "$FUNDING_POLICY" "$PRIVATE_ERP_PAYLOAD"
curl --silent --show-error --fail-with-body --config "$ERP_CURL_CONFIG" \
  --header 'Content-Type: application/json' --data-binary "@$PRIVATE_ERP_PAYLOAD" \
  ${STAGING_ERP_URL%/}/api/method/rootedops_commerce.clover_settlement.draft_settlement
```

Expect `message.status: draft` and the same Journal Entry reference on exact
retry. Disable the staging flag after the test. Keep the draft for review.

### Merchant evidence

Provide a redacted **Clover funding/Deposits detail export or processor funding
report for one complete payout**, the **monthly statement page that itemizes
processing fees**, and the **matching bank credit**. Keep stable pseudonyms
consistent across files for merchant, charge, batch, settlement and bank trace.
Retain the funding date, gross, net, currency, each posted fee/refund/chargeback/
reserve/adjustment, and any Woo/POS indicator or transaction reference that ties
to each sale. Include the matching bank debit if fees are billed separately.
Redact account numbers, card data, customer data and credentials. If the merchant
portal provides no batch-level fee detail, include the statement's exact fee
period and any report that associates the statement with funding batches. An
unresolved difference remains for review.

### Funding approval and recovery

Stop after normalization. Independently compare original file checksum, normalized detail, signed clearing movements and proposed accounts with the statement. For live-source evidence also supply bank.transaction (existing ERP Bank Transaction name) and use its transaction_id for bank.reference. Check the canonical Plaid account and existing reconciliation first. Require the unallocated bank movement in the isolated copy. Never create another bank row. Pin the printed digest as review_sha256 in the staging policy only after review, then perform the staging POST above.

Retain the draft ID and revision. Retry identical evidence after timeout. Inspect the journal and receipt before correction. Do not edit, cancel, delete or bypass receipts to force a retry. Route posted corrections through separately reviewed reversal vouchers. Imported history drafts cannot substitute for posted GL. Match a historical Clover payment once by original transaction and posted voucher, regardless of sales channel. Never include cash.

For a later production release require native tests, reviewed site/account mapping, restore and replay proof, independent merchant evidence and an approved change to the staging restriction. Keep automatic submission disabled. Confirm the exact Ecwid billing line, merchant, gateway/API, POS, refund history and funding rights with the provider before any cancellation.

### Returned deposits

Use draft_deposit_reversal only on an isolated staging copy with a posted original funding receipt and a separately evidenced, unallocated returned-deposit bank debit. Verify the new bank transaction ID, date, amount, posted_revision and absence of prior corrections. Independently pin reversal_sha256 using approval(reversal, dict(batch=batch, plan=settlement_plan(batch, config))). The original funding packet and original posting must match. This path reverses the entire original journal including fees. Stop for partial returns, retained fees, differing currency or ambiguous matches. Never change the original allocation or submit the generated draft automatically.
## Distinguishing inventory assignment from handover

MP assignment reserves the physical unit and can mark the movement fulfilled before handover. Check the assignment handoff time, linked box handover time and per-target shipment delivery rows. A ready box with no handover and no targets is still awaiting physical handover. Do not replay a movement to advance the Sales Order. A handover without targets requires dispatch investigation. For pending targets check attempts and errors. For an acknowledged ERP target compare the movement receipt and Commerce Order State quantities. The acknowledgment is stock-neutral and does not advance native ERP delivered quantities. Use MP as physical authority. Verify shipment delivery SELECT access for the restricted worker before rollout.
## Inventory & Commerce Mapping (`catalog_mode=dynamic_reviewed`)

Replaces the fixed 24-product cohort (`ecommerce_id` 62–85) with a versioned,
explicitly reviewed mapping lifecycle shared consistently by stock publication
(`scripts/commerce_stock_publish_local.py`) and production order admission
(`integrations/commerce/production_order.py`).

### Ownership and editorial boundaries

- **MushroomProcess** owns physical inventory, `public.ecommerce` mappings,
  lifecycle state (`074_inventory_commerce_mapping.sql`), reservations, and fulfillment.
- **ERPNext** (`rootedops_commerce` `0.3.11`) owns `Item`, `Item Price`,
  `Commercial Product Content` (canonical public title, short/full description,
  SEO title/description, channel overrides),
  `Commerce Channel Mapping`, and tax classification.
- **WordPress/WooCommerce** (`https://dankmushrooms.net`, ledger site key
  `danks.store`) projects ERPNext content and MushroomProcess stock and retains
  primary public media, storefront layout and media library presentation. Mapping
  activation never writes WooCommerce descriptions or images and nothing
  reverse-syncs WooCommerce into ERPNext. A draft receives ERPNext's content only
  through a reviewed publication request (below); the recurring publisher keeps
  active products' content in line afterwards.

### Cohort bootstrap, dynamic publication, and rollback

1. Apply MushroomProcess migration `074_inventory_commerce_mapping.sql` then
   `075_preserve_disabled_order_holds.sql`. Provision `mp_catalog_operator` and `mp_catalog_worker` with
   `074_catalog_provision.sql` / `074_catalog_verify_roles.sql`.
2. Deploy the current `rootedops_commerce` app.
3. Run `bootstrap_existing_cohort` against the exact existing 24-product
   `orders.json` cohort (`ecommerce_id` 62–85) without altering published stock
   or storefront content.
4. Switch both policies to `"catalog_mode": "dynamic_reviewed"` with the
   [cutover procedure](#move-from-the-previous-publisher). `legacy_24` remains the
   default when `catalog_mode` is omitted; any unrecognized value fails closed.
5. **Consistent fail-closed admission (`dynamic_reviewed`)**: Stock publication
   (`scripts/commerce_stock_publish_local.py`, `integrations/commerce/mp_publication.py`),
   order review (`production_order.py review`), and order admission (`work-once`,
   `cycle`) all require `COMMERCE_LIVE_MP_DSN` and consume the live MushroomProcess
   reviewed cohort without falling back to stale static `orders.json` mappings.
6. **Pause vs Disable**: `pause_sync` temporarily skips stock updates while keeping
   the mapping active for order admission. `disable` marks `disable_pending=true`,
   stops new order admission (`item_disabled` while pending or open orders remain;
   `item_unmapped` once drained), zeros stock atomically via `rootedops_mp_stock`
   (or verifies zero on hidden listings) on readback, and preserves all open orders,
   reservations, and fulfillment history.
7. **Rollback preconditions (NOT automatically safe after dynamic changes)**:
   Switching back to `"catalog_mode": "legacy_24"` is blocked by runtime guards
   (`validate_legacy_24_rollback`) whenever MushroomProcess `074` has diverged from
   the exact 24-product static cohort (`ecommerce_id` 62–85). Before rolling back
   to `legacy_24`, an operator must complete a reviewed reconciliation:
   - Disable every non-legacy mapping (`ecommerce_id` outside 62–85), confirm Woo
     zero-stock/shutdown readback (`disable_pending=false`), and fulfill or resolve
     every open order (`open_order_count=0`) so no active listing or order is orphaned.
   - Resolve any paused (`sync_paused=true`) or `disable_pending` legacy mapping,
     and confirm all 24 legacy mappings (`62..85`) are active with unchanged
     `woo_id`, `sku`, and `source_key` identities (preventing silent reactivation
     of disabled products or stale stock publication).
   - If any legacy listing must remain disabled or non-legacy listings have open
     orders, stay in `dynamic_reviewed` (or pause the stock timer/order cycle
     cleanly) rather than forcing `legacy_24`.
   - A mapping that never reached WooCommerce can never confirm a shutdown by
     readback. Since MushroomProcess `097`, disabling such a mapping completes
     locally with recorded evidence. A mapping disabled earlier stays
     `disable_pending` and blocks this guard (and stock publication in
     `legacy_24`); clear it only with MushroomProcess's reviewed **Clear Stale
     Shutdown** action, which re-checks that it has no remote identity, request,
     sync evidence, orders or claimed shutdown. Do not edit flags, bypass the
     guard or switch catalog modes to work around it.
   - Retain `mp_catalog_*` tables and `mp_catalog_mapping_revisions` as immutable
     audit history; never overwrite active commerce databases with an older dump.

### Storefront visibility and direct purchase links (MushroomProcess `094`)

Operators declare each mapping's WooCommerce catalog visibility (visible, catalog
only, search only or hidden) in Inventory & Commerce Mapping. A hidden product is
an ordinary published Woo product: it is purchasable through a direct
`?add-to-cart=<id>` link, and stock publication, order admission, reservations,
ERP accounting and fulfillment treat it exactly like a visible product. Visibility
does not change the mapping revision, the reviewed cohort or the tax policy packet.

A product outside the fixed 24-product cohort is sellable only in
`dynamic_reviewed` mode. Legacy `legacy_24` mode neither publishes its stock nor
admits its orders.

- **Creation**: automatic processing (below) creates the non-sellable draft
  with the declared visibility (hidden when none is declared) and records the
  visibility it reads back.
- **Reviewed apply**: after an operator saves the intent and chooses *Apply to Woo*,
  automatic processing (below) applies it within about a minute. It verifies the
  product ID, SKU and `_rootedops_source_key`, changes only `catalog_visibility`
  on the parent or simple product and records Woo's readback. A lost response
  leaves the request uncertain; automatic reconciliation reads the product back
  (once per run, up to five attempts) and writes the absolute value again only when the
  readback shows it did not apply. After five attempts the operator checks the
  product and cancels the request from the page.
- **Drift**: `rootedops_mp_stock` reads back each listing's type, purchasability,
  parent status, parent catalog visibility and whether every variation attribute is
  fixed. `mp_publication.py` reports these to MushroomProcess after the stock
  receipt is confirmed. MushroomProcess flags any value that differs from the intent.
  A reporting failure is returned with the publication result and never fails stock
  publication. Stock and editorial publication never write visibility.

Deploy the updated `rootedops-fulfillment.php` mu-plugin for stock-publication drift
reports. Until then, visibility is verified only when a request is applied.

### New products and existing-product links (MushroomProcess `096`)

Operators queue two kinds of request in Inventory & Commerce Mapping. **Request
New ERP + Woo Drafts** asks for new ERPNext and WooCommerce drafts. **Save Link +
Request Verification** asks to verify products that already exist. Neither request
activates a mapping. [Automatic processing](#automatic-catalog-request-processing-mushroomprocess-099)
executes each request within about a minute; the page shows its progress.

**ERPNext Item Groups (MushroomProcess `097`).** The new-product form offers
ERPNext's leaf Item Groups from a snapshot recorded in MushroomProcess, so
Appsmith never holds ERP credentials. The snapshot loads automatically once
processing is enabled and refreshes every 12 hours; **Refresh Lists** on
the page asks for an immediate refresh after Item Groups change in ERPNext. The
page shows when the list was last refreshed and marks it stale after 24 hours.

The read-only ERP credential needs read access to Item Group. An empty, malformed or possibly
truncated (more than 500) list is refused and the previous snapshot stays in use.
MushroomProcess refuses a creation request whose Item Group is not in the latest
snapshot.

Requests run with the restricted `mp_catalog_worker` login and the ERPNext
(Sales Manager API key) and WooCommerce credentials of the `catalog-requests`
role. Each run does three things, in order:

1. **Recover interrupted claims.** A claim older than `--stale-minutes` (default
   15) becomes *uncertain* and is only reconciled.
2. **Process pending requests.**
   - New product: ERPNext comes first. The worker creates or confirms the Item,
     the draft Commercial Product Content and the Item Price, using the
     request's idempotency key. It then looks up the WooCommerce product by SKU
     and checks the product's `_rootedops_source_key`. If no product exists, it
     creates one simple draft with zero stock and the declared visibility. It
     reads the product back and creates the ERPNext Commerce Channel Mapping
     with sync disabled. Finally it records the verified identities in
     MushroomProcess.
   - Existing-product link: the worker reads the WooCommerce product (and
     variation) and the ERPNext Item. The SKU, IDs and Item code must match
     exactly what the operator entered. The source key belongs on the parent or
     simple product, where stock publication checks it. The worker writes a
     missing source key only when the operator confirmed that write. It creates
     a missing ERPNext channel mapping with sync disabled and never changes the
     sync state of an existing mapping.
3. **Reconcile uncertain requests.** The worker searches by SKU and source key.
   It completes the request if the product exists and fails it if not. It never
   creates a product while reconciling.

The worker claims only creation and link requests. Remote shutdowns are settled by
stock publication readback, not by automatic catalog processing.

Outcomes, and what to do in MushroomProcess:

| Outcome | Meaning | Operator action |
| --- | --- | --- |
| Completed | Identities were read back and recorded as verified | Review content, price, tax and visibility, then activate |
| Failed | A definite refusal (for example a WooCommerce 4xx, an ERPNext validation error, a SKU used by another product, or a reconcile that found nothing). Nothing was created in WooCommerce by that step | Read the error, correct the cause, then *Retry Failed Request* or *Abandon Draft* |
| Retry scheduled (uncertain) | WooCommerce or ERPNext may have applied the write, but the response was lost, or a later step failed | Wait; automatic reconciliation checks again each minute (the page shows the attempt). Do not resubmit |
| Reconciliation stopped | Five reconcile attempts gave no definite answer | Search ERPNext and WooCommerce for the reserved SKU and source key, then confirm the check and *Cancel Request* in MushroomProcess; *Retry Failed Request* searches before creating |

A lost response never produces a duplicate. Every attempt searches before it
creates, reconciliation never creates, and WooCommerce rejects a second product
with the same SKU. The worker creates simple products only. For a variation,
create it under its reviewed parent in ERPNext and WooCommerce, then use link
verification. New products remain drafts. Content review in ERPNext, reviewed
publication, tax readiness (the reviewed catalog tax procedure) and activation in
MushroomProcess are separate reviewed steps.

### Editorial content and reviewed publication (MushroomProcess `098`)

Each system owns one part of a product. Edit each part only where it is owned:

| What | Where to edit |
| --- | --- |
| Public title, short and full description | ERPNext Item, **Commerce > Edit Commerce Content**, or the **Commercial Product Content** form |
| SEO title and SEO description | The same ERPNext dialog or form |
| ERPNext publication status (Draft, Published, Retired) | The same ERPNext dialog or form. *Published* approves the content; it does not publish WooCommerce |
| Images, gallery and page layout | WooCommerce product editor (**Woo Admin** link in MushroomProcess) |
| Price | ERPNext Item Price on the reviewed price list. Publication checks that WooCommerce shows the same regular price and never changes it |
| Tax classification | MushroomProcess Inventory & Commerce Mapping, or ERPNext Item **Commerce > Tax Classification** for another effective date. ERPNext keeps the reviews |
| Storefront visibility, mapping, sellability and stock | MushroomProcess Inventory & Commerce Mapping |
| WooCommerce publication | MushroomProcess **Publish & Activate Product**, executed by automatic processing |

The Item dialog and the Commercial Product Content form save through the same
controller: either updates the Item's name and description to match. ERPNext
stores a cleaned copy of formatted descriptions (Stock Settings *Clean Description
HTML*) and the item name when the description is empty; the Item guard compares
in that stored form, so it accepts the content projection and still refuses a
direct edit of the Item description.

**Where SEO appears.** Publication writes the SEO fields to the WooCommerce
product metadata `_rootedops_seo_title` and `_rootedops_seo_description`. The
**RootedOps Commerce SEO** WordPress plugin
(`wordpress/rootedops-commerce/rootedops-commerce.php`) outputs them as the product
page's document title and meta description. When Yoast SEO or Rank Math is active, the plugin
supplies them to that plugin's title and description instead of printing its own tag.
WooCommerce's product editor does not show these fields; view them with the page
source or the SEO plugin's preview. No other SEO plugin is required.

**Hidden products and search engines.** A published product whose catalog visibility is *Hidden* stays
reachable and purchasable by its link. Neither WooCommerce nor Rank Math marks it `noindex`, so search engines may
list it. The plugin can do that. It is off by default; a WordPress administrator turns it on for the site:

```bash
wp option update rootedops_noindex_hidden_products yes   # wp option delete ... turns it off again
```

While it is on, each *Hidden* product page has `noindex` and is left out of the WordPress and Rank Math sitemaps.
*Catalog only* and *Search only* products are unaffected. Nothing is saved on the product: making it visible removes
the `noindex` at once, and a `noindex` that someone chose for the product in Rank Math stays. An explicit *Index*
choice in Rank Math does not override it. Clear any page cache after changing the option. Search engines drop a page
only when they visit it again, so do not also block it in `robots.txt`. This is not access control: do not rely on it
to keep a product private. To check a product, view its page source for `<meta name="robots"` and look for its link in
`/product-sitemap.xml` (Rank Math) or `/wp-sitemap.xml`.

**Publication requests.** The same automatic run processes MushroomProcess publication
and editorial-check requests after creation and link requests:

- **Publication** (part of **Publish & Activate**, or requested separately) reads the ERPNext Commercial Product Content, the ERPNext Item
  Price rows for the Item on `Standard Selling`, and the WooCommerce product. It
  refuses, changing nothing, when the content is not *Published*, the source key,
  SKU, product ID or type differs from the verified mapping, or there is not exactly
  one ERPNext selling price equal to the WooCommerce regular price. Otherwise it
  writes only the title, descriptions, the two SEO metadata keys, status `publish`
  and the declared catalog visibility, reads the product back and requires price,
  tax, stock, images and categories to be unchanged. It never activates the mapping
  or publishes stock.
- **Editorial check** reads the same records and records the comparison without
  writing.
- A lost response leaves the request *uncertain*. The next run repeats the same
  checks; the write sets absolute values, so repeating it has no further effect.
  A run that finds the product already published with the reviewed values
  completes without writing. After five reconcile attempts the request is no
  longer claimed; MushroomProcess asks the operator to check the product and
  cancel it with confirmation.

The ERP user additionally needs read access to Item Price. Publication of a
variation is refused; publish its parent product in WooCommerce.

**Comparing descriptions.** WordPress filters HTML when it saves a description: it removes attributes
such as `contenteditable`, drops some inline styles and escapes loose characters. The stored text is
therefore never byte-for-byte the ERPNext text. Publication, editorial checks and drift reports compare
the content instead: text, links, images, headings, lists, tables and emphasis. A difference in markup
only is reported as *normalized* and counts as equal. Missing or changed content is reported with the first
difference, and publication fails with it instead of trying again.

### Publish and activate in one action (MushroomProcess `105`)

An operator submits a product once with **Publish & Activate Product**. MushroomProcess stores one
authorization with the approved visibility, price, content and classification. Each automatic run then
queues the next existing operation for it: creation or link verification, editorial check,
classification, publication and activation. One run normally completes all of them; the storefront step
waits for the stock publisher's readback. There is no separate daemon and no second request list.
Progress comes from the records of those operations, so an interrupted run continues where it stopped.

- Draft ERPNext content is set to *Published* only when the operator approved exactly that content. If it
  changed since, the page asks again.
- Publication is refused when the price in ERPNext and WooCommerce differs from the approved price.
- A product description from MushroomProcess is used only to create the product. Later edits belong in ERPNext.
- An authorization stops being used after seven days when the product is not active by then.

**Tax classification.** The run reads the available classifications from ERPNext every 12 hours and on
**Refresh Lists**, and an Item's reviews when the page asks for them or after a save. A choice is recorded
by `rootedops_commerce.item_tax_review.record_catalog_classification`, which uses the same validation and
immutable reviews as the ERPNext dialog. The reviewer is the operator's own ERPNext user, found by the
Appsmith email address. That user must be enabled and hold Accounts Manager or System Manager; otherwise
the save fails with that reason. The integration identity cannot review by itself. A later change
that is already scheduled in ERPNext, or a review that changed after the page was loaded, stops the save.

The classification shown on the page is this ERPNext readback, and it is the only product tax decision.
Checkout reads it from ERPNext when a customer buys, so a published product needs no further step. The page's
*Checkout tax enforcement* line describes the optional tax reconciler (`rootedops-catalog-tax.timer`);
checkout does not depend on it.

**Categories and search texts (MushroomProcess `106`).** The run copies the product categories of WooCommerce to
MushroomProcess every 12 hours and on **Refresh Lists**; it only reads them. A new product gets the categories the
operator chose, and its optional search title and description become part of the approved ERPNext content. Categories
of existing products are edited in WooCommerce and never overwritten. Install this RootedOps revision before or
together with migration 106: an older worker refuses to publish content that has search texts.

**Deploy.** Pause catalog processing and the stock publisher, then use the
[release entry point](commerce-release-b.md#8-install-or-upgrade) for the RootedOps revision and migration 105. Deploy the
`rootedops_commerce` app from the same revision before verifying the
[ERPNext identities](identity-and-access.md#erpnext-integration-identities): both catalog identities check
that they can read the classification list. Import the Appsmith export last, then resume both schedules.

### Automatic catalog request processing (MushroomProcess `099`)

Operators manage products entirely in Appsmith (Inventory & Commerce Mapping),
ERPNext and WooCommerce. No terminal step is part of ordinary product
management. Two n8n workflows run the reviewed executors on a schedule through
two authenticated host endpoints; the design and its security boundary are
recorded in the [catalog request execution decision](../engineering/decisions/catalog-request-execution.md).

| Request | Who executes it | Cadence |
| --- | --- | --- |
| New ERP + Woo drafts, existing-product link verification | n8n **RootedOps - Catalog Requests** | every minute |
| Reviewed publication, editorial check | same run, after creation and link requests | every minute |
| Visibility apply (*Apply to Woo*) and its reconciliation | same run, after publication | every minute |
| Publish & Activate, tax classification readback and save | same run; it starts the operations above in order | every minute |
| ERPNext Item Groups and tax classification list | n8n **RootedOps - Catalog Item Groups** | operator request within 5 minutes; otherwise every 12 hours |
| Remote shutdown after *Disable* | stock publication readback (`rootedops-stock-publisher.timer`) | every minute |
| Tax readiness | reviewed catalog tax reconciler (`rootedops-catalog-tax.timer`) | its existing schedule |

Each request has exactly one executor, so nothing is claimed twice. Automatic
processing executes only what an operator saved and confirmed in MushroomProcess;
it never publishes a draft that was not submitted for publication, activates a
mapping only for a submitted **Publish & Activate**, records only a tax classification
that an operator chose, and never changes stock. Every run records a heartbeat in
MushroomProcess. The page shows, for each request: *Submitted*, *Queued*,
*Processing*, *Completed*, *Retry scheduled (attempt n of 5)*, *Needs review*,
*Failed*, *Cancelled*, or *Automatic processing is not running* when no run has
been recorded recently. While a request is outstanding, the page refreshes itself
every 15 seconds for up to 10 minutes; **Refresh Status** reloads at any time
without changing the selected mapping.

**Newly activated products and stock.** In `dynamic_reviewed` mode, stock
publication and order admission read the active cohort from MushroomProcess on
every run, so a mapping becomes eligible as soon as it is activated; no per-product
configuration exists. In `legacy_24` mode only the fixed 24 products are
published, and a new product's activation has no storefront stock effect. Moving
to `dynamic_reviewed` is the one-time reviewed transition in
[step 4 above](#cohort-bootstrap-dynamic-publication-and-rollback); it is not a
per-product step, and it must not be used to bypass a guard.

#### Install and enable (administrator, once per host)

This is deployment work performed by an administrator under the reviewed
deployment procedure; it is not part of product management. Every step is
repeatable: re-running a step that is already complete changes nothing. The
install is **component-scoped and additive**: it writes only the two catalog
components' units, role projections and socket binds, never rewrites another
component's unit and needs no drain of unrelated scheduled workers (postage,
admission, checkout tax and USPS label timers keep running).

1. Apply MushroomProcess migration `099` (MushroomProcess `docs/UPGRADING.md`).
2. Create the two ERPNext integration identities with the
   [ERPNext integration identity tool](identity-and-access.md#erpnext-integration-identities)
   (`catalog-metadata`: Item Group read only; `catalog-requests`: catalog
   creation and linking). The tool stores each credential in the private `.env`
   (`COMMERCE_CATALOG_ERP_READ_AUTHORIZATION`, `COMMERCE_CATALOG_ERP_AUTHORIZATION`)
   and verifies permitted and prohibited operations through the RootedOps HTTP
   client; never paste a credential into the `.env` by hand.
3. Add to the private `.env` (see `.env.example`): `COMMERCE_CATALOG_ERP_ORIGIN`,
   `COMMERCE_CATALOG_WOO_ORIGIN`, two independent tokens
   `COMMERCE_CATALOG_REQUESTS_TOKEN` and `COMMERCE_CATALOG_METADATA_TOKEN`
   (`openssl rand -base64 48`), and the two URLs n8n uses,
   `COMMERCE_CATALOG_REQUESTS_URL=http://<bridge>:8104` and
   `COMMERCE_CATALOG_METADATA_URL=http://<bridge>:8105`, where `<bridge>` is the
   host address of the n8n container's Docker network gateway.
   `COMMERCE_CATALOG_MP_DSN` and `WOO_AUTHORIZATION` are the existing catalog
   settings. Values may be quoted as elsewhere in the `.env`.
4. Plan. The plan reports exactly what the install would write and every
   blocker the install enforces, so a successful plan means the install will
   succeed:

```bash
BRIDGE=172.18.0.1        # the reviewed n8n bridge gateway address
N8N_NET=172.18.0.0/16    # the n8n container network
sudo python3 scripts/deploy_commerce_release_b.py plan --in-place-upgrade --dotenv .env \
  --components catalog-metadata catalog-requests --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"
```

   Read `blockers`, `warnings`, `changes`, `firewall` and
   `unrelated_active_services` (reported, never stopped). Typical blockers:

   | Blocker | Meaning and action |
   | --- | --- |
   | `firewall_rule_missing` | `firewall.commands` lists the exact `ufw allow` rule admitting only the n8n network to the bind address and port; review and add it, then plan again. |
   | `firewall_public_exposure` | other senders can reach the port. With ufw, remove the rule that admits *Anywhere*. On a host that uses nftables without ufw, `firewall.commands` prints a separate table that guards only these ports; review it, add it and make it persistent. It never flushes or replaces existing rules. |
   | `firewall_state_unknown` | the nftables rules could not be read, or contain a match the check cannot interpret (`firewall.undetermined`). Run the plan with `sudo`; review an undetermined rule by hand and state the guard for these ports in plain nftables rules. ufw is not required. |
   | `port_in_use:<addr>:<port>` | another listener holds that address and port; choose a different private `--catalog-bind`. The same port on a different address is allowed (for example checkout tax on `127.0.0.1:8104` and catalog requests on `<bridge>:8104`) and is shown under `other_listeners_same_port`. |
   | `bind_address_not_private` / `bind_address_not_local` | the bind must be a private address configured on this host. |
   | `sandbox_path_missing:<path>` | the runtime checkout is incomplete (for example `erpnext/apps/rootedops_commerce`, which catalog tax checks import). |
   | `selected_component_active` / `selected_component_authorized` | the change would alter an enabled endpoint; disable it first (below), install, then enable again. |
   | `role_environment_requirements` | a required `.env` key is missing; `role_requirements` names it. |

5. Install, then repeat the plan: the second plan reports no changes and a
   second install reports `"no_changes": true`.

```bash
sudo python3 scripts/deploy_commerce_release_b.py install --in-place-upgrade --dotenv .env \
  --components catalog-metadata catalog-requests --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"
```

   The install never starts a socket or writes an authorization
   (`"writers_activated": false`).
6. Recreate n8n so it receives the four variables (`docker compose up -d n8n`)
   and install the workflows. Installation imports new or changed workflows
   unpublished, keeps their fixed IDs, skips unchanged ones (so a published
   workflow stays published), and writes a private rollback export of any
   workflow it replaces. `commerce_release.py` uses `--sudo-docker` automatically;
   omit the option only if the operator already has Docker access. Do not run the
   entire release as root or add the operator to the Docker group:

```bash
python3 scripts/install_n8n_workflows.py --sudo-docker plan
python3 scripts/install_n8n_workflows.py --sudo-docker --backup-dir "$HOME/private-backups/n8n-workflows" install
```

7. Enable each endpoint for exactly the projection you reviewed (the plan's
   `next_steps` name its digest; `catalog-status` reports it as well):

```bash
sudo python3 scripts/deploy_commerce_release_b.py catalog-status --component catalog-metadata
SHA=...  # the reviewed projection_sha256 from the plan or catalog-status
sudo python3 scripts/deploy_commerce_release_b.py enable-catalog --component catalog-metadata \
  --confirm-projection-sha256 "$SHA"
```

   `enable-catalog` checks that the installed units match the checkout, runs the
   endpoint once inside the unit's own sandbox to prove every module imports and
   the projection is complete, writes the authorization, starts the socket and
   verifies `/v1/health`. On any failure it stops the socket and removes the
   authorization again, and reports the failed step. Repeat for
   `catalog-requests`. An [enrolled host](#reboots-pauses-and-restores) keeps
   the endpoint across a reboot. A restore or a changed projection (for example
   a rotated credential) leaves it disabled until it is enabled again.
8. Publish the workflows last, sub-workflow first. Publishing is the explicit
   production enablement:

```bash
python3 scripts/install_n8n_workflows.py --sudo-docker publish \
  --workflow-id RoCatOutcomes001 --workflow-id RoCatMetadata001
# Confirm the page shows a fresh Item Group list, then:
python3 scripts/install_n8n_workflows.py --sudo-docker publish --workflow-id RoCatRequests001
```

   The tool refuses to publish a dispatcher before **RootedOps - Catalog Run
   Outcomes**. A running n8n schedules a workflow published from the command
   line within a few minutes; the first scheduled execution appears in the n8n
   execution list without a manual run.

**Optional: refresh lists on demand.** Without this step, **Refresh Lists** in
Inventory & Commerce Mapping waits for the next scheduled run. **RootedOps - Catalog
Lookup** runs the queued refresh within seconds. It accepts no parameters, executes no
catalog request and uses the two endpoints enabled above.

1. Import it. It is not part of the default installation because it needs a credential:

```bash
python3 scripts/install_n8n_workflows.py --sudo-docker --workflow "n8n/RootedOps - Catalog Lookup.json" install
```

2. In n8n, create a **Header Auth** credential used only for this webhook, with a new
   random value, and select it in *Webhook - Catalog Lookup*. Without one, n8n refuses
   every call.
3. Publish it: `install_n8n_workflows.py --sudo-docker publish --workflow-id RoCatLookup00001`.
4. Enter the same credential in the Appsmith datasource `mushroomprocess-catalog-lookup`
   (MushroomProcess `appsmith/datasources.json`).

Importing a newer export of this workflow removes the selected credential and unpublishes
it; repeat steps 2 and 3. To stop on-demand refreshes, unpublish it: the page then uses the
scheduled run. It saves no execution data, because the incoming request holds the
credential. ERPNext refreshes are recorded in MushroomProcess, where the page shows failures.

**Reading the n8n execution list.** Successful, failed and manual executions are
kept (pruned by `EXECUTIONS_DATA_MAX_AGE` and `EXECUTIONS_DATA_PRUNE_MAX_COUNT`).
Each dispatcher execution ends on one named node and records the outcome in its
custom data:

| Last node / outcome | Execution status | Meaning |
| --- | --- | --- |
| *Idle - Nothing Queued* / `idle` | success | the endpoint ran and nothing was queued |
| *Execute - Record Run Outcome* / `processed` | success, or error when a request needs attention | requests were settled; the sub-workflow lists them |
| *Backoff - Refresh Retry Not Due* / `backoff` | success | the last Item Group refresh failed; its retry is not due yet (the page keeps reporting the failure) |
| *Busy - Previous Run Still Active* / `busy` | success | the previous run of the same endpoint is still running |
| `disabled` | error | the endpoint is not authorized; enable it or unpublish the workflow |
| `failed` | error | an unreachable endpoint, rejected token or failed run, with the reason |

Executions hold only the endpoint's sanitized response; the bearer token is an
environment expression and never appears in stored data.

Health: `curl -s -H "Authorization: Bearer $TOKEN" "http://$BRIDGE:8104/v1/health"`
reports whether the endpoint is authorized and configured, without values.

#### Disable, restore and roll back

- **Pause processing**: `python3 scripts/install_n8n_workflows.py --sudo-docker unpublish
  --workflow-id RoCatRequests001` (or unpublish in the editor). Requests stay
  queued and the page reports that automatic processing is not running.
- **Disable an endpoint**: unpublish its workflow, then
  `sudo python3 scripts/deploy_commerce_release_b.py disable-catalog --component
  catalog-requests` stops the socket, waits for a running request to finish (up
  to five minutes) and removes the authorization. MushroomProcess's claim fences
  and reconciliation cover an interrupted request.
- **Change configuration or rotate a credential**: unpublish, disable, plan,
  install, enable with the new projection digest, publish (steps 4–8).
  A plan of the [release tool](commerce-release-b.md#8-install-or-upgrade) lists
  components that still use an earlier credential. For an authorized one
  (`settings_to_renew`) the upgrade itself
  [renews it](commerce-release-b.md#changed-settings-during-an-upgrade); you can
  use that instead of these steps. One that is installed but not authorized is
  listed under `credentials_to_renew`. `enable-catalog` refuses a projection that no longer
  matches `.env`.
- **Backup**: the backup writer fence stops the two sockets and waits for any
  running request to finish before capture, then restarts only sockets that were
  running.
- **Restore or rebuild**: authorizations are not restored, so endpoints answer
  *disabled* and make no remote write until an administrator enables the
  restored environment (step 7). Run `verify --after-restore` of the
  [identity tool](identity-and-access.md#erpnext-integration-identities) before
  enabling. Restored n8n workflows may still be published and record failed
  *disabled* runs until then; unpublish them if processing stays off.
- **Roll back the release**: unpublish both dispatchers, disable both
  endpoints, and re-import a workflow from its private rollback export if
  needed. The CLI executors below remain available. MushroomProcess 099 is
  additive; the earlier Appsmith export works with it.

#### Diagnostics (administrators)

The command-line executors remain for diagnosis and for isolated rehearsal; they
use the same code paths and fences and need no change to run alongside automatic
processing, since MushroomProcess claims each request once. They are not an
operator procedure.

```bash
# Preview creation, link and publication work without keeping any change.
python3 scripts/commerce_catalog_requests.py --config /run/credentials/catalog-requests/catalog.json
```

## Variable products (product families)

Operators define families and enrol combinations in MushroomProcess (**Inventory & Commerce Mapping**). The catalog
request worker creates the parent `MPF-<KEY>`, its non-sales ERPNext anchor Item and content, and each variation.
The existing ERPNext integration identity and its permissions are unchanged, and no workflow, timer or service is
added.

Before publishing the first family:

- In WooCommerce, keep **Hide out of stock items from the catalog** off, so approved variations without stock stay
  visible and cannot be bought.
- Check the theme shows the native variation selectors.
- Publish one variation, then confirm on the storefront the option lists, price, tax at checkout and that the
  parent's text is the family's text.

Check how the store taxes before the first family:

- The catalog worker creates the parent as **not taxable**, and WooCommerce gives every variation its parent's tax
  status. With dynamic Colorado tax (`ROOTEDOPS_CO_DYNAMIC_TAX`) the cart is made taxable and nothing needs doing.
  Without it, set the parent's **Tax status** to **Taxable** in WooCommerce; checkout refuses the order until you do.
  Do not apply a tax reconciliation change to a variation: WooCommerce ignores it.
- Checkout tax needs **High-Performance Order Storage** (WooCommerce, Settings, Advanced, Features). With the older
  post-based storage a new checkout order has no modification time, and the tax service refuses it.

A combination that already exists in WooCommerce is linked with link verification, not created again. To withdraw
a family, set the parent to Private and pause sync for its variations. Do not delete products that have orders.
After a restore or an interrupted publication, use **Check WooCommerce Again**; do not create the product by hand.

### Deploy

Both pull requests must be merged first: `commerce_release.py` installs the ERPNext app from `main` only. Run as the
deployment user from the two production checkouts. Every step needs the operator's approval for this installation.

1. Record both checkout revisions and the installed Appsmith application, take a backup and verify it can be restored.
2. Pause the writers. Note which were running; resume only those.

```bash
for c in admission stock catalog-requests catalog-metadata; do
  sudo python3 scripts/deploy_commerce_release_b.py hold --component "$c"
done
```

   On a host that was never [enrolled](#enroll-a-host-once), stop the matching units instead.
3. Pull both checkouts, then review and apply the plan as in
   [Install or upgrade](commerce-release-b.md#8-install-or-upgrade). It backs up MushroomProcess, applies the pending
   migrations (115 and 116 among them), updates the ERPNext commerce app and the WordPress plugin
   `rootedops-fulfillment.php`, and runs the role checks.

```bash
git -C ../mushroomprocess pull --ff-only origin main
git pull --ff-only origin main
python3 scripts/commerce_release.py plan
python3 scripts/commerce_release.py apply --confirm-plan-sha256 "$PLAN"
```

4. As the MushroomProcess database owner, re-run `schema/pgsql/operations/074_catalog_provision.sql` and
   `schema/pgsql/ops/commerce_role_grants.sql` with the installed role names.
5. [Provision the administrator permission](#administrator-permission).
6. Import the Appsmith export named by the plan, check the datasource bindings and publish. Open **Inventory &
   Commerce Mapping** and **Culture Preparation** and only read.
7. Resume what you paused with `deploy_commerce_release_b.py resume --component …`, then run
   `python3 scripts/commerce_release.py verify`.

No step above creates a family, a culture specification, stock or a store product.

### Administrator permission

Changing families and culture specifications needs `settings.write`; packaging and fulfillment do not. Migrations
grant it to nobody. The database owner grants it per person, with the address that person signs in to Appsmith with:

```sql
SELECT public.mp_setting_grant_admin('<Appsmith user email>');
SELECT public.mp_setting_revoke_admin('<Appsmith user email>');  -- to take it back
```

The database trusts the identity that Appsmith sends, so limit who can edit the Appsmith application and who can use
its datasources. Choosing the tax classification additionally needs an ERPNext user with **Accounts Manager**.

### Retire the old culture listings

Only after the new listings are accepted on the storefront, and only listing by listing:
[retirement and its read-only preflight](lc-listing-retirement.md).

### Roll back

1. Set published family parents to **Private** in WooCommerce. An earlier plugin refuses stock updates for these
   variations, so they must not stay on sale.
2. Disable culture specifications. Fulfil or cancel orders that hold flask volume.
3. Pause the same writers, restore the previous Appsmith export and the previous RootedOps revision, and refresh the
   ERPNext app and WordPress plugin from it. `commerce_release.py` does not go backwards; use each component's own
   procedure.
4. Keep the database migrations. `schema/pgsql/rollback/116_lc_package_to_order.sql`, then `115_product_families.sql`,
   remove them only while no flask hold, preparation record or storefront variation exists.

Restoring the MushroomProcess dump discards everything recorded since and needs a separate decision.

## Recurring Commercial Catalog Publication (`#86`)

`scripts/commerce_catalog_publish.py` projects approved (`publication_status = "Published"`) ERPNext `Commercial Product Content`, `Item Price`, commercial identifiers (`SKU`/`GTIN`), and explicit `Commerce Channel Override` fields to reviewed WooCommerce products and variations without touching WordPress imagery, physical stock, reservations, orders, or draft visibility.

1. **Initial reconciliation & reviewed backfill (read-only first):**
   - Export private ERPNext and WooCommerce (`context=edit`) snapshots and run `python3 scripts/commerce_catalog_publish.py reconcile --erp <erp.json> --woo <woo.json> --site-key danks.store --output <plan.json>`.
   - Blank ERPNext fields never overwrite non-empty WooCommerce content; they appear in `backfill_plan` with a deterministic `approve_digest`. Newer WooCommerce edits (`woo.date_modified_gmt > erp.modified`) are preserved as `conflict_review` until explicitly resolved (`use_erp` or `backfill_erp`).
   - Apply reviewed backfill in ERPNext via `rootedops_commerce.catalog_publication.apply_reviewed_backfill` with matching `approve_digest` and `idempotency_key`.
2. **Dry-run & supervised recurring publication:**
   - Run `python3 scripts/commerce_catalog_publish.py publish --erp <erp.json> --woo <woo.json> --ledger <pub.sqlite3> --lock <catalog-editorial.lock> --output <report.json>` (read-only by default).
   - Set `COMMERCE_EDITORIAL_ENABLED=1` and supply `MP_CATALOG_WORKER_DSN` through the restricted worker projection only after mapping activation. Enable `--apply` only after operator approval with private `WOO_CATALOG_CONSUMER_KEY` / `WOO_CATALOG_CONSUMER_SECRET` and `--shop-origin`. Each chunk verifies exact `context=edit` destination readback and records durable receipts; interrupted runs resume cleanly on restart.
   - Keep `catalog-editorial.lock` separate from the stock publisher lock (`woo-stock.lock`).
3. **Rollback:**
   - Stop/disable any scheduled catalog publication timer and preserve the SQLite receipt ledger (`pub.sqlite3`) and ERPNext `Commerce External Receipt` history for forensic diffing. Existing WooCommerce storefront imagery, stock quantities, and order intake continue unaffected.
   - See [Recurring Commercial Catalog Publication acceptance](../engineering/acceptance/recurring-catalog-publication.md).

## Google Shopping & Meta Commerce Feeds (`#155`)

Replacement WooCommerce-compatible feeds for Google Merchant Center, Google Shopping, Facebook Shop, and Instagram Shop are generated from authoritative ERPNext commercial data, MushroomProcess-derived availability, WordPress public media (`https://dankmushrooms.net`), and verified product/variation identities via `scripts/commerce_channel_feeds.py` without purchasing paid plugins or introducing a second stock authority.

See [Google Shopping & Meta Commerce Migration Plan](google-meta-commerce-migration.md) for the consolidated operator asset inventory checklist, legacy Ecwid feed parity diffing, Pixel/CAPI `content_ids` alignment verification, anti-conflict phased cutover, and rollback procedure.

## Recover an order whose MushroomProcess target already applied

Use the deployed order pilot launcher with its existing private configuration. Inspect `status --order-id` and `ledger --order-id` first. Match the authenticated receipt digest, the current Woo revision, the recorded MushroomProcess event, existing reservations and ERP state. A hold is distinct from a confirmed reservation, inventory assignment or handover. Resolve newer events, cancellations and contradictory destination evidence before retrying.

In an approved maintenance window, if the selected receipt is dead, use `replay --order-id <order-id> --event-id <sha256>` to requeue the same receipt. Use `work-once --order-id <order-id> --event-id <sha256> --tax-quote <reviewed-private-file>` to recover a pending receipt whose MushroomProcess target already applied and ERP target remains unfinished. The worker verifies the exact applied event and revision and preserves its existing hold. It uses the existing ERP source key and draft fingerprint to recover documents after an uncertain response. Check the returned receipts and query both destinations again. A processed attempt alone does not establish success.

Native preflight fills in and calculates an unsaved Sales Order using ERPNext's pricing methods. It does not test insert or submit hooks. Staging revalidates current policy and checks after insertion in the ERP request transaction. Keep manually approved financial treatment and document submission separate. For no-payment orders use the reviewed stock-neutral Sales Invoice and the existing zero-balance evidence step before assignment. Never substitute a Payment Entry for that step. If recovery fails, preserve both target receipts and the hold while investigating. Restore only the corresponding application and worker source during rollback. Keep the ledgers and holds intact.

## Admission and tax coverage review

Run the existing production order launcher with `admission-status --order-id <order-id>` to read the earliest unresolved prerequisite from the inbox and MushroomProcess. The status includes the authenticated receipt revision, current target work and financial references. It does not authorize physical assignment. The fulfillment workspace still enforces its own eligibility and shipping checks.

From the ERP installation owner account, run `scripts/commerce_tax_coverage.py` with the private site configuration, full approved classification policy and a protected list of Item codes from the currently reviewed catalog. The default mode reports coverage without changing classifications. Resolve conflicts, blocked POS items and unexpected installed entries before approval. For a new Item use a separately approved extension with the exact Item, class, reviewer and review reference. After separate approval apply the exact reviewed digest and repeat coverage after restore and before enabling an expanded catalog. For freight, use the exact Item configured in `commerce_order_shipping_item` and a separate extension with `tax_class: shipping`, `reviewed_by` and `review_reference`. The audit automatically requires this Item and checks the enabled ERP channel policy uses the same identity. Confirm the Item is enabled, non-stock and has no variants. The worker draft policy must use that same Item. Run the same command with `--check` after approved application and after restore. It exits nonzero on gaps or drift. The classification carries no taxability decision.

The existing loopback or private-bridge operator service exposes admission status, guided business decisions, and bounded retries to an authorized server-side proxy when private order configuration enables `operator_admission_enabled` (or when running the standalone `operator` listener on `172.18.0.1:8103`) and the private projection supplies a distinct `COMMERCE_ORDER_OPERATOR_TOKEN` (plus optional separate `COMMERCE_ORDER_DECISION_TOKEN` for decision mutations). Keep tokens in the server datasource only; never route the endpoint to public callers or put credentials in browser code.

- `GET /operator/admission/<order-id>` returns redacted status including one of five operational states (`processing`, `decision_required`, `ready_for_fulfillment`, `automatic_retry_pending`, `administrator_review_required`), exact order identity and current revision/receipt digest, redacted monetary and coupon amounts, typed blocker explanation, applicable reviewed policy, required evidence, proposed accounting consequences, and allowed decisions. Passing the signed-in operator email in `X-Operator-Actor` lets the server compute `actor_authorized` without exposing the delegated actor list to the browser.
- `POST /operator/admission/<order-id>/retry/<receipt-sha256>` with an empty body queues only the latest dead receipt with MP applied and ERP unfinished (or final routine finance retry) without running ERP targets synchronously.
- `POST /operator/admission/<order-id>/decision` records a durable, audited operator decision in `commerce_operator_decisions` (bound to exact order identity, revision, receipt digest, commercial digest, policy identity/version, actor, delegated roles, timestamp, reason, and optional reference) and atomically requeues the receipt for automatic background resumption by the existing admission cycle (`rootedops-order-admission.timer`). Decision mutations NEVER trust browser-provided actor names, emails, or role labels as proof of authorization: callers must authenticate with either an actor-bound server token (`COMMERCE_ORDER_ACTOR_TOKENS_FILE`) or a distinct `COMMERCE_ORDER_DECISION_TOKEN` paired with an HMAC-SHA256 server-signed identity assertion (`X-Operator-Verified-Actor`, `X-Operator-Verified-Timestamp`, `X-Operator-Verified-Signature` using `COMMERCE_OPERATOR_IDENTITY_KEY`). Server-side delegated authorization (`guided_decisions.authorities`) enforces role checks (owner/accounting/fulfillment manager) and rejects unverified or spoofed actors (`403 Forbidden`), browser-supplied role fields (`400 Bad Request`), stale order revisions (`409 Conflict`), and conflicting decisions (`409 Conflict`), while treating identical retries idempotently (`200 OK`). Hard-stop blockers (contradictory payment evidence, unsupported tax, refunds, fees, unmapped/disabled items, insufficient stock, commercial drift, and over-ceiling holds) never offer an approval action.
- During the background admission cycle, the worker signs the approved decision with `COMMERCE_CHANNEL_TAX_EVIDENCE_KEY` and sends it to ERPNext (`stage_order` and `zero_balance.attach`/`read_routine_zero_balance`), which independently verifies the HMAC signature and ERPNext `commerce_routine_order.guided_decisions` policy before submitting the stock-neutral zero-balance Sales Invoice (never creating a Payment Entry) and confirming the MushroomProcess reservation.

To initialize or upgrade the inbox database schema with `commerce_operator_decisions` and the `SECURITY DEFINER` RPC `public.commerce_operator_record_decision(jsonb)` on the canonical `/home/dankmushrooms/RootedOps` installation without touching existing receipts or granting table-level write privileges on `commerce_delivery`, run `production_order.py init` using `/home/dankmushrooms/RootedOps/.commerce-venv/bin/python` against the dedicated inbox database, then grant only `SELECT` on `public.commerce_operator_decisions`, `SELECT (payload, raw_body)` on `public.commerce_inbox`, and `EXECUTE` on `public.commerce_operator_record_decision(jsonb)` to the reviewed operator inbox role. Existing historical `gift_only` policies and per-order `commerce_live_approve.py` commands remain preserved for backward compatibility.

For a reviewed free order, use `commerce_live_approve.py zero-review` with the exact order ID, current authenticated review digest, accounting treatment and review reference. After separate accounting submission, select the reviewed invoice with `zero-invoice`, the same digest and exact invoice name. These commands record approval only. The existing ERP attachment validates the current event, the submitted order and the stock-neutral invoice before issuing zero-balance evidence.

### Tax calculation ownership

For individual reviewed orders, use the existing private destination quote and
exact receipt. Managed commerce should use a reviewed external calculation
provider or native ERPNext templates for known physical sale locations. Carry
the source and revision, provider transaction reference, line allocations,
freight, fee disposition and approved liability mappings into ERP review.
Use the signed checkout policy below only for explicitly approved cohorts.
Its address resolver and rate policy are optional checkout components.
A new provider integration needs its own authenticated evidence binding and
checkout-to-ERP reconciliation before routine posting is approved.

### Channel-owned checkout tax evidence

ERPNext remains the authority for Item tax classes and approved tax policy.
WooCommerce executes the approved checkout policy. The order worker verifies
the signed order and binds its allocations to a reviewed policy ID, effective
window, full destination-address reference, separately reviewed jurisdiction
record, approved class/rate IDs, and ERP tax-liability mappings. ERP validates
the same policy, amount allocations and exact draft total before storing the
checkout evidence with the order revision.

The development path is available through the existing `work-once` invocation
when its private `channel_tax_policy` is enabled and no explicit legacy quote
file is supplied. ERP must have a matching `commerce_channel_tax_policy`,
its existing `commerce_tax_item_class_map`, and an identical dedicated
`commerce_channel_tax_evidence_key` injected into the worker as
`COMMERCE_CHANNEL_TAX_EVIDENCE_KEY`. The authority publishes the approved
policy to both servers. Keep full address/jurisdiction evidence in protected
storage and use references in the policy and receipts. The policy needs
`version: 2`, `enabled`, `policy_id`, `site_key`, `valid_from`, `valid_through`,
`address_basis: shipping`, `shipping_item`, approved coupon codes, approved ERP
Item classes and reviewed address records. Each record binds its evidence ID
and validity window, shipping methods, classifications with their expected Woo
rate IDs, zero-tax reason where applicable, and the approved liability account,
jurisdiction level and decimal-string `rate_percent` for each rate ID. Use
`method_id:instance_id` for the exact Woo implementation, and record each rule's
`rounding` (`line` or `subtotal`) and `source_references`, `freight_review_reference` and `retail_delivery_fee`
disposition and review reference. See the
[versioned policy requirements](../engineering/specifications/commerce.md#checkout-tax-policy-v2)
for approval scope. Use version 2 for new cohorts. The verifier retains version
1 compatibility for previously reviewed configurations.

This scope supports tax-exclusive USD checkout evidence. Pickup, local
delivery methods with different sourcing, inclusive pricing, unreviewed
destinations, unexpected fees and tax allocations that cannot be reconciled
remain cases for review. A zero-net line does not establish the tax treatment
of the product. Retail delivery fees need their own reviewed treatment.

#### Routine financial policy

Keep the routine order settings absent or disabled until operator approval.
Use the same channel tax policy document in the worker and ERP, including
the approved checkout class and liability mapping. The ERP checks its digest
on every routine admission. Roll out a policy revision as a coordinated
change and put old checkout evidence into review when the original policy is
no longer active.

The existing `cycle` worker has a separately enabled `routine_order_policy`
branch. It requires a reviewed intake cutoff, enabled automatic capture,
the read-only Clover merchant identity, and approved ERP company, price list,
guest Customer, clearing account and tax policy. ERP additionally checks its
own enabled `commerce_routine_order` policy and tenant. Set the same routine
`policy_id`, `version: 1`, tax policy ID and merchant in both configurations.
Set effective dates, the maximum paid total and
`posting_date_basis: same_utc_checkout_and_paid_day` in ERP. The worker only
accepts that date basis. The reviewed checkout date must have an active fiscal
year and pass native posting restrictions. A cross-day capture needs review.

For an approved promotional zero balance, configure `zero_promotion` in ERP
with an enabled flag, review reference, approved coupon codes and Item list,
and a maximum discount. Require the signed commercial digest and recorded
checkout policy. The routine path can submit a zero-value stock-neutral
invoice and does not create a payment. Owner distributions remain individually
reviewed. Do not use a promotional coupon for personal distributions.

The worker verifies the durable ERP receipt and native financial documents
before confirming the MP reservation. Retry uses the same business identity.
Send policy, tax evidence, revision, refund and remote-effect discrepancies
to review. Disable routine admission on both servers to stop new automatic
posting. Keep evidence, inventory history and financial documents. Use the
reviewed reconciliation path for open exceptions.

#### Address resolution contract

The optional `address_resolution` tax-policy section enables geographically
reviewed profiles for new checkout addresses. Configure the approved provider
identity, dataset revisions, and profiles keyed by the sorted complete set of
`level:id` identifiers joined by `|`. Each profile includes the country and
state plus the existing effective dates, class, rate and liability mappings.
Existing explicit address overrides remain supported.

The Woo `rootedops-jurisdiction.php` MU plugin is mounted by the tracked
WordPress Compose and checked by `dank-wordpress-mu-preflight.sh`. It stays
inactive until a server-side callback supplies enabled configuration through
the `rootedops_jurisdiction_configuration` filter. The classic and Store API
checkout hooks write `rootedops_jurisdiction_v1` order metadata. Match the
worker and ERP policy ID and digest. The producer configuration contains
`enabled`, `site_key`, `policy_id`, `policy_sha256`, `valid_from`,
`valid_through`, `provider`, `datasets`, an array of allowed `profiles`
keys, a dedicated `signing_key`, and `lookup`. Project the signing key from
protected WordPress configuration and as `COMMERCE_JURISDICTION_EVIDENCE_KEY`
in the worker. Keep it separate from the Woo webhook and worker-to-ERP keys.

The `lookup(address, day)` callback takes the six normalized address fields,
including the unit when supplied, and the UTC order date. Return
`match: exact` only when the provider confirms one full-address match for that
date. Include `matched_address_ref` from the confirmed full address,
`provider`, `dataset`, `record_id`, and `jurisdictions` as a complete
array of `{level, id}` entries. Use opaque provider identifiers. Retain the
provider response in protected storage with appropriate retention and access
control. Leave the order in destination review if a match or scope cannot be
established. Review a changed destination using its new authenticated checkout
revision. ZIP and rate totals are insufficient address evidence.

Colorado SUTS GIS is the preferred candidate for Colorado geography. The
operator must register in SUTS, sign in, choose **Sales Tax Rates → GIS API
Key**, select the business and obtain the API method documentation from the
same screen. Share a sanitized contract and an approved synthetic test
environment with the implementer. Confirm authentication, supported use,
full-address and unit matching, boundary IDs, effective-date behavior,
dataset revision, response retention, quota and failure semantics before
implementing the HTTP adapter. Use a bounded timeout and confirm tests for
ambiguous, unmatched, inaccessible and expired results in isolation. The
public GIS page supplies the registration path. The authenticated method
contract and test access are an external dependency for this release.
[Colorado GIS API instructions](https://tax.colorado.gov/GIS-API)

Use the existing restricted admission GET to display `next_step` and the
optional `review_action`. Use the review action to locate the source issue
before any scoped retry. Unmaterialized tax holds continue to use the
admission worker's existing receipt lifecycle. The protected retry endpoint
keeps its existing scope for receipts already applied to inventory.

#### Pre-payment tax verification

This opt-in extension of channel evidence v2 covers USD orders in reviewed shipping
and Colorado pickup cohorts. WooCommerce calculates and displays the checkout
totals. The private verifier checks those totals and line allocations against
effective-dated tax and fee policy before the Woo checkout path can call the
gateway or finish a free order. It writes a five-minute, same-UTC-day proof bound
to the merchant, policy and exact Woo facts. Review late or asynchronous capture
and accelerated routes separately before enabling them. The worker checks the
proof against the paid webhook, and ERP independently checks its signature,
reviewed calculation and liability accounts. Earlier v2 policies do not require
this proof.

Use these private policy fields in addition to the existing v2 fields.

- Set `prepayment_required` to true and `merchant_id` to a stable merchant code.
  Share the exact policy with the verifier, worker and ERP. The signature key is
  distinct from the Woo webhook, resolver, worker-to-ERP and payment keys.
- For `coupon_funding`, list each reviewed seller-funded offer with the value
  `seller`. Preserve the public promotion accounting scope in ERP. The ordinary
  verifier does not activate the owner-distribution worker.
- Use `pickup` keyed by exact Woo method and instance. Include the approved
  Colorado origin with its physical address, source references, class/rate rules,
  dates and independently reviewed fee result. Verify Woo selects the same
  physical origin and that the pickup charge is zero.
- Use `no_collection` keyed by approved US state, excluding Colorado and Alaska
  in this release. Each entry requires `determination: reviewed_no_obligation`,
  `covers_local_obligations: true`, a review reference and dates covering the
  current determination, reviewed shipping methods and independent fee decision.
  Exclude ZIP/state and special-destination exceptions from the approved service
  area. Review merchant presence and history even where a state has no general
  sales tax.
- A `zero_consideration` entry can authorize a full-zero shipment without local
  rates. Include an explicit state, review reference, effective dates, allowed
  shipping method, dated authorities and independent fee outcome. Any positive
  merchandise or freight consideration requires its applicable rule. For every
  branch link Items to the reviewed Woo catalog. Fees payable at checkout
  require an additional fee-accounting integration before activation.
- Use `freight_policies` for shared optional separately stated freight treatment.
  Require `treatment: optional_separately_stated_exempt`, the exact resolved
  profile keys and Woo methods, the authority reference and the approved pickup
  offer record. Each covered profile points to that policy by `freight_policy`
  and omits a competing freight rate class. A shipping profile that includes a
  self-collecting city needs separate municipal authority before it can join.

For the sanitized installed capability inventory, run this one command on
the authorized Woo host or a controlled clone using the actual canonical
WordPress hostname. It reports active plugin versions, selected tax settings,
coupon mode, checkout page type and shipping-zone pickup methods. It reports
whether the resolver and verifier filters are registered without reading
their returned configuration. Confirm coverage across zone precedence and
through checkout, including the shipping-zone catchall and Blocks pickup.

```sh
docker compose --env-file "$PRIVATE_ROOTEDOPS_ENV" -p "$REVIEWED_WP_PROJECT" -f docker/docker-compose.dank-wordpress.yml run --rm --no-deps -T --volume "$PWD/scripts/commerce_woo_tax_preflight.php:/tmp/rootedops-woo-tax-preflight.php:ro" dank-wordpress-cli eval-file /tmp/rootedops-woo-tax-preflight.php "$REVIEWED_WOO_HOST"
```

For the official Colorado GIS directly, set `co_ttr_resolver` to `true`
in the private verifier JSON. Omit `resolver_broker_url`. In the reviewed
address-resolution policy use provider `co-ttr` and allow
`co-ttr-current-v1` as the adapter identity. Create profiles only from
reviewed exact-address evidence. A profile key is the sorted
`level:id` pairs joined with `|`, using the identifiers reported by the
probe. Use the general-merchandise classification (1) to verify the
jurisdiction profile itself. The checkout path uses that profile's independently
reviewed class, freight, fee and liability rules. It sends the shipping
address to GIS over HTTPS and makes a new call when resolution is needed.

For an isolated public-address probe, open a new protected dotenv and enter
`COMMERCE_CO_TTR_API_TOKEN` as a single unquoted assignment using the editor.
Keep shell tracing off. The probe reads the file directly.

```sh
umask 077
install -d -m 0700 .private
probe_env=.private/co-gis-probe.env
if [ ! -e "$probe_env" ]; then
  (set -C; : > "$probe_env")
fi
chmod 0600 "$probe_env"
"${EDITOR:-vi}" "$probe_env"
python3 integrations/commerce/co_ttr.py --env-file "$probe_env" --street '1200 11th Ave' --city Greeley --zip 80631 --classification 166
python3 integrations/commerce/co_ttr.py --env-file "$probe_env" --street '1777 Broadway' --city Boulder --zip 80302 --classification 166
python3 integrations/commerce/co_ttr.py --env-file "$probe_env" --street '450 S Parish Ave' --city Johnstown --zip 80534 --classification 166
```

For geography and rate cross-checks, rerun each civic probe with
`--classification 1`. The probe outputs only tax rows, location code,
classification, the observation date and response digest. If a normalized
street spelling differs, retry with the verified official spelling for that
public building. Obtain operator review of the provider response coverage and
permitted handling of merchant customer addresses before checkout activation.
Public probe locations are [Greeley City Hall](https://greeleyco.gov/contact-us),
the [Boulder Municipal Building](https://bouldercolorado.gov/locations/penfield-tate-ii-municipal-building)
and [Johnstown Town Hall](https://johnstownco.gov/DocumentCenter/View/1451/RFP---CMAR-for-Senior-Community-Center?bidId=).

If using a private resolver broker, configure only an explicitly approved
`resolver_broker_url` for HTTPS POST and provide its separate bearer token.
The normalized request contains `address` with the six Woo shipping fields
and `effective_date`. Require a single exact match and a response with
`effective_date`, `match`, `matched_address_ref`, `provider`, `dataset`,
`record_id` and the complete jurisdiction set. The broker must use the
authorized published API contract and retain authority proof under the
applicable terms. No cross-request lookup cache is used. Timeouts, stale
datasets and ambiguous responses stop the affected route. The signed
order proof is retained for verification and has no use as a future rate
cache. The resolver does not depend on USPS address validation.

After operator approval and isolated acceptance, install the checkout verifier
on the reviewed RootedOps host. Use the same pinned source installation as
the finance-worker procedure. The verifier needs no database, ERP write, carrier
or merchant payment credentials. For ERPNext it uses the read-only catalog identity described in
[Products at checkout](#products-at-checkout).

```sh
sudo install -m 0644 config/systemd/rootedops-checkout-tax.service /etc/systemd/system/rootedops-checkout-tax.service
sudo install -m 0600 "$REVIEWED_CHECKOUT_CONFIG" /run/rootedops/commerce-checkout-tax.json
sudo python3 /home/dankmushrooms/RootedOps/scripts/commerce_order_worker_env.py checkout-tax /home/dankmushrooms/RootedOps/.env /run/rootedops/commerce-checkout-tax.env
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/rootedops-checkout-tax.service
```

The private verifier config contains `channel_tax_policy`, the `mappings`
recorded when the policy was installed, and the optional direct GIS switch or
broker URL. Do not add products to it; see [Products at checkout](#products-at-checkout). Project `COMMERCE_CHECKOUT_TAX_TOKEN`,
`COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY` and, when used, the resolver key and
`COMMERCE_CHECKOUT_RESOLVER_TOKEN`. Project the checkout evidence key into
the routine worker too. Once operator approval and isolated acceptance are
recorded, add the GIS variable to the private host dotenv before the existing
checkout-tax projection step. Only the checkout-tax role receives it.

```sh
sudo chmod 0600 /home/dankmushrooms/RootedOps/.env
sudoedit /home/dankmushrooms/RootedOps/.env
sudo python3 /home/dankmushrooms/RootedOps/scripts/commerce_order_worker_env.py checkout-tax /home/dankmushrooms/RootedOps/.env /run/rootedops/commerce-checkout-tax.env
```

Set `commerce_checkout_tax_evidence_key` in the
private ERP site configuration. Configure a private HTTPS ingress for
`/calculate`, `/verify` and `/health` backed by `127.0.0.1:8104`. Set bounded body and
read time limits and omit headers and request bodies from logs. For the production
Woo bridge, use `nginx/production/commerce-checkout-tax.conf`. Use
`https://erp.danks.store:8444/verify` in the generated Woo configuration
and set `tls_resolve_ipv4` to the private listener address. The scoped
request uses normal TLS certificate and hostname verification.

The WordPress `rootedops_checkout_tax_configuration` filter returns the
private HTTPS verify URL, bearer token, approved `gateways`, `site_key`,
`merchant_id` and expected `policy_sha256`. Match the digest reported by authenticated
`GET /health`. The health response covers process/policy freshness and
mapped-product count. It does not make a speculative external provider call.
Check a synthetic exact-address lookup separately. Only after acceptance
should the operator create `/run/rootedops/commerce-checkout-tax-authorized`,
start `rootedops-checkout-tax.service`, and enable
`ROOTEDOPS_CHECKOUT_TAX_REQUIRED` in the reviewed private Woo configuration
with the matching worker and ERP policy and cutoff. A required verifier
that is down blocks payment. Look for sanitized `checkout_tax` error codes
and correlation IDs in the service journal. Keep the authorization marker
absent across restore until the checkout environment is re-reviewed.

#### Orders entered by an administrator

With checkout tax and dynamic Colorado tax enabled, **Recalculate** on the WooCommerce order screen uses the same ERPNext-reviewed tax service as the checkout.

1. Add the products and exactly one shipping line. Choose its method. For delivery, use the exact name of a shipping method in the address's zone. For pickup, choose *Pickup*; tax for pickup needs exactly one enabled pickup location, the first in the list.
2. Enter the full shipping address and choose **Create** or **Update**. The tax service needs the saved street address.
3. Choose **Recalculate** and compare the tax. If tax could not be calculated, the totals show *Sales tax is NOT calculated* with the reason. The reason stays there until the next successful calculation. After a successful calculation, an empty tax means that the reviewed tax is zero.

Fee lines have no reviewed tax treatment and are refused. A request that the tax service refused is in the WooCommerce log `rootedops-checkout-tax` with a correlation ID. The Clover notice about manual entry on this screen has nothing to do with tax.

An order that the customer pays by card through the payment link keeps the calculated tax and is verified again when it is paid. Create it on the UTC day on which it is paid.

#### Tax shown to customers

The cart and checkout name each tax in plain words, for example *Colorado State Tax*. The stored WooCommerce rate
names keep their identifiers, and the signed evidence and accounting do not change. Tax depends on where the customer
receives the order, so the cart says that it is added at checkout, after the customer chooses pickup or enters the
delivery address.

#### Products at checkout

WooCommerce decides what is for sale. Checkout asks ERPNext which Item a cart
product is (`Commerce Channel Mapping`) and which tax classification applies
today. Creating the product and choosing its classification once is enough;
there is no list of approved products and no fixed catalog size. The installed
tax policy still decides rates, destinations, shipping methods and dates. Its
digest does not change when products are added.

- An answer is reused for 30 seconds. While ERPNext is unreachable, the last
  complete answer of the same day is reused for up to one hour. A product
  without such an answer cannot be bought until ERPNext responds.
- The signed evidence names the ERPNext review that applied. ERPNext compares
  it with its own review before it books the order.
- Products recorded in the installed policy keep that Item and class until
  ERPNext holds a newer record.
- `GET /health` reports `catalog_source: erpnext`. `installed_list` means that the
  service has no ERPNext connection and knows only the installed products.

The service reads with the `catalog-metadata` identity, using the existing
`COMMERCE_CATALOG_ERP_READ_AUTHORIZATION` and `COMMERCE_CATALOG_ERP_ORIGIN`
settings. The [release entry point](commerce-release-b.md#8-install-or-upgrade)
connects an authorized checkout service itself. Its `host_services` step is
`blocked`, with the reason, while either setting is missing.

The customer sees what can help, and that no payment was taken:

| Cause | What the customer is told |
| --- | --- |
| the address could not be matched | check the address, or choose pickup |
| collection, remittance or freight is not approved for the destination | choose another delivery method or pickup, or contact the store |
| the tax changed since the total was calculated | reload the checkout |
| a product has no mapping or tax class, or its Item is disabled | contact the store |
| the discount is not covered by the policy | remove the coupon |
| anything else, such as an outage | try again in a few minutes, or contact the store |
| another order or a stock update holds the store for 15 seconds | wait a moment and try again |

The exact cause is never shown. It is, without customer data, in WooCommerce > Status > Logs under `rootedops-checkout-tax`, and with the same
correlation ID in `journalctl -u rootedops-checkout-tax`:

| Error / reason | Meaning | What to do |
| --- | --- | --- |
| `item_unmapped` / `erp_mapping_missing` | ERPNext has no channel mapping for this WooCommerce product | Link the product on the Inventory & Commerce Mapping page, or add a Commerce Channel Mapping for a product sold only in WooCommerce |
| `item_mapping_review` | the mapping is ambiguous or its SKU differs from the cart | Correct the mapping or SKU |
| `item_disabled` | the ERPNext Item is disabled or missing | Enable the Item or unpublish the product |
| `tax_classification_review` / `erp_item_unclassified` | the Item has no tax classification in force | Choose the classification |
| `tax_classification_review` / `class_missing_in_tax_policy` | the tax policy has no reviewed rates for this class at this destination | Tax policy review; not a product setting |
| `catalog_identity_unavailable` | ERPNext did not answer | Restore ERPNext or its read credential, then retry |
| `colorado_gis_review` and other tax codes | the tax itself could not be determined | Resolve the address, provider or policy problem |

**Products that MushroomProcess does not stock** are sold the same way: they need
an ERPNext Item, a Commerce Channel Mapping and a classification. Automatic order
admission does not reserve stock for them and holds the order as `item_unmapped`.
Enter that order in ERPNext and fulfil it there. Never create MushroomProcess
inventory for it.

For rollback, fence routine admission before changing checkout policy.
Restore the previous reviewed Woo policy and flag, worker and ERP policy
together after reviewing pending orders. Retain the signed receipts.
The immediate stop sequence is

```sh
sudo python3 scripts/deploy_commerce_release_b.py rollback --component admission
sudo systemctl stop rootedops-order-admission.timer
test "$(systemctl show -p ActiveState --value rootedops-order-admission.service)" = inactive
sudo python3 scripts/deploy_commerce_release_b.py rollback --component checkout-tax
sudo systemctl stop rootedops-checkout-tax.service
```

The pre-payment cohort schedules up to 32 due orders by oldest receipt
and stops taking new work after the first minute of a cycle. Durable
successful finance receipts leave the ready set. Apply the additive
inbox SQL before replacing the worker. In addition to the original
retry fields, check the `financial_completed_at` column.

Keep the new gate active if the store must refuse checkout while the
verifier is down. Reuse the previous approved checkout only after deciding
how its orders will be handled. Use the backup and recovery procedure for
service or data restoration.

## Scheduled order admission worker (disabled until activated)

Git-managed units are `config/systemd/rootedops-order-{receiver,admission,operator}` with `commerce-order.example.json`. Three services run as the production execution user with separate credentials and read-only application binds. The receiver (`serve`) holds only the inbox DSN and webhook secret. The admission oneshot (`cycle`, timer measured from the previous completion, so runs cannot overlap) holds inbox, MP, ERP, read-only Clover and evidence keys. The operator API (`operator`, private port 8103) holds only the inbox and MP DSNs and its dedicated token. Keep `operator_admission_enabled` false in the shared config; the receiver must not mount the operator API.

Stage the unit definitions in `/etc/systemd/system` from the reviewed
`/home/dankmushrooms/RootedOps` checkout. Generate the worker credential at
`/run/rootedops/commerce-order.json` from the reviewed policy and project the
role environment from the canonical `.env`. The installer runs the Git-managed
additive inbox schema whenever a receiver or admission role is installed.
Follow the [Release B activation procedure](commerce-release-b.md) for the
specific admission credential digest and activation marker.
Receipts and idempotency stay in the inbox and ERP. Before activation, enable and verify commerce timer fencing on the backup host. For a same-host restore, stop the admission timer, remove its authorization marker, and verify the oneshot has drained before replacing any inbox, MP or ERP data. Keep runtime authorization and environment projections out of restored state.

### Scoped stock publisher

The `stock` component installs `rootedops-stock-publisher.{service,timer}`, which run `scripts/commerce_stock_publish_local.py` under the `stock` role projection and the `commerce-stock-authorized` marker. It replaces the hand-made `dank-woo-stock` units.

#### Stock publisher login

The publisher uses its own MushroomProcess login, `mp_stock_publisher`, stored as `COMMERCE_STOCK_MP_DSN` in the private `.env`. After MushroomProcess migration 104 its only right is to run the function `mp_stock_publisher(jsonb)`. Through it the publisher reads the reviewed cohort and its inventory, takes a publication revision number and records stock and visibility confirmations. It is restricted, but not read-only. It cannot read tables, or change orders, payments, fulfillment, physical inventory or other catalog fields. The general catalog functions stay closed to it because they also allow unrelated catalog changes.

Run as root with the commerce environment:

```bash
PY="$PWD/.commerce-venv/bin/python"
sudo "$PY" scripts/provision_stock_publisher.py check --dotenv "$PWD/.env"
sudo "$PY" scripts/provision_stock_publisher.py provision --dotenv "$PWD/.env"
```

`provision` can be repeated. It keeps a stored password that works, and reduces an existing `mp_stock_publisher` login to the one function. It checks direct, inherited and `PUBLIC` rights as that login before it stores anything. After a database restore, run it again. To change the password, stop the timer, remove the authorization, rotate, and then install and activate the component again:

```bash
sudo systemctl stop rootedops-stock-publisher.timer
sudo python3 scripts/deploy_commerce_release_b.py rollback --component stock
sudo "$PY" scripts/provision_stock_publisher.py rotate --confirm mp_stock_publisher --dotenv "$PWD/.env"
```

#### Compare the stock policy with WordPress

WordPress accepts stock only when `ROOTEDOPS_MP_WOO_CUTOFF` is an integer equal to the policy's `not_before_gmt`. This cutoff can differ from the one for order admission, so never copy it from the order policy without this check:

```bash
sudo "$PY" -B scripts/commerce_stock_publish_local.py --preflight --config /etc/rootedops/commerce-stock.json
```

It compares the origin, integration switch, required functions, and the cutoff's value and type with the running WordPress. It changes nothing and can run while another publisher works. `plan` and `install` for the `stock` component, the activation and the cutover all make the same comparison and stop on a difference. Keep the established cutoff and correct the policy, not WordPress.

#### Move from the previous publisher

Use this once on a host where `dank-woo-stock.timer` still publishes and orders still use the fixed list (`legacy_24`). First bring the software up to date with the [release procedure](commerce-release-b.md#8-install-or-upgrade), which also creates the login.

```bash
sudo "$PY" scripts/commerce_catalog_cutover.py plan --dotenv "$PWD/.env"
# Review the output, then use its plan_sha256:
sudo "$PY" scripts/commerce_catalog_cutover.py apply --dotenv "$PWD/.env" --confirm-plan-sha256 "$PLAN"
sudo "$PY" scripts/commerce_catalog_cutover.py status --dotenv "$PWD/.env"
```

`plan` changes no service. It compares the reviewed cohort with the fixed list, WooCommerce and ERPNext, and checks inventory pool ownership and open orders. It lists products that would start or stop being published, and writes candidate policies. The order policy changes only `catalog_mode`. The stock cutoff comes from the previous publisher's own policy. If that cannot be read, the order policy's value is proposed, and `stock_cutoff.source` says so. Use `--stock-not-before-gmt` to state it. In every case it must match WordPress.

`apply` checks again and then stops order admission and the previous publisher, waits for running work, disables the previous timer, installs and activates the scoped publisher, and waits for a verified publication. Only then does it activate order admission with the same reviewed catalog. Admission that was off stays off. A failed check before the first stop leaves the previous publisher running. If a later step fails, neither publisher runs. Correct the cause and repeat the same `apply`; it continues, also after a reboot.

`rollback --confirm-plan-sha256 "$PLAN"` returns to the previous publisher only while the catalog still equals the fixed list, as described under [rollback preconditions](#cohort-bootstrap-dynamic-publication-and-rollback). Otherwise it refuses and leaves the running publisher alone. The cutover never bootstraps a catalog or enables a disabled mapping.

#### Install and activate by hand

A new installation has no previous publisher, so it uses the component commands directly. The installer refuses while `dank-woo-stock.timer` is active.

```bash
sudo python3 scripts/deploy_commerce_release_b.py plan --components stock --roles stock --dotenv "$PWD/.env"
sudo python3 scripts/deploy_commerce_release_b.py install --components stock --roles stock --dotenv "$PWD/.env"
SHA=$(sudo sha256sum /etc/rootedops/commerce-stock.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component stock \
  --config /etc/rootedops/commerce-stock.json --confirm-policy-sha256 "$SHA"
sudo systemctl start rootedops-stock-publisher.timer
```

**What the activation covers.** Only the installed `/etc/rootedops/commerce-stock.json` can be activated, not a copy. Activation connects to MushroomProcess once and records three digests: the policy, the projected DSN, and the target the publisher reached (WooCommerce origin, WordPress container, database host, name and server identifier). At every run systemd copies the policy, the DSN and the authorization for that run, and the publisher compares them before it connects and checks the target after. If any of them changed, it publishes nothing and the unit fails with `Stock publication refused`. Review the change, then stop the timer and activate again.

A failed publisher also makes the next fenced backup stop before capture, because the fence requires the last run to have succeeded. After resolving the cause, run `sudo systemctl reset-failed rootedops-stock-publisher.service`.

**One stock publisher.** Activation and every run refuse while a `dank-woo-stock` timer or service is active, and the old command refuses while the new component is authorized. The order worker's `publication_enabled` also publishes stock, so activation refuses to combine it with the `stock` component. Use `shipment_delivery_enabled` instead: the worker then sends committed shipments to ERPNext and WooCommerce and leaves stock alone. It needs `COMMERCE_SHIPMENT_EVIDENCE_KEY`, `WOO_MP_AUTHORIZATION` and `woo_origin` in the order policy. `production_order.py deliver-shipments` does the same once.

The backup writer fence stops and drains this timer like the other commerce writers.

**After a reboot**, an [enrolled host](#reboots-pauses-and-restores) starts this timer and the admission worker again. **After a restore, or a change that keeps them off**, they need a new activation. Stop the timer and run `rollback` for the component first, because `install` refuses to change an active or authorized component and prints this step. Then run `install` and `activate` with the reviewed policy hash, and start the timer again. An activation with a different hash is refused.

### Isolated acceptance targets

The order, stock and notification workers and the Woo shipment projection target production by default, and their production allow-lists are unchanged. To point an evaluation stack at its own synthetic ERPNext and WooCommerce, the host administrator writes a root-owned declaration at `/etc/rootedops/isolated-commerce-targets/<id>.json`. It contains `erp_origin`, `erp_site`, `woo_origin`, `wordpress_container`, `inbox_database`, `mp_database`, `database_host`, `database_system_identifier` and an optional `ca_file` under `/etc/rootedops`. The private worker configuration then names `"isolated_target": "<id>"`. Every origin must be a `.test` host. A production host, a declaration that root does not own, or a configuration naming different origins is refused. A configuration alone can never redirect a worker. An isolated notifications worker refuses the Clover completion path.

`database_host` is the exact `host` of the worker's DSN. `database_system_identifier` identifies the PostgreSQL server itself, so a DSN that reaches another server with the same database name is refused. Read it on the isolated server:

```bash
sudo docker exec "$ISOLATED_PG" psql -XAt -U "$PG_ADMIN" -c 'SELECT system_identifier FROM pg_control_system()'
```

A restored or rebuilt server has a new identifier; a physical copy keeps the old one. Without both values the stock and order workers refuse an isolated target.

### Ordinary operating policy

In ordinary operation an eligible order needs no terminal step and no approval of its own. Installing the software turns nothing on. You activate each component once with a reviewed policy, and again after a restore or any change to that policy. [Enroll the host](#reboots-pauses-and-restores) so that a reboot needs nothing.

| Component | Policy file in `/etc/rootedops` | What it does unattended |
| --- | --- | --- |
| `admission` or `gift-admission` | `commerce-order.json` | admits orders, records their finance evidence, and delivers committed shipments to ERPNext and WooCommerce |
| `notifications` | `commerce-notifications.json` | sends package milestones to WooCommerce and completes orders that need no payment |
| `stock` | `commerce-stock.json` | publishes WooCommerce stock; nothing else may |
| `woo-scheduler` | `commerce-woo-scheduler.json` | runs WooCommerce background work on a quiet shop and requests missed order webhooks again |

#### Review and activate

1. Create missing generated credentials. The tool prints names, never values, and leaves existing values alone. It reports, but cannot create, credentials that another system issues.

```bash
sudo python3 scripts/commerce_credentials.py check --dotenv "$PWD/.env" --roles admission notifications stock woo-scheduler
sudo python3 scripts/commerce_credentials.py generate --dotenv "$PWD/.env" --name DANK_MP_ZERO_BALANCE_KEY
```

   Give the notifications worker a MushroomProcess login of its own in `COMMERCE_NOTIFICATIONS_MP_DSN`, so that the order worker cannot record completions. As the migration owner, run MushroomProcess `schema/pgsql/ops/commerce_completion_grants.sql` for that login after migration 103.

2. Write the zero-balance policy to a private file (mode 0600). `treatments` lists the accounting treatments that accounting has approved for automatic completion: `owner_distribution`, `promotional_expense`, or both. `valid_through` may be `null` to stay in force until disabled; `review_due` adds a reminder only. Orders created before `valid_from` stay with the operator.

```json
{"enabled": true, "version": 1, "policy_id": "zero-balance-standing", "treatments": ["owner_distribution"],
 "reviewer": "NAME", "review_reference": "REFERENCE", "valid_from": "2026-12-24T00:00:00Z", "valid_through": null}
```

3. Print the exact changes to the installed policies and write candidate files. Nothing is installed.

```bash
sudo python3 scripts/commerce_operating_defaults.py plan --zero-balance-review "$REVIEW" --output "$CANDIDATES"
```

4. Set `DANK_MP_ZERO_BALANCE_POLICY` in `.env` to the same `policy_id`, recreate only the WordPress service, and run `python3 scripts/dank-wordpress-production.py`. It compares the image, settings and plugin files in the running container with this checkout. Plugin files are mounted one by one, so a container that was not recreated after a Git update still runs the old plugin and is reported as `STALE OR DIFFERENT`. Completion constants that were added to `wp-config.php` by hand must be removed first.
5. Stop the timers of the components you are changing, copy the reviewed candidates into place (root, 0600), then plan, install and activate each component:

```bash
sudo python3 scripts/deploy_commerce_release_b.py plan --in-place-upgrade --components notifications woo-scheduler --dotenv "$PWD/.env"
sudo python3 scripts/deploy_commerce_release_b.py install --in-place-upgrade --components notifications woo-scheduler --dotenv "$PWD/.env"
SHA=$(sudo sha256sum /etc/rootedops/commerce-notifications.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component notifications \
  --config /etc/rootedops/commerce-notifications.json --confirm-policy-sha256 "$SHA"
sudo systemctl start rootedops-commerce-notifications.timer
```

6. Check the result with `sudo python3 scripts/commerce_operating_defaults.py status`. It lists what is authorized and running, whether there is exactly one stock writer, and local systemd overrides. An install does not remove overrides. Keep each one until the maintained unit covers it, then remove it deliberately.

The notifications, admission, stock and scheduler workers compare their policy with the activation at every start. If the policy was edited afterwards, the run stops and changes nothing.

#### Emails to customers

WooCommerce sends every customer email with its own mailer, templates and settings. The order confirmation is
WooCommerce's own. The other emails follow what MushroomProcess recorded: the `notifications` component looks once a
minute and hands each new step to WooCommerce. Opening, refreshing or selecting an order sends nothing.

| Step recorded in MushroomProcess | Carrier | Local delivery | Customer pickup |
| --- | --- | --- | --- |
| First unit assigned to the order | Preparing order | Preparing order | Preparing order |
| Package ready | Ready for shipment, with tracking | Ready for local delivery | Ready for pickup |
| Handed over or departed | Shipped, with tracking | Out for local delivery | No email |
| Delivered or collected | Delivered | Delivered | Picked up |

- The carrier's *Ready for shipment* email needs a confirmed label. With `require_pickup_scheduled` it also waits for
  the scheduled carrier pickup or a planned drop-off.
- *Preparing order* is sent once for each order, the other emails once for each package. When an order has several
  packages, the subject, heading and text say *Part of your order*.
- WooCommerce's *Completed order* email is not sent when the customer already received the last email in the table.
- A step older than `max_event_age_hours` (24 by default), or already overtaken by a later one, is recorded without an
  email. Starting a worker that was stopped therefore does not send old news.
- WooCommerce and the worker each keep a record of every step. A repeated run, a duplicate request, a restart or a
  restored database does not send a second email. A refused email is tried again. When it is unknown whether an email
  left, it is not repeated.
- Turn a single email off in **WooCommerce > Settings > Emails**. The delivered and picked-up emails also need
  `send_delivered_email` and `send_collected_email` in `commerce-notifications.json`.

**Product Fulfillment** in MushroomProcess shows which emails WooCommerce recorded for the selected order, and warns
when nothing followed the first assignment. If customers receive only the order confirmation, run:

```bash
sudo python3 scripts/commerce_operating_defaults.py status
```

`attention` names the problem and the command. An authorized component whose timer is stopped sends nothing. After a
reboot, `deploy_commerce_release_b.py standing` names a component that stayed off and why. The
[event contract](../engineering/specifications/customer-notification-events.md) has the technical details.

#### Orders that need no payment

The worker completes an order automatically only when all of the following agree:

- the WooCommerce total, tax and currency match the verified receipt, the total is 0.00, and there is no payment method, transaction or refund;
- ERPNext holds the submitted order and zero-balance invoice with one of the approved accounting treatments;
- the inventory reservation is settled, every unit is assigned and shipped, and ERPNext and WooCommerce acknowledged every shipment;
- every package has a final carrier delivery, local delivery or customer collection receipt.

WooCommerce checks its own order again, sets it to completed once and sends its normal completed-order email once. No Payment Entry or Clover record is created. The accounting treatment itself remains the decision that owner or accounting made for the order.

**Delivery and Completion** in MushroomProcess shows each order as *Completed*, or the first thing that is still missing. A mismatch stops at *review* and is not tried again until its evidence or the policy changes.

**Exceptions.** To keep one order out of automatic completion, add its ID and a reason to `exceptions` in the policy block and activate again. To complete such an order after review:

1. Run the command below. It only reads, and prints `evidence_sha256` and `terminal_email_sent`.
2. Write a private review file (0600) with `order_id`, `number`, `policy`, `total` (`"0.00"`), `currency`, `checked_at` (Unix time, valid for five minutes), `source` (`verified_zero_balance_receipt`), `reviewer`, `reference` and the two printed values.
3. Repeat the command with `--apply --completion-review "$REVIEW"`. The exception, reviewer and reference are recorded in MushroomProcess.

```bash
python integrations/commerce/shipment_notifications.py reconcile-completions \
  --config "$CONFIG" --ledger "$LEDGER" --order-id "$ORDER_ID"
```

**Turn it off.** Set `enabled` to `false` in the block and activate again, or clear both `DANK_MP_ZERO_BALANCE_*` settings and recreate WordPress. Completed orders keep their records.

Orders with an amount to pay are never covered by this policy. They use the paid policy below, or keep the separate Clover review described in the [integration guide](../../integrations/commerce/README.md).

#### Paid orders

A second reviewed policy completes delivered Clover orders without a per-order command. Disputes are handled as exceptions. Before signing, the worker reads the payment from Clover and refuses a refund, void, reversal or any dispute or chargeback field on it; WooCommerce separately refuses an order marked `_rootedops_disputed` or `_rootedops_chargeback`, or with a refund. **A dispute that exists only in the acquirer's dispute tool is not visible to this check.** Watch that tool, and when a dispute arrives add the order to `exceptions` and activate again.

The order must also have matching admitted payment evidence and a terminal receipt for every package. WooCommerce completes it once and sends its normal completed-order email once, or none when a delivery email already went out. An uncertain reply is read back, never repeated blindly.

1. `sudo python3 scripts/commerce_credentials.py generate --dotenv "$PWD/.env" --name DANK_MP_PAID_COMPLETION_KEY`. The notifications settings then also receive the three `CLOVER_LIVE_*` values already in `.env`.
2. Write the policy to a private file (0600). `valid_through` may be `null` to stay in force until disabled; earlier orders than `valid_from` stay with the operator.

```json
{"enabled": true, "version": 1, "policy_id": "paid-standing", "reviewer": "NAME", "review_reference": "REFERENCE",
 "valid_from": "2026-12-24T00:00:00Z", "valid_through": null}
```

3. Follow the activation steps above with `plan --paid-completion-review "$REVIEW"` and set `DANK_MP_PAID_COMPLETION_POLICY` to the same `policy_id`. `DANK_MP_CLOVER_MERCHANT` and `DANK_MP_COMPLETION_KEY` must already be set.

To turn it off, set `enabled` to `false` and activate again, or clear both `DANK_MP_PAID_COMPLETION_*` settings and recreate WordPress. The journal lists what each waiting order is waiting for. Completion records are the worker ledger and the WooCommerce order receipt.

#### Orders paid in cash

A cash order uses the WooCommerce method *Cash on delivery* (`cod`). WooCommerce sets such an order to *Processing* before anybody has paid, so RootedOps never reads that status as payment. The payment date stays empty until a cash receipt is recorded in MushroomProcess.

| Order | What the operator does | When it can be prepared |
| --- | --- | --- |
| Cash already received | Enter the order as described [above](#orders-entered-by-an-administrator) with *Cash on delivery*, set it to Processing, then record the cash on Product Fulfillment | At once for an approved method, otherwise after the cash is recorded |
| Pay at pickup or on local delivery | Nothing. Record the cash when the customer pays | As soon as the order is admitted, if its exact method is approved |
| Paid by card, or nothing to pay | Unchanged | Unchanged |

Setting an administrator's cash order to Processing verifies its tax first. If that fails, the order stays *Pending payment*, an order note gives the reason, and nothing is reserved. The order date and the change to Processing must be on the same UTC day.

What happens to the money and the documents:

- ERPNext holds a draft Sales Order and no invoice or payment while the cash is due.
- The recorded receipt lets the order worker submit the Sales Order and post one Sales Invoice and one Payment Entry to the approved cash account, dated on the UTC day the cash was recorded. WooCommerce then gets the payment date.
- A repeated receipt finds the same documents. A partial amount or a second receipt is refused.
- A cancelled unpaid order releases its stock. Its draft Sales Order stays for accounting to remove.
- Emails that an order is ready for pickup, ready for local delivery or on its way state the amount due in cash.

**Enable it.** Apply the coordinated MushroomProcess PostgreSQL upgrades (`107`–`111` and `114`, including migrations `109`, `111` and `114` for cash orders and `110` for lifecycle state reconciliation) via `bash scripts/deploy_latest_migrations.sh --dry-run` and `bash scripts/deploy_latest_migrations.sh`, apply least-privilege non-owner role grants where Appsmith connects as a non-owner role (`schema/pgsql/ops/settings_role_grants.sql`, `schema/pgsql/ops/lifecycle_state_reconciliation_role_grants.sql`, and migration `107` batch-harvest grants), deploy this RootedOps release, and import and publish the canonical MushroomProcess Appsmith export (`appsmith/MushroomProcess.json`) through the Appsmith deployment gate (`scripts/check_appsmith_deployment.py`). Every cash setting is off by default.

1. List the ERPNext accounts that can receive the cash. This reads only. Use an account of the company in `commerce_routine_order`; to keep cash that is not yet deposited apart from the bank, choose or create one of type *Cash*.

```bash
sudo docker exec erpnext-backend bench --site "$ERP_SITE" execute frappe.get_all --kwargs "{'doctype': 'Account', 'filters': {'root_type': 'Asset', 'account_type': ['in', ['Cash', 'Bank']], 'account_currency': 'USD', 'is_group': 0, 'disabled': 0}, 'fields': ['company', 'name', 'account_type'], 'order_by': 'company, name'}"
```

2. In `.env`, set `COMMERCE_CASH_ACCOUNT` to the exact `name` and `COMMERCE_CASH_REVIEW_REFERENCE` to the approval. `COMMERCE_CASH_MAX_ORDER_TOTAL` limits a single cash order; empty uses the limit of the routine order policy. Generate the key, write a candidate of the ERPNext site configuration, compare it, and install it. `ERP_SITE_CONFIG` is the full host path of `site_config.json`. Repeat this step after changing one of these values.

```bash
sudo python3 scripts/commerce_credentials.py generate --dotenv "$PWD/.env" --name COMMERCE_CASH_EVIDENCE_KEY
sudo install -m 600 "$ERP_SITE_CONFIG" "$ERP_SITE_CONFIG.before-cash"
sudo python3 scripts/commerce_cash_config.py --dotenv "$PWD/.env" \
  --site-config "$ERP_SITE_CONFIG.before-cash" --output "$ERP_SITE_CONFIG.cash"
sudo chown --reference="$ERP_SITE_CONFIG" "$ERP_SITE_CONFIG.cash"
sudo chmod --reference="$ERP_SITE_CONFIG" "$ERP_SITE_CONFIG.cash"
sudo mv "$ERP_SITE_CONFIG.cash" "$ERP_SITE_CONFIG"
```

   The tool prints the company, account and limit, never the key. ERPNext checks the account again whenever it posts a receipt.

3. In `commerce-order.json`, set `cash_orders_enabled` to `true`, check `woo_origin`, and add the block below to `routine_order_policy`. `deferred_methods` lists the exact WooCommerce methods whose orders may be prepared unpaid: `pickup_location:0` for pickup, and the `method:instance` of a local delivery. Leave parcel shipping out; an unpaid order cannot be shipped by carrier. An empty list keeps every cash order waiting for its receipt.

```json
"cash": {"enabled": true, "review_reference": "REFERENCE", "deferred_methods": ["pickup_location:0"]}
```

4. Check that the order worker's ERPNext identity can post a paid order: `python3 scripts/commerce_release.py verify` must show `erp_order_identity` as `current`. Otherwise [repair it](identity-and-access.md#erpnext-integration-identities) first.

5. For automatic completion, write the policy to a private file (0600), in the same form as for paid orders and with its own `policy_id`, for example `cash-standing`. Use `plan --cash-completion-review "$REVIEW"` in the activation steps above. Set `DANK_MP_CASH_COMPLETION_POLICY` in `.env` to the same `policy_id` and generate the key; set both or neither. Without them, orders paid in cash stay in Processing.

```bash
sudo python3 scripts/commerce_credentials.py generate --dotenv "$PWD/.env" --name DANK_MP_CASH_COMPLETION_KEY
```

6. In `.env`, set `DANK_MP_CASH_ENABLED=1`. Recreate only the WordPress service, with the same image and Compose files, and compare it with this checkout. `deploy_wordpress.sh` recreates the container only when a plugin file changed, so it does not apply a changed setting.

```bash
(
  set -euo pipefail
  C=dank-store-test-dank-wordpress-1
  label() { sudo docker inspect --format "{{index .Config.Labels \"com.docker.compose.$1\"}}" "$C"; }
  ENV_FILE="$PWD/.env"; PROJECT=$(label project); FILES=()
  IFS=, read -r -a NAMES <<< "$(label project.config_files)"
  for f in "${NAMES[@]}"; do FILES+=(-f "$f"); done
  cd "$(label project.working_dir)"
  sudo docker compose --env-file "$ENV_FILE" -p "$PROJECT" "${FILES[@]}" up -d --force-recreate --no-deps --pull never dank-wordpress
)
python3 scripts/dank-wordpress-production.py
```

7. Install the changed settings and activate `admission` and `notifications` again. An installation is refused while one of them runs or is still authorized, so stop both and withdraw their authorization first. `CANDIDATES` holds the reviewed `commerce-order.json` and `commerce-notifications.json`. Activation refuses when a needed setting is missing. Do steps 2 to 7 in one session: on an enrolled host, a component whose settings in `.env` changed stays off after a reboot until it is activated again.

```bash
sudo systemctl stop rootedops-order-admission.timer rootedops-commerce-notifications.timer
systemctl is-active rootedops-order-admission.service rootedops-commerce-notifications.service   # wait until both print inactive
for c in admission notifications; do sudo python3 scripts/deploy_commerce_release_b.py rollback --component "$c"; done
sudo install -m 600 "$CANDIDATES/commerce-order.json" /etc/rootedops/commerce-order.json
sudo install -m 600 "$CANDIDATES/commerce-order.json" /run/rootedops/commerce-order.json
sudo install -m 600 "$CANDIDATES/commerce-notifications.json" /etc/rootedops/commerce-notifications.json
sudo python3 scripts/deploy_commerce_release_b.py plan --in-place-upgrade --components admission notifications --dotenv "$PWD/.env"
sudo python3 scripts/deploy_commerce_release_b.py install --in-place-upgrade --components admission notifications --dotenv "$PWD/.env"
SHA=$(sudo sha256sum /run/rootedops/commerce-order.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component admission \
  --config /run/rootedops/commerce-order.json --confirm-policy-sha256 "$SHA"
SHA=$(sudo sha256sum /etc/rootedops/commerce-notifications.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component notifications \
  --config /etc/rootedops/commerce-notifications.json --confirm-policy-sha256 "$SHA"
sudo systemctl start rootedops-order-admission.timer rootedops-commerce-notifications.timer
```

   On an [enrolled host](#reboots-pauses-and-restores), replace the last line with `sudo python3 scripts/deploy_commerce_release_b.py resume --component admission` and the same for `notifications`.

8. Add `cod` to `gateways` in the private checkout tax configuration, and enable *Cash on delivery* in WooCommerce. Administrators can now use it. The shop offers cash only for the methods that you select under *Enable for shipping methods*, and hides it while that list is empty.

The order worker journal reports `cash_deferred`, `awaiting_cash_receipt` and `accounted` for each order, or a short code for a step that is retried, such as `erp:http_error`.

##### When a cash receipt is not posted

The payment is recorded and stays recorded. Never record it again. The MushroomProcess pages show *Accounting: an administrator must repair it* with a code.

| Code | Meaning | What to do |
| --- | --- | --- |
| `erp:permission:<document>:<permission>` | ERPNext refused this permission on this type of document | Run `erp-access` below. If it lists the permission under `missing`, [reconcile the identity](identity-and-access.md#erpnext-integration-identities). If not, a rule about this one document refused: use the [posting trial](#find-out-why-erpnext-refuses-a-posting). Then resume |
| `erp:permission` | The request was refused without a named document | Read the log below. If ERPNext has no entry with that time, a proxy in front of it refused |
| `erp:transport`, `erp:invalid_response`, `erp:http_error` | ERPNext did not answer, the answer was lost, or it reported an error | Wait for the next attempt; it reads what exists and never posts twice. If the code stays for more than an hour, read the log below |
| `woo_error` | ERPNext is posted, WooCommerce did not confirm | Nothing, or check WooCommerce; ERPNext is not called again |

ERPNext logs each refusal with the correlation ID that the order worker also logs, the refused document type and permission, and the code locations that led to it, without customer data:

```bash
sudo docker exec erpnext-backend sh -c 'grep -h post_receipt /home/frappe/frappe-bench/logs/rootedops_commerce.log "/home/frappe/frappe-bench/sites/$1/logs/rootedops_commerce.log" 2>/dev/null | tail -3' _ "$ERP_SITE"
```

###### Find out why ERPNext refuses a posting

A role can be complete and ERPNext still refuses one document, for example because of a *User Permission* of the worker's user, or a script or workflow of the site. The posting trial posts the order as that user, always rolls everything back, and names the refusal. It commits, queues, mails and sends nothing. While it runs, for a few seconds, the order is locked.

```bash
sudo docker exec -i -w /home/frappe/frappe-bench/sites erpnext-backend ../env/bin/python - "$ERP_SITE" "$ORDER_ID" \
  < erpnext/apps/rootedops_commerce/rootedops_commerce/posting_trial.py
```

| Answer | Meaning |
| --- | --- |
| `posted: true`, `rolled_back: true` | Posting works. Resume the receipt |
| `level: role` | The role lacks `permission` on `document_type`. Reconcile the identity |
| `level: document`, `user_permissions_on` is not empty | A User Permission limits the worker's user to certain documents. The reviewed identity has none. Look at them in ERPNext under *User Permissions* and remove the one that nobody approved |
| `level: document`, `user_permissions_on` is empty | `site_rules` names scripts, workflows and hooks for these documents; `step` and `frames` name the place |
| `reason` | The order or the receipt was refused by a check, not by a permission |
| `rolled_back: false` | Another posting may have run at the same time. Check the order before you do anything else |

Do not add a role or an administrator permission to get past a refusal.

A refusal of `Bank Account` with `read` comes from a release before the correction in RootedOps #353. There, ERPNext put the default bank account of the company on every payment and read its bank details. Install the current ERPNext app; do not grant the permission. Payments of the order worker name the reviewed cash or clearing account and no bank account.

###### Commands of the order worker

Run the order worker's commands with its own configuration and environment, as a one-time unit:

```bash
order_worker() { sudo systemd-run --quiet --wait --pipe --collect --uid="$(systemctl show -p User --value rootedops-order-admission.service)" \
  -p LoadCredential=commerce-order.json:/run/rootedops/commerce-order.json -p EnvironmentFile=/run/rootedops/commerce-order-worker.env \
  -E COMMERCE_PRODUCTION_ORDER_PILOT=1 --working-directory="$PWD" sh -c 'exec .commerce-venv/bin/python integrations/commerce/production_order.py "$@" --config "$CREDENTIALS_DIRECTORY/commerce-order.json"' _ "$@"; }
order_worker erp-access                               # what posting still lacks; reads only
order_worker cash-status --order-id "$ORDER_ID"       # payment and accounting state; reads only
order_worker cash-resume --order-id "$ORDER_ID" --operator "$NAME" --reason "Permission repaired"
```

`cash-resume` makes the recorded receipt due now; the next run of the order worker posts it. Without it, the worker tries again within an hour.

**Turn it off.** Clear *Enable for shipping methods* so that the shop stops offering cash, finish or cancel the open cash orders, remove `cod` from `gateways`, then set `enabled` to `false` in the `routine_order_policy.cash` block and activate `admission` again. Receipts that are not posted yet wait until cash is enabled again.

**When policies are renewed.** An open cash order is posted under the policy that admitted it. Keep that policy in `commerce_routine_order_history` in ERPNext until its open cash orders are paid or cancelled.

**Limits.** Split payments, partial payments and cash refunds are not supported; accounting corrects a returned payment by hand. A refused local delivery that already left the building is not returned to stock automatically. An administrator's order with a zero total, or with a payment method other than cash or the card payment link, keeps the existing review. Orders created in the WooCommerce mobile app are not supported: they get no reviewed tax and no tax evidence, so they stay in review.

#### Completing an order by hand

An order that MushroomProcess fulfils cannot be set to *Completed* in WooCommerce. The order screen, the *Complete* button and the bulk action keep its status and show a notice with the order number; other edits on the order screen are saved, and a bulk action still completes the remaining orders. Confirm the delivery or collection on Product Fulfillment instead. If the order is delivered but older than the policy, use the reviewed batch below. Orders from before the cutoff and imported history can still be completed by hand.

#### Delivered orders older than a policy

A standing policy covers orders created from its `valid_from`. To finish older delivered orders, list them in a batch. Do not move `valid_from` back. The batch uses the installed paid, cash and zero-balance policies, so their exceptions, treatments and end dates still apply, as do the evidence, package receipt and Clover checks above. An order paid in cash needs the installed cash policy and the cash receipt that ERPNext has posted; Clover is never asked about it. A batch may list a single order. Only the start date is ignored, and only for the listed orders. No payment, ledger, tax or inventory record is created.

```bash
umask 077
M="$HOME/private-backups/historical-completion-$(date -u +%Y%m%d).json"
cat > "$M" <<'EOF'
{"version": 1, "orders": ["ORDER_ID", "ORDER_ID"], "suppress_email": true,
 "reviewer": "NAME", "reference": "REFERENCE"}
EOF
sudo systemctl stop rootedops-commerce-notifications.timer
systemctl is-active rootedops-commerce-notifications.service   # wait until this prints inactive
sudo python3 scripts/commerce_historical_completion.py preview --manifest "$M" | tee "${M%.json}-preview.json"
```

`preview` changes nothing. Each order shows `complete`, `already_completed`, `repair_local_claim` or `exception` with a reason, and `completion_email` as `suppressed`, `already_sent` or `will_send`. Check `ready`, `ready_total` and the list, then confirm that exact result:

```bash
sudo python3 scripts/commerce_historical_completion.py apply --manifest "$M" --confirm DIGEST | tee "${M%.json}-apply.json"
sudo python3 scripts/commerce_historical_completion.py verify --manifest "$M" | tee "${M%.json}-verify.json"
sudo systemctl start rootedops-commerce-notifications.timer
```

`apply` refuses if anything changed since the preview. Exceptions are reported and skipped; the other orders continue. `apply` and `verify` exit with status 1 until every listed order is completed. Running it again sends nothing twice.

| Reason | What to do |
| --- | --- |
| `payment_review` | Clover shows a refund, void, reversal or dispute, or the payment differs. Leave the order and investigate |
| `payment_evidence_required` | the admitted Clover payment or posted cash receipt does not match the order. Reconcile the payment records |
| `cash_policy_not_installed`, `paid_policy_not_installed`, `zero_balance_policy_not_installed` | the policy for this kind of order is not active. Review and activate it first |
| `cash_due_policy_not_installed` | the cash has not been recorded, or ERPNext has not posted it. Record it on Product Fulfillment |
| `policy_exception`, `policy_treatment` | the policy keeps this order with you |
| `delivery_or_package_receipts` | a package has no final receipt. Correct it in MushroomProcess |
| `woo_plugin_cannot_suppress_email` | deploy the current WordPress plugin, then preview again |
| `woo_policy_not_ready` | the site does not hold the same policy and key |
| `not_eligible_or_unreadable` | refunded, disputed, cancelled, before the notification cutoff, or a record could not be read |

`suppress_email` silences only the completed-order email of the listed orders. To stop, stop before `apply`. A completed order is not returned to processing.

#### ERPNext shipment acknowledgment

ERPNext accepts shipments only when its site configuration has `commerce_mp_fulfillment_pilot.enabled` set to `true` and a `movement_hmac` of at least 32 characters that matches the order worker. It is part of the ERPNext sites volume, so backups carry it. Check it without printing the key:

```bash
sudo docker exec -w /home/frappe/frappe-bench/sites erpnext-backend python3 -c 'import json,sys; c=json.load(open(sys.argv[1]+"/site_config.json")).get("commerce_mp_fulfillment_pilot") or {}; print({"enabled": c.get("enabled") is True, "movement_hmac_present": len(c.get("movement_hmac") or "") >= 32})' erp.danks.store
```

Both must be `True`. Pending shipments reconcile by themselves on the next worker run; ERPNext needs no restart.

#### Quiet shops and missed webhooks

WordPress runs scheduled work only when somebody opens a page, and WooCommerce sends each order webhook once from that same queue. The `woo-scheduler` component runs that work every minute as the web server user. It then compares recent orders with the order inbox and asks WooCommerce to send its own signed webhook again when a change never arrived, up to five times. If WooCommerce disabled the webhook after repeated failures, it is turned on again after a delivery succeeds. A webhook that a person disabled stays disabled.

Its journal output lists `attention` when WooCommerce actions are overdue, a change could not be delivered, or no usable `order.updated` webhook exists. The component can read the order inbox and holds no payment, ERPNext or WooCommerce key. It refuses to run while `DISABLE_WP_CRON` is set, which is how a restored shop is kept quiet.

#### n8n webhook credentials

n8n stores request headers in saved executions, including the key of an authenticated webhook. Check for workflows that still save executions, and for stored copies:

```bash
sudo python3 scripts/n8n_credential_history.py check --container n8n
```

To remove the exposure:

1. Import the maintained MushroomProcess workflows, which save no executions. Keep `EXECUTIONS_DATA_PRUNE=true`.
2. In the n8n editor, delete the listed executions. n8n erases the rows at its next cleanup, normally within 15 minutes. Repeat the check until it reports `"ok": true`.
3. Generate a new key in the private secret store. Set it in the n8n Header Auth credential, then in the Appsmith datasource. Requests fail between the two changes, so do this while nobody is picking.
4. Confirm that the old key is refused. The command calls only the read-only list webhook:

```bash
sudo python3 scripts/n8n_credential_history.py verify-rotation --url "$LIST_WEBHOOK_URL" --header "$HEADER_NAME" \
  --old-key-file "$OLD" --new-key-file "$NEW"
```

Backups taken before the cleanup still hold the old key. That is why it must be rotated and not only deleted.

### Equivalent re-rendered receipts

WooCommerce can deliver the same order revision twice with a body that differs only in rendering details. If the business content of a receipt matches an earlier receipt for the same site, order and revision, ignoring the event identifier and receipt-derived quote keys, it is stored as a duplicate and finishes from the first receipt's results. It records `equivalent_event_id` and makes no new MushroomProcess or ERPNext request. A receipt already stored in a dead state is completed the same way after an administrator replays it. A change to any business field is still a new receipt.

### Routine financial retry and diagnosis

A lost ERP response or retryable ERP or Clover HTTP failure schedules a new
attempt on the same authenticated Woo snapshot. The next attempt reads by
durable ERP financial identity before posting. For an existing receipt, ERP
checks the native invoice and any payment and the worker completes the
MushroomProcess linkage. An active unlinked native invoice blocks routine
posting. A cancelled invoice may coexist with the new reconciliation.

The admission GET reports `financial_attempts`, `financial_next_attempt_at`
and the last action code. `routine_financial_retry` means the worker will
retry automatically. `routine_financial_retry_exhausted` means the five
attempts or the final lease have been exhausted. `routine_financial_review`
requires correcting the reported business or configuration problem. Check
restricted worker and ERP logs with the shared request correlation, and
review the current links to the native documents. After correcting the
problem, POST the supported exact-receipt retry using the event ID surfaced
by the operator API. The API resets scheduling only. It cannot charge a card
or create a document directly.

#### Apply the financial retry schema and runtime

Use a reviewed merge, a protected backup of the current integration runtime
and inbox, and the existing ERP deployment and restore procedure. Coordinate
a maintenance window with owners of the worker, ERP and backup fencing.
These commands apply to the financial retry increment. Nationwide checkout
activation requires a separate validated release.

```bash
# Run from the reviewed RootedOps main checkout using Bash.
set -euo pipefail
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "${APPROVED_ROOTEDOPS_SHA:?reviewed merge SHA required}"
sudo python3 scripts/deploy_commerce_release_b.py rollback --component admission
sudo systemctl stop rootedops-order-admission.timer
# Allow the current oneshot to drain. An inactive result is required.
test "$(systemctl show -p ActiveState --value rootedops-order-admission.service)" = inactive

# Use the existing private libpq service for the exact order inbox database.
psql 'service=rootedops-order-inbox-schema' -X -v ON_ERROR_STOP=1 -c 'SELECT current_database()'
psql 'service=rootedops-order-inbox-schema' -X -v ON_ERROR_STOP=1 -f integrations/commerce/inbox.sql

./erpnext/deploy.sh erp.danks.store commerce
test "$(git rev-parse HEAD)" = "$APPROVED_ROOTEDOPS_SHA"

sudo systemd-analyze verify /etc/systemd/system/rootedops-order-admission.service /etc/systemd/system/rootedops-order-admission.timer
sudo python3 /home/dankmushrooms/RootedOps/scripts/commerce_order_worker_env.py worker /home/dankmushrooms/RootedOps/.env /run/rootedops/commerce-order-worker.env
```

Match the displayed database with the reviewed inbox database before applying
the SQL. The schema role owns the inbox table. Verify the runtime roles'
existing table grants and read back the five `financial_*` columns. Verify
the ERP method behavior on a synthetic installation before deploying the
worker. The production deployment script follows `origin/main`, so hold
concurrent deployments during the reviewed window. Do not run `cycle` as a
production smoke test. Verify the restricted health and status paths, then
follow the existing explicit activation procedure only for the approved
tax and financial scope. Postage authorization is independent.

For immediate rollback, stop the timer, remove the marker and wait for the
oneshot to drain as shown above. Keep the additive PostgreSQL columns and
receipts. Restore the verified worker files from the prior reviewed Git SHA
and leave the marker absent until ERP and worker compatibility is confirmed.
Use a reviewed revert PR plus the same ERP deployment command for a source
rollback. Use the [backup and recovery procedure](backup-and-recovery.md)
for restoration of data or images. Do not roll back financial effects by
restoring the worker alone or replaying orders.

#### Credential exposure response

Treat the affected Woo Basic credential as exposed. Determine which API key
it used in the protected store, restrict access to affected Error Logs,
telemetry, backups and log forwarding, and record the affected window
privately. Preserve incident evidence under restricted retention. With
operator authorization, create a replacement scoped Woo REST key for the
authorized integration, update the private ERP customer-sync setting, verify
profile read and approved write behavior on a synthetic tenant, and revoke
the old key after safe cutover. Verify the old key fails an authorized
read-only check. Review whether ERP API, Clover, resolver, Woo webhook and
HMAC secrets appeared in the same logs or backups. Rotate affected
credentials individually with both trusted ends coordinated. Preserve
verification of earlier signed receipts through the agreed key transition.
Do not copy raw Frappe tracebacks into a ticket. Use operation, error type,
HTTP status and correlation ID. Verify Frappe traceback settings and
forwarder redaction separately for requests outside the protected commerce
RPCs.

### Economic-nexus monitoring

Run the read-only evaluator against archived, reviewed input snapshots.

```sh
python3 integrations/commerce/nexus_monitor.py "$NEXUS_POLICY" "$NEXUS_SNAPSHOT" > "$NEXUS_REPORT"
```

Keep inputs and report in protected accounting storage. Capture covered
periods and SHA-256 of source exports from Woo, Ecwid history, Clover,
farmers markets, ERPNext and MushroomProcess, plus any new channels. Tie
overlapping records to a canonical sale and reconcile totals and counts to
the source exports before marking coverage complete. An export with no sales
requires evidence of complete coverage. Include destination state, receipts,
marketplace responsibility, amount categories, returns and transaction-count
eligibility without exporting full addresses or tender details. Record the
reviewed basis and lookback windows per jurisdiction. Optional reviewed
`business_facts` entries record a reference, effective dates, physical
presence, legal basis and decision. For a registered jurisdiction, include
the private registration reference and approved collection start date. See the
[authority register](../engineering/context/commerce-tax-authorities.md).

When destination-level source coverage is incomplete, the monitor accepts
an independently approved ceiling in `upper_bounds`, keyed by measurement
period. Use the exact period dates, all required revenue sources, the
`gross_before_returns_all_destinations` basis, the complete retained
source digest and review reference. Establish that the ceiling includes
all receipts contributing to the applicable threshold, including in-scope
related entities. Intentional overcount can be conservative if the full
population is accounted for. Currency conversion, negative entries,
missing sources or inconsistent windows require reconciliation.
Supply a transaction ceiling if needed to rule out that trigger.
A ceiling at or above a threshold never establishes that the threshold
was reached. Archive the basis calculations and keep registration and
presence evidence independent.

Run after monthly close and more frequently where close to a threshold.
Investigate incomplete or stale coverage before relying on a below-threshold
observation. Retain dated snapshots and investigate any previous crossing
even if subsequent refunds lower the current aggregate. Confirm physical
presence separately, including inventory and event locations, staff,
contractors and prior registration commitments. For a threshold alert,
confirm the first legally relevant crossing date and the jurisdiction's
registration and commencement date. Obtain the appropriate approvals,
document registration status and effective dates, and activate a new policy
only after independent checkout and ERP tests. Renew evidence on business
changes and rate or law changes. The monitor reports observed threshold
status and does not grant permission to collect or produce a no-collection
checkout determination.

### Appsmith admission binding

The dedicated operator service can be installed independently from the webhook
receiver and routine financial worker. The current receiver, stock units, Woo
configuration and ERP services keep their existing installation. Use the Git-managed
[MushroomProcess application maintenance procedure](https://github.com/RayzorDuff/MushroomProcess/blob/main/docs/operations/application-maintenance.md)
for the workspace datasource identity and application publication gate.

#### Provision admission status by itself

Get operator approval for the unit, private routing, database login grants and
datasource change before running these commands. Use the runtime source from the
installed-compatible RootedOps revision. Confirm the checked-out SHA and pin the
approved psycopg dependency in the service venv. Start with SELECT-only database
logins for the inbox and MP. In the inbox grant SELECT on the columns used by
`Inbox.order_status` in `commerce_inbox` and `commerce_delivery`. In MP grant SELECT
on the columns used by `order_ledger` in `mp_commerce_orders`, `mp_commerce_erp_links`,
`mp_commerce_reservations` and `mp_commerce_shipped_units`. Use explicit database
names as required by `connector`, login roles with no ownership or inherited
writer roles, and verify effective grants including PUBLIC and routine execution.
The first rollout leaves retry disabled by database privileges. The status unit
needs no Woo webhook, ERP, Clover or tax credential. As the appropriate
database owners, use these grants with the reviewed role names supplied as
psql variables. Grant CONNECT on the respective database and USAGE on the
tables' schema to each role where needed. Verify SELECT and the absence of
INSERT, UPDATE, DELETE and TRUNCATE before activation.

```sql
-- Inbox database, with -v status_inbox_role=<reviewed-login>
GRANT SELECT (provider, site_key, event_id, external_order_id, revision, received_at)
  ON public.commerce_inbox TO :"status_inbox_role";
GRANT SELECT (provider, site_key, event_id, state, last_error, mp_receipt, erp_receipt,
              financial_attempts, financial_next_attempt_at)
  ON public.commerce_delivery TO :"status_inbox_role";

-- MushroomProcess database, with -v status_mp_role=<reviewed-login>
GRANT SELECT (provider, site_key, external_order_id, status, reservation_confirmed, inventory_committed, revision)
  ON public.mp_commerce_orders TO :"status_mp_role";
GRANT SELECT (provider, site_key, external_order_id, sales_order, sales_invoice, payment_entry)
  ON public.mp_commerce_erp_links TO :"status_mp_role";
GRANT SELECT (provider, site_key, external_order_id, quantity)
  ON public.mp_commerce_reservations TO :"status_mp_role";
GRANT SELECT (provider, site_key, external_order_id)
  ON public.mp_commerce_shipped_units TO :"status_mp_role";
```

From a privileged shell, set `runtime_repo` to the reviewed checkout, `runtime_sha`
to its approved commit and `orders_config` to the installed inbox config path.
Use the checkout's existing `.commerce-venv` and verify the effective systemd
paths and ownership first.

```bash
set -euo pipefail
test "$(git -C "$runtime_repo" rev-parse HEAD)" = "$runtime_sha"
"$runtime_repo/.commerce-venv/bin/python" -c 'import psycopg'
install -d -m 0700 /etc/rootedops /run/rootedops
python3 - "$orders_config" <<'PY'
import json, os, sys, tempfile
from pathlib import Path
source = json.loads(Path(sys.argv[1]).read_text())
fields = ("enabled", "mode", "woo_order_id", "not_before_gmt",
          "catalog_mode", "inbox_database", "mp_database")
target = Path("/etc/rootedops/commerce-order-operator.json")
with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as stream:
    json.dump({key: source[key] for key in fields if key in source}, stream)
os.replace(stream.name, target)
PY
git -C "$runtime_repo" show "$runtime_sha:config/systemd/rootedops-order-operator.service" |
  install -m 0644 /dev/stdin /etc/systemd/system/rootedops-order-operator.service
systemd-analyze verify rootedops-order-operator.service
systemctl daemon-reload
```

Inspect the actual Appsmith container and select its reviewed bridge. The image
and network inspection commands below project only topology fields. Docker
container loopback is local to the container. Use its bridge gateway for the
listener, and check that the Appsmith container IP belongs to that bridge.

```bash
docker inspect appsmith --format '{{.Config.Image}} {{.HostConfig.NetworkMode}}'
docker inspect appsmith --format '{{range $name,$n := .NetworkSettings.Networks}}{{println $name $n.IPAddress $n.Gateway}}{{end}}'
docker network inspect "$appsmith_network" --format '{{.Driver}} {{.Id}} {{index .Options "com.docker.network.bridge.name"}}'
ip -brief -4 address show dev "$appsmith_bridge"
```

Set `appsmith_ip`, `appsmith_gateway` and `appsmith_bridge` from that review.
Confirm the bridge gateway is a local RFC 1918 address. In the private RootedOps
`.env` set `COMMERCE_OPERATOR_INBOX_DSN`, `COMMERCE_OPERATOR_MP_DSN`,
`COMMERCE_ORDER_OPERATOR_TOKEN` and `COMMERCE_OPERATOR_BIND` (the bridge gateway).
Keep the source file mode 0600. Use a dedicated high-entropy token. Keep shell
tracing off and use the private secret editor or vault transfer flow.

Before activation, inspect existing host firewall rules and reverse proxy
configuration. Install a host INPUT guard for TCP 8103. On an nftables host the
following is a separate table with a default accept policy for unrelated ports.
An existing table must be reviewed before reuse. Never flush the host ruleset.
If another firewall chain denies the allowed bridge path, reconcile that denial
in the host's existing firewall procedure.

```bash
# For a fresh repair. For a repeat, verify the existing table exactly matches
# the current bridge, source address and gateway before reusing it.
if nft list table inet rootedops_order_operator >/dev/null 2>&1; then
  echo 'Review the existing operator firewall table before reactivation' >&2
  exit 1
fi
nft -f - <<EOF_NFT
table inet rootedops_order_operator {
  chain input {
    type filter hook input priority -10; policy accept;
    iifname "lo" ip daddr $appsmith_gateway tcp dport 8103 accept
    iifname "$appsmith_bridge" ip saddr $appsmith_ip ip daddr $appsmith_gateway tcp dport 8103 accept
    tcp dport 8103 drop
  }
}
EOF_NFT
nft list table inet rootedops_order_operator
python3 "$runtime_repo/scripts/commerce_order_worker_env.py" operator   "$runtime_repo/.env" /run/rootedops/commerce-order-operator.env
grep -Fxq "COMMERCE_OPERATOR_BIND=$appsmith_gateway" /run/rootedops/commerce-order-operator.env
install -m 0600 /dev/null /run/rootedops/commerce-order-operator-authorized
systemctl start rootedops-order-operator.service
systemctl is-active rootedops-order-operator.service
ss -ltn '( sport = :8103 )'
```

Before changing Appsmith, run a GET with no token from the actual container
network namespace. Expect 404 JSON from the operator service. Also verify an
unrelated network cannot connect and no public ingress forwards this path. Use
the namespace probe even when the app container lacks curl.

```bash
appsmith_pid=$(docker inspect appsmith --format '{{.State.Pid}}')
test "$appsmith_pid" -gt 1
test "$(nsenter -t "$appsmith_pid" -n curl --noproxy '*' --max-time 5 -sS   -o /dev/null -w '%{http_code}' "http://$appsmith_gateway:8103/operator/admission/$review_order")" = 404
python3 "$repair_tools/scripts/check_commerce_operator.py" "$appsmith_gateway" "$review_order"   --projection /run/rootedops/commerce-order-operator.env
```

Set `repair_tools` to the reviewed checkout containing the probe. In Appsmith
edit the existing `mushroomprocess-commerce-admission` datasource by its recorded
ID. Set the reviewed private origin and select the **Bearer token**
authentication type. Enter the raw token in its dedicated field. Keep the query
and datasource header lists free of Authorization entries. Save, confirm the
existing published GET uses that ID, refresh the existing Fulfillment page and
open its ERP document links with the operator's normal ERP permissions. Compare
the known inventory and ERP references by GET. An outer Appsmith HTTP 200 also
requires a successful inner execution result. This repair uses the published
application as installed.

Leave SQL UPDATE to `commerce_delivery` absent on the initial status login. A
later retry activation requires separately approved scoped grants and a verified
confirmation dialog in the published Appsmith query. The existing handler queues
only the latest eligible exact receipt and executes no financial target inline.
Test retry eligibility and confirmation in a synthetic environment, retaining
the existing admission worker's approval and policy gates.

For rollback, restore the prior datasource fields on the same ID, run
`sudo python3 scripts/deploy_commerce_release_b.py rollback --component operator`,
stop the operator unit, then remove the specific firewall table if added for this
repair. Confirm the inbox and stock timer are still active. After the binding
works, run [`enroll`](#enroll-a-host-once) so that a reboot restores the operator
and this firewall table. Reinspect container address, firewall and Appsmith binding
before reactivation, including after container recreation. The restore procedure keeps the order
operator inactive until this scope is separately authorized again.

### Reviewed owner-distribution batch

Use this temporary scope for operator-created zero-payable gifts after accounting
approves the common withdrawal purpose, valuation and any use-tax treatment.
Keep the supporting records and exact address decisions private. Record the
source, freight treatment and delivery fee decision for each covered address.
The batch links those reviews to authentic Woo receipts and native zero-balance
ERP documents. Accounting separately records any cost, equity or use-tax entry.

Create one private JSON batch manifest with `policy_id`, `erp_site`, ISO
`valid_from` and `valid_through`, restricted Woo `coupon_code`, the exact
`shipping_method` such as `free_shipping:17`, accounting `review_reference`,
per-order `max_discount` as a decimal string, and `item_classes` mapping exact ERP
Item codes to approved classes. Each `destinations` row has an `address` object
with Woo's country, state, postcode, city, address_1 and address_2, and the
approved `evidence_id`, `source_reference`, `freight_review_reference` and
`fee_review_reference`. Include only destinations approved for zero checkout
tax and no customer delivery fee. Configure Woo's restricted coupon for the
approved users, Items and period and enable its already reviewed free-shipping
method. Verify that no payment gateway is selected for the free checkout.

```sh
umask 077
mkdir -m 0700 "$PRIVATE_OUTPUT"
python3 scripts/commerce_gift_policy.py "$WORKER_CONFIG" "$APPROVED_BATCH" "$PRIVATE_OUTPUT"
```

The renderer stages only `worker.json` and `erp-policy.json`. Review both,
preserve the previous config, and install them on the existing worker and ERP
hosts during the approved window. Put the two top-level ERP policy keys into
the private site config, retaining the existing integration credentials, ERP
Item classification map, freight Item identity and integration enablement.
Use the same worker-to-ERP channel tax evidence key on both hosts.
Keep the worker inactive while applying both sides. Never overwrite an active
routine cohort with this temporary policy.

Install the generated worker config and use the normal boot-local timer
authorization with `gift-worker` as the environment projector role. This role
does not load Clover credentials. The admitted orders must have the single
approved gift coupon, verified zero merchandise, zero freight, zero collected
tax, zero total, an approved exact destination and a verified absence of payment
and refunds. The worker constructs the evidence from the signed webhook.
A resolver service, municipal rate table, per-order quote file and per-order ERP
approval are unnecessary for this scope. Review any exceptions, including a
lifecycle revision that removes the gift coupon, through the existing restricted
order status and exact receipt recovery procedure.

The approved scope automatically stages and submits a stock-neutral Sales
Order and invoice, reads the exact native ERP receipt back and confirms the
MushroomProcess reservation. Verify the linked invoice and empty Payment Entry.
When the batch is done, stop and drain the timer, remove its boot-local marker
and close the restricted Woo coupon. Retain policy and source evidence for
exact receipt recovery and existing shipment dispatch. Restore any earlier
active policy only after reconciling the still-open gift dispatches.

### Dynamic Colorado merchandise tax

Review and merge the financial/recovery increment, prepayment increment,
official GIS adapter, then the dynamic calculation increment. Keep the
MushroomProcess dependency at commit
`525f6376f4ab7aecf89b316d32c94a8f2e061ee0` or a reviewed compatible
revision with migration 079 installed. The dynamic shared policy validator
must exist both in the root-owned RootedOps source tree and in the pinned
ERPNext commerce app image. Use a persistent rebuilt image through the
normal ERPNext release procedure. This increment requires no new database
migration. Preserve the previous image and policy for rollback.

Run the read-only Woo preflight first. Confirm WooCommerce version, active
plugins, shipping sourcing, exclusive merchandise pricing and configured
gateway support. Check free pickup at each supported shipping zone and
in a disposable Blocks checkout. Disable competing tax calculators only
as part of a separately approved production configuration change.

In the operative v2 `channel_tax_policy`, the optional `co_gis` object
requires the following reviewed values.

- `item_classifications` maps explicit ERP Item codes to integer 1
  (general merchandise), 623 (culinary food), or 235 (labeled dietary
  supplements). Retain the installed ERP tax classes and native catalog
  mappings. Review powders, extracts and unrelated `other_reviewed` items
  individually before assigning a code.
- `authorities` maps each `level:id` from the civic and inventory probes
  to its exact provider `name`. The `tax_types` map distinguishes
  `Sales` and `Grocery`. Each collected type requires its reviewed
  ERP `account_head` and `rate_ids` mapping the canonical fractional rate
  string to its existing Woo row ID string. A reported exemption or a
  taxable zero-percent row does not require a Woo row. All returned
  jurisdictions still require a reviewed authority entry.
- To restrict a first cohort, set `approved_jurisdiction_sets` to the exact
  sorted `level:id` profiles joined with `|`. A destination must match a
  complete approved profile, even when its individual authorities are known.
- `rule` carries the v2 date window, `evidence_id`, `shipping_methods`,
  verified `retail_delivery_fee` with `not_due` disposition, authoritative
  `source_references` and reviewed rounding. Add `co_gis: true`
  to each reviewed pickup method allowed to use the dynamic calculation.
  The method's `origin` provides the reviewed exact Colorado address.
- `optional_freight` lists only reviewed `methods` and a
  `pickup_offer_reference`. Add an `optional_freight_reference` to each
  separately reviewed authority in the exemption group, or configure
  `dynamic_jurisdictions.optional_freight` (`allowed_routes`,
  `review_reference`, optional `excluded_jurisdictions` and
  `authority_references`). An uncovered authority (such as an unreviewed
  self-collecting home-rule city) blocks paid freight. Leave Greeley and
  Boulder uncovered pending their operative rule reviews.
- `dynamic_jurisdictions` (version 1, optional) separates standing
  RootedOps business configuration from upstream Colorado GIS determinations,
  automatically refreshed CDOR administration metadata, and dynamically
  observed rate IDs so previously unseen supported jurisdictions, rate changes,
  and effective-dated state transitions work automatically without editing
  `co_gis.authorities`, changing `policy_sha256`, restarting services, or
  retrying orders:
  - `collection_scope`: `state: "CO"`, `allowed_levels`, `allowed_tax_types`,
    `require_state_row`.
  - `administration_metadata`: trust and freshness policy ONLY (no embedded
    statewide city list): `mode` (`"upstream_or_cache"` or `"upstream_only"`),
    `max_cache_age_days` (default `14`), `default_by_level` (`state`, `county`
    and `special_district` default to `state_administered`, while `municipal`
    MUST be `"unmatched"` so unrecognized municipalities never default to
    `state_administered`), and optional `blocked_jurisdictions`.
  - `liability_routing`: `by_route` (each authorized route declares `enabled`,
    `remittance_channel` and reviewed ERP `account_head` or per-tax-type
    `Sales`/`Grocery` accounts; disabled `home_rule_suts` and unconfigured
    `home_rule_direct` fail closed with `tax_remittance_readiness_review`
    rather than a generic tax calculation error), optional `by_level` (applies
    only inside an authorized route) and optional `by_jurisdiction` overrides.
    Existing `co_gis.authorities` entries remain supported as explicit overrides
    and pinned rate IDs.
  - When enabled, `rootedops-jurisdiction.php` resolves existing matching
    `rootedops-co-evidence` rows on the read-only fast path and atomically
    registers newly observed `(jurisdiction, tax_type, rate)` rows under
    MySQL `GET_LOCK` on first use. Historical rows are never overwritten or
    deleted, preserving order display, ERP readback and WooCommerce refunds
    across rate changes.

#### Automatic Colorado administration metadata lifecycle (n8n + socket-activated endpoint)

Live upstream GIS responses (`automation.rates.list`, confirmed by operator
civic probe on `2026-12-27`: `address`, `jurisdictionCode`, `productService`,
`salesTax`, `totalSalesTax`; row keys `answer`, `jurisdiction`, `taxType`,
`type`, `value`) omit municipal administration, SUTS participation, and
effective-date fields. `integrations/commerce/co_admin_metadata.py` maintains
a minimal, runtime-only, source-derived cache at
`/var/lib/rootedops-tax-metadata/co-admin-metadata.json` (zero tax rates, zero
taxability rules, zero Git commits, decoupled from `policy_sha256`) derived
directly from official CDOR DR 1002 XLSX, SUTS Participating Jurisdictions
HTML, and effective-dated CDOR Tax Memo DOCX files on `https://tax.colorado.gov/`.

Initial population, scheduled daily/6-hourly refresh, verification, retries,
expiry alerting, and reboot recovery are **fully automatic** — no manual cache
population or recurring terminal refresh commands are required:

- **Scheduled orchestration (n8n):** `RoTaxMeta0000001`
  (`n8n/RootedOps - Colorado Tax Metadata.json`) runs every 6 hours
  (`interval_seconds: 21600`, `max_age_hours: 20`, `warn_expiry_days: 14`)
  against `rootedops-tax-metadata.socket` (private port `8106`, Bearer
  `COMMERCE_TAX_METADATA_TOKEN`, `Accept=yes`, `User=dankmushrooms`,
  `Group=dankmushrooms`, `StateDirectory=rootedops-tax-metadata` mode `0750`,
  `UMask=0027`, `ProtectSystem=strict`). `RoCatOutcomes001`
  (`n8n/RootedOps - Catalog Run Outcomes.json`) flags failures, retry backoff,
  and approaching `valid_through` expiry (`ATTENTION`) in n8n.
- **Automatic bootstrap on enable:** `deploy_commerce_release_b.py enable-catalog --component tax-metadata`
  runs sandbox `--self-test`, authorizes, starts the socket, verifies `/v1/health`,
  triggers `POST /v1/run` (`reason: "bootstrap"`) to populate the cache
  atomically (`0640` + directory `fsync`), verifies freshness and readability
  for `rootedops-checkout-tax.service` (`dankmushrooms`), and fails closed
  (stopping the socket and removing authorization) if bootstrap fails.
- **Zero-restart updates, resilience, and bounded reconciliation:**
  `rootedops-checkout-tax.service` defaults to
  `/var/lib/rootedops-tax-metadata/co-admin-metadata.json` whenever
  `administration_metadata.mode == "upstream_or_cache"`, reloads atomic
  replacements automatically without a restart or `policy_sha256` change,
  applies effective-dated transitions automatically on date boundaries,
  preserves last-known-good metadata on upstream failures with bounded
  exponential backoff (`1800s` -> `21600s` cap) and `fcntl.flock` overlap
  fencing (`409 busy`), and triggers at most one bounded single-flight
  (900s cooldown) background reconciliation (`POST /v1/run`,
  `reason: "reconcile_unmatched"`) if checkout ever sees an unmatched
  municipality or stale cache.
- **Read-only health & diagnostics (optional inspection, never required for normal operation):**

```bash
# Inspect live endpoint authorization, freshness, provenance, retry state, and alert status:
sudo python3 scripts/deploy_commerce_release_b.py catalog-status --component tax-metadata

# Optional read-only local cache verification or municipality lookup:
python3 integrations/commerce/co_admin_metadata.py verify \
  --cache /var/lib/rootedops-tax-metadata/co-admin-metadata.json \
  --as-of "$(date -u +%F)" \
  --max-age-days 14

python3 integrations/commerce/co_admin_metadata.py lookup \
  --cache /var/lib/rootedops-tax-metadata/co-admin-metadata.json \
  --municipality Milliken \
  --as-of "$(date -u +%F)"

# Optional read-only upstream GIS raw-schema civic probe (if CDOR announces API changes):
python3 integrations/commerce/co_ttr.py --env-file "$probe_env" \
  --street '1200 11th Ave' --city Greeley --zip 80631 --classification 1 --inspect-raw-schema
```

#### Coordinated rollout, verification and rollback for dynamic jurisdiction resolution

Use `config/commerce-co-dynamic-tax.example.json` as the business-policy schema
reference. Every step below requires explicit operator approval and verified
ERPNext liability accounts.

- **Initial state-administered scope (Colorado Revenue Online):** uses the
  existing ERPNext liability account `Colorado State Sales Tax Payable - DML`
  (subject to live account verification) with
  `remittance_channel: "colorado_revenue_online"`, covering state-administered
  destinations including Johnstown (`03-0075`), Milliken (`03-0097`), and
  previously unseen statutory Colorado municipalities, counties, and special
  districts while preserving historical `Johnstown Municipal Sales Tax Payable - DML`,
  `Sales Tax Payable - DML`, and prior signed policies.
- **Independent SUTS home-rule activation:** `home_rule_suts` (including
  Windsor, Greeley, Boulder and other SUTS-participating self-collecting
  home-rule municipalities) is pre-configured with `enabled: false`. Authoritative
  tax calculation still succeeds while order acceptance fails closed with HTTP
  `422` `tax_remittance_readiness_review` (`remittance_route_disabled:home_rule_suts`)
  until SUTS enrollment, home-rule remittance workflow and ERPNext liability
  account are confirmed. Historical Windsor farmers market cash remittances
  require separate historical reconciliation and do not establish online retail
  remittance readiness; they do not block the initial state-administered rollout.

1. **Stage the automatic `tax-metadata` component, bootstrap the cache, publish the n8n schedule, and prepare the standing business policy (zero manual cache refresh, zero city list in policy):**

```bash
# Set COMMERCE_TAX_METADATA_URL=http://<n8n-bridge-ip>:8106 in private .env, then generate the high-entropy Bearer token:
python3 scripts/commerce_credentials.py generate --dotenv .env --only COMMERCE_TAX_METADATA_TOKEN

# Plan and install the scoped socket-activated endpoint (touches only tax-metadata units/projection/bind):
sudo python3 scripts/deploy_commerce_release_b.py plan \
  --components tax-metadata --dotenv .env --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"
sudo python3 scripts/deploy_commerce_release_b.py install \
  --components tax-metadata --dotenv .env --catalog-bind "$BRIDGE" --n8n-source "$N8N_NET"

# Review projection SHA-256 and enable: runs sandbox --self-test, authorizes, starts socket, verifies /v1/health,
# and AUTOMATICALLY bootstraps /var/lib/rootedops-tax-metadata/co-admin-metadata.json (mode 0640, dankmushrooms):
TAX_META_PROJ_SHA="$(sudo python3 scripts/deploy_commerce_release_b.py catalog-status --component tax-metadata \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["projection_sha256"])')"
sudo python3 scripts/deploy_commerce_release_b.py enable-catalog \
  --component tax-metadata --confirm-projection-sha256 "$TAX_META_PROJ_SHA"

# Pass COMMERCE_TAX_METADATA_URL/TOKEN to n8n and install/publish the scheduled + outcome alerting workflows:
sudo docker compose --env-file ./.env -f docker/docker-compose.yml up -d n8n
python3 scripts/install_n8n_workflows.py plan --dotenv .env
python3 scripts/install_n8n_workflows.py install --dotenv .env
python3 scripts/install_n8n_workflows.py publish --dotenv .env \
  --workflow-id RoCatOutcomes001 --workflow-id RoTaxMeta0000001

# Stage the standing business policy (embeds zero statewide city list):
umask 077
python3 scripts/commerce_co_dynamic_policy.py prepare \
  --worker-config "$PRIVATE_CURRENT_WORKER_JSON" \
  --checkout-config "$PRIVATE_CURRENT_CHECKOUT_JSON" \
  --erp-site-config "$PRIVATE_CURRENT_ERP_SITE_CONFIG" \
  --verified-erp-accounts "$PRIVATE_VERIFIED_ERP_ACCOUNTS_JSON" \
  --review-reference "$OPERATOR_REVIEW_REF" \
  --state-administered-account "Colorado State Sales Tax Payable - DML" \
  --state-remittance-channel colorado_revenue_online \
  --new-tax-policy-id "$NEW_TAX_POLICY_ID" \
  --new-routine-policy-id "$NEW_ROUTINE_POLICY_ID" \
  --as-of "$(date -u +%F)" \
  --output-dir "$PRIVATE_STAGED_DIR"
# Add --enable-state-administered-freight --freight-review-reference "$FREIGHT_REF" only if authorizing state-administered optional freight.
# Keep home_rule_suts disabled (default) until SUTS enrollment is confirmed; activate later without per-city edits via:
#   python3 scripts/commerce_co_dynamic_policy.py enable-route --route home_rule_suts --account "$CONFIRMED_SUTS_HR_ACCOUNT" ...

python3 scripts/commerce_policy_renewal.py audit \
  --config "$PRIVATE_STAGED_DIR/commerce-order.json" \
  --checkout-config "$PRIVATE_STAGED_DIR/checkout-tax.json" \
  --erp-site-config "$PRIVATE_STAGED_DIR/erp-site-config-patch.json" \
  --wp-policy-digest "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["policy_sha256"])' "$PRIVATE_STAGED_DIR/preparation-manifest.json")"

python3 scripts/commerce_co_catalog_readiness.py \
  "$PRIVATE_STAGED_DIR/checkout-tax.json" \
  "$PRIVATE_WOO_TAX_EXPORT" \
  "$PRIVATE_VERIFIED_ERP_ACCOUNTS_JSON"
```

Later, once SUTS enrollment and home-rule remittance readiness are established,
enable `home_rule_suts` across all participating self-collecting home-rule
municipalities via standing business policy (no code change and no per-city entries):

```bash
umask 077
python3 scripts/commerce_co_dynamic_policy.py enable-route \
  --worker-config "$PRIVATE_CURRENT_WORKER_JSON" \
  --checkout-config "$PRIVATE_CURRENT_CHECKOUT_JSON" \
  --erp-site-config "$PRIVATE_CURRENT_ERP_SITE_CONFIG" \
  --route home_rule_suts \
  --account "$CONFIRMED_CO_SUTS_HOME_RULE_LIABILITY_ACCOUNT" \
  --remittance-channel colorado_suts_home_rule \
  --verified-erp-accounts "$PRIVATE_VERIFIED_ERP_ACCOUNTS_JSON" \
  --review-reference "$SUTS_ENROLLMENT_REVIEW_REF" \
  --new-tax-policy-id "$NEW_SUTS_TAX_POLICY_ID" \
  --new-routine-policy-id "$NEW_SUTS_ROUTINE_POLICY_ID" \
  --as-of "$(date -u +%F)" \
  --output-dir "$PRIVATE_STAGED_SUTS_DIR"
```

2. **Build, dry-run verify and promote the persistent ERPNext image (no database migration required):**

```bash
# Inspect current persistent image ID first for rollback approval.
APPROVED_BASE_ID="$(sudo docker image inspect rootedops-erpnext:version-16 --format '{{.Id}}')"
CANDIDATE_TAG="rootedops-erpnext:review-$(git rev-parse --short=12 HEAD)"

APPROVED_BASE_ID="$APPROVED_BASE_ID" FLIT_WHEEL="$PRIVATE_FLIT_WHEEL" \
  bash scripts/erpnext_image_candidate.sh --build --from-existing-image rootedops-erpnext:version-16 --tag "$CANDIDATE_TAG"

bash scripts/erpnext_promote_persistent_image.sh --candidate "$CANDIDATE_TAG" --dry-run

APPROVED_CANDIDATE_ID="$(sudo docker image inspect "$CANDIDATE_TAG" --format '{{.Id}}')"
APPROVED_BASE_ID="$APPROVED_BASE_ID" APPROVED_CANDIDATE_ID="$APPROVED_CANDIDATE_ID" \
  APPROVED_RECREATE_ID="$APPROVED_CANDIDATE_ID" \
  bash scripts/erpnext_promote_persistent_image.sh --candidate "$CANDIDATE_TAG" --recreate
```

3. **Refresh WordPress MU plugin and host commerce services:**

```bash
bash scripts/dank-wordpress-mu-preflight.sh --prepare
bash scripts/dank-wordpress-mu-preflight.sh --check "$REVIEWED_WP_CONTAINER"
bash scripts/deploy_commerce.sh --dry-run --dotenv .env --backup-dir "$PRIVATE_PRE_UPGRADE_BACKUP"
bash scripts/deploy_commerce.sh --dotenv .env --backup-dir "$PRIVATE_PRE_UPGRADE_BACKUP"
```

4. **Install the coordinated policy across all four participants and verify readback:**
   - Merge `$PRIVATE_STAGED_DIR/erp-site-config-patch.json` into the ERPNext site's private `site_config.json` (preserving `commerce_channel_tax_policy_history[previous_policy_sha256]`) and reload ERPNext workers.
   - Install `$PRIVATE_STAGED_DIR/commerce-order.json` to `/run/rootedops/commerce-order.json` and `$PRIVATE_STAGED_DIR/checkout-tax.json` to `/run/rootedops/commerce-checkout-tax.json` (mode `0600`, alongside their persistent private backups), update WordPress's configured `policy_sha256` to match `preparation-manifest.json`, and re-activate both `checkout-tax` and `admission` using `--confirm-policy-sha256` against the exact `/run/rootedops/` staged paths:

```bash
sudo install -m 0600 "$PRIVATE_STAGED_DIR/checkout-tax.json" /run/rootedops/commerce-checkout-tax.json
sudo install -m 0600 "$PRIVATE_STAGED_DIR/commerce-order.json" /run/rootedops/commerce-order.json
NEW_CHECKOUT_SHA="$(sudo sha256sum /run/rootedops/commerce-checkout-tax.json | awk '{print $1}')"
NEW_WORKER_SHA="$(sudo sha256sum /run/rootedops/commerce-order.json | awk '{print $1}')"

sudo python3 scripts/deploy_commerce_release_b.py hold --component admission
sudo python3 scripts/deploy_commerce_release_b.py activate --component checkout-tax \
  --config /run/rootedops/commerce-checkout-tax.json --confirm-policy-sha256 "$NEW_CHECKOUT_SHA"
sudo systemctl restart rootedops-checkout-tax.service
sudo python3 scripts/deploy_commerce_release_b.py activate --component admission \
  --config /run/rootedops/commerce-order.json --confirm-policy-sha256 "$NEW_WORKER_SHA"
sudo python3 scripts/deploy_commerce_release_b.py resume --component admission
# Re-enroll standing authorization so rootedops-tax-metadata.socket and checkout-tax both survive ordinary reboots:
ENROLL_SHA="$(sudo python3 scripts/deploy_commerce_release_b.py enroll \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["enrollment_sha256"])')"
sudo python3 scripts/deploy_commerce_release_b.py enroll --confirm-enrollment-sha256 "$ENROLL_SHA"
sudo python3 scripts/deploy_commerce_release_b.py standing
```

   - Readback verification: confirm `deploy_commerce_release_b.py catalog-status --component tax-metadata` reports `authorized: true`, `socket_state: "active"`, and `health.cache.status: "fresh"`; confirm `GET /health` on `rootedops-checkout-tax.service` reports `colorado_dynamic_jurisdictions: true`, `colorado_admin_metadata.status: "fresh"`, `colorado_admin_metadata.alert.level: "ok"`, and the exact `policy_sha256`; confirm `RoTaxMeta0000001` and `RoCatOutcomes001` are published in n8n; re-run `scripts/commerce_policy_renewal.py audit` against live private files (zero failures); and verify first-use synthetic calculation (including a non-private statutory destination such as Milliken `03-0097` and a fail-closed remittance-readiness check) on an isolated target before live traffic.

5. **Rollback (services, scheduler, cache permissions, policies, and ERPNext image):**

```bash
# Unpublish the n8n tax-metadata scheduler and fence the socket-activated endpoint cleanly:
python3 scripts/install_n8n_workflows.py unpublish --dotenv .env --workflow-id RoTaxMeta0000001
sudo python3 scripts/deploy_commerce_release_b.py disable-catalog --component tax-metadata
sudo python3 scripts/deploy_commerce_release_b.py hold --component admission
sudo systemctl stop rootedops-checkout-tax.service
# Preserve /var/lib/rootedops-tax-metadata (owner dankmushrooms:dankmushrooms, dir 0750, files 0640)
# so last-known-good cache/state and permissions remain intact (or restore from backup if reverting cache).
# Restore prior commerce-order.json, checkout-tax.json, ERP site_config.json and WordPress policy_sha256
# (keeping the rolled-back policy digest inside *_history while any orders signed under it finish reconciling).
sudo docker tag "$ROLLBACK_ERPNEXT_TAG" rootedops-erpnext:version-16
sudo docker compose --env-file ./.env -f docker/docker-compose.yml up -d \
  erpnext-apps-init erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-websocket erpnext-frontend
sudo systemctl start rootedops-checkout-tax.service
```

Never delete append-only `rootedops-co-evidence` rows in `wp_woocommerce_tax_rates` or `Commerce External Receipt` records during rollback; retain them intact for historical order display, ERP reconciliation and refunds.

Create a mode-0600 reviewed JSON manifest with up to 256 entries.
Each entry includes `jurisdiction` (`level:id`), `authority` (the
provider name), `tax_type`, and `fraction` (for example `"0.0346"`).
Run the first command to preview on the isolated reviewed target. Run
the second only after separate authorization for the target. The
manifest path is inside the WordPress CLI container.

```sh
docker compose --env-file "$PRIVATE_ROOTEDOPS_ENV" -p "$REVIEWED_WP_PROJECT" -f docker/docker-compose.dank-wordpress.yml run --rm --no-deps -T --volume "$PWD/scripts/commerce_co_woo_rates.php:/tmp/rootedops-co-woo-rates.php:ro" --volume "$PRIVATE_RATE_MANIFEST:/tmp/rootedops-co-rates.json:ro" dank-wordpress-cli eval-file /tmp/rootedops-co-woo-rates.php preview "$REVIEWED_WOO_HOST" /tmp/rootedops-co-rates.json
docker compose --env-file "$PRIVATE_ROOTEDOPS_ENV" -p "$REVIEWED_WP_PROJECT" -f docker/docker-compose.dank-wordpress.yml run --rm --no-deps -T --volume "$PWD/scripts/commerce_co_woo_rates.php:/tmp/rootedops-co-woo-rates.php:ro" --volume "$PRIVATE_RATE_MANIFEST:/tmp/rootedops-co-rates.json:ro" dank-wordpress-cli eval-file /tmp/rootedops-co-woo-rates.php apply "$REVIEWED_WOO_HOST" /tmp/rootedops-co-rates.json
```

Install the returned Woo row ID crosswalk in the reviewed private policy.
Never assign the `rootedops-co-evidence` class to products or shipping.
The cart hook selects those IDs from the verified determination. Rerun
preview after any interrupted apply. Retain prior versions. Set the
restricted GIS key in the checkout-tax role as documented above and expose
`/calculate` and `/verify` only on the private authenticated ingress.
Allow at least seven seconds for the bounded checkout request. After the
isolated browser, provider, financial and fulfillment gates pass, install
the same policy in checkout, ERP and the admission worker. Set
`ROOTEDOPS_CO_DYNAMIC_TAX` and `ROOTEDOPS_CHECKOUT_TAX_REQUIRED` together
in the reviewed Woo configuration. Then activate routine admission under
the existing restore authorization procedure. A rate or authority change
requiring a new manifest entry must be reviewed before the affected route
can capture payment.

For rollback, fence routine admission and stop the verifier using the
documented commands above. Restore the previous coordinated policy and
Woo flags and retained ERP image. Keep native row IDs, signed proofs and
private credential permissions. Drain or explicitly reconcile paid orders
against the prior signed policy before retiring its effective window.

Run the offline catalog readiness report using mode-0600 JSON inputs.
The Woo export maps numeric product or variation IDs to `tax_status` and
`tax_class` only. The ERP export lists account names already verified as
active tax liabilities for the target company. Keep the report private.

```sh
umask 077
python3 scripts/commerce_co_catalog_readiness.py "$REVIEWED_CHECKOUT_CONFIG" "$PRIVATE_WOO_TAX_EXPORT" "$VERIFIED_ERP_TAX_LIABILITIES" > "$PRIVATE_CO_READINESS_REPORT"
```

When changing the active tax policy, install any still-needed prior
prepayment policies in `channel_tax_policy_history` in the worker and
`commerce_channel_tax_policy_history` in the ERP site config. Key both
maps by the exact prior canonical policy digest. Keep the merchant and
site scope identical. ERP rechecks the original signed proof, date,
classification and accounting before accepting a retained policy. Retire
a historical entry only after confirming its paid receipts and retries
are reconciled.

### ERP Item tax reviews and catalog policy compilation

The Inventory & Commerce Mapping workspace links to the authoritative ERP
Item. In that Item's **Commerce** menu, open **Tax Classification**. The dialog shows the
current, scheduled and earlier reviews; the empty form below them records a new review.
Accounts Managers and System Managers can record reviewed culinary food,
ordinary merchandise, cultivation supplies, or labeled supplements. The
ERP session records the reviewer. A prior effective date cannot be edited
or reused. Preserve older review records and the signed policy that refers
to them. The old ERP site-map lookup remains available for previously
issued policies. A classification candidate in the mapping form or export
requires an explicit ERP review before it participates in a compiled policy.

Install the ERP app image from the coordinated RootedOps revision, run
the normal ERP application migration, and apply MushroomProcess migration
080 after migration 079. Reprovision and verify the restricted catalog
roles from the matching MushroomProcess revision. Import the canonical
Appsmith export for that revision. Reviewers need Item read access and an
ERP accounting review role. Keep the automation principal on read access
to ERP Item and Commerce Channel Mapping; it needs no authority to approve
reviews. Geographic Eligibility on the same ERP Item has its own dated
reviews and applies independently of tax. Keep geographic checkout and
dispatch enforcement inactive until both channel integration points and
policy coverage have been tested.

Use a mode-0600 connection JSON containing `mp_dsn`, `site_key`,
`erp_origin`, `erp_authorization`, `woo_origin`, and `woo_authorization`.
Use the restricted catalog worker DSN and credentials scoped to the
target. The storefront hostname and commerce ledger site key are separate.
The historical pilot config and running stock service configuration are
independent of the future restricted tax and order-worker service files.
No publication or activation commands follow from finding those paths.

```sh
umask 077
python3 scripts/commerce_catalog_tax.py snapshot "$PRIVATE_CONNECTION" "$NEW_SNAPSHOT"
python3 scripts/commerce_catalog_tax.py preview "$NEW_SNAPSHOT" "$BUSINESS_POLICY_CONFIG" "$NEW_PREVIEW" --candidates "$REVIEWED_CANDIDATES"
```

An optional `--woo-export` on snapshot helps expose published products
without a verified mapping. The review payload requires exact matching
ERP channel mapping, MushroomProcess mapping and Woo product/variation
identity. A SKU by itself is insufficient. Add reviewed draft mapping IDs
with `--include-draft` only after completing identity review. Blocked
active mappings prevent grading the candidate ready. The preview rebuilds
only Item classification and catalog mapping portions. Collection, nexus,
freight, fee and liability policy remain separately reviewed.

The approved Woo update touches only `tax_status=taxable` and the empty
native `tax_class`. Culinary food still participates in local tax
calculation. Run the command only after separately approving the target
and the exact preview digest. Collect a fresh snapshot after applying.

```sh
python3 scripts/commerce_catalog_tax.py apply-woo "$PRIVATE_CONNECTION" "$APPROVED_PREVIEW" --approve "$PREVIEW_SHA256" --woo-origin "$REVIEWED_WOO_ORIGIN"
python3 scripts/commerce_catalog_tax.py record-readbacks "$PRIVATE_CONNECTION" "$READBACK_PREVIEW" "$ACTIVE_POLICY_DIGESTS"
```

Record observed installed digests for checkout, Woo, admission worker and ERP
in the protected `ACTIVE_POLICY_DIGESTS` file. Empty or mismatched inputs
leave policy readiness pending. Stage the compiled policy with the existing
policy and history procedures. Keep payment and admission fenced until
all four surfaces have been checked and smoke-tested. Put the approved
active digest in the MushroomProcess catalog channel config only after
the coordinated rollout is authorized. Status readback never changes stock
or activates a mapping. Keep historic reviews, policy versions and the
private deployment receipt in backups. Recovery runs with the tax and
admission authorization markers absent until readback passes again.

#### WordPress runtime preflight

Use the actual Compose project name and public hostname. Mount the reviewed
PHP file explicitly, with no credentials in the mount. Use the explicit
protected dotenv path and pass the read-only file through WP-CLI.

```sh
docker compose --env-file "$PRIVATE_ROOTEDOPS_ENV" -p "$REVIEWED_WP_PROJECT" -f docker/docker-compose.dank-wordpress.yml run --rm --no-deps -T --volume "$PWD/scripts/commerce_woo_tax_preflight.php:/tmp/rootedops-woo-tax-preflight.php:ro" dank-wordpress-cli eval-file /tmp/rootedops-woo-tax-preflight.php "$REVIEWED_WOO_HOST"
bash scripts/dank-wordpress-mu-preflight.sh --check "$REVIEWED_WP_CONTAINER"
```

The MU check validates that the live service mounts each reviewed source
read-only, that UID 33 can read a nonempty plugin, and that the content
matches the checkout. A runtime preservation override from an earlier
deployment must be reconciled against this revision's mounts before
recreation. Keep the plugin disabled until the native checkout test and
installed runtime readback pass. A separate approved rollout is required
to recreate the WordPress service.

Stage rate changes separately from Item classifications. Use the existing
reviewed Colorado evidence format from exact authoritative lookups. The
rate preview emits append-only native rate manifests in batches of at most
256 and reports unknown jurisdictions or tax types separately. Review
each manifest and keep the exact previous rates and liability policy.

```sh
python3 scripts/commerce_catalog_tax.py preview-rates "$BUSINESS_POLICY_CONFIG" "$REVIEWED_GIS_EVIDENCE" "$NEW_RATE_PREVIEW"
```

Retain individual jurisdiction, tax type and location evidence even when
several state-administered jurisdictions use an approved shared clearing
liability. Use a distinct independently remitted liability where the
accounting review requires it. Compare existing account usage and
remittance periods before adding any account or reusing a generic rate
account. This candidate does not assign production accounts.

### Restricted catalog reconciliation candidate

Keep the catalog timer off on recovered hosts. The reconciliation client
requires MP migration 081 and a separately enrolled channel. It is not a
standalone activation procedure. The current checkout health endpoint
alone is insufficient. Before installation each participant needs an
authenticated adapter implementing the following contract on a distinct
private HTTPS origin.

* POST `/catalog/v1/stage` must validate the previous digest, immutable
  business terms, enrolled site, exact MP revisions and ERP reviews.
  Retain the previous policy, fence new products and ensure compatibility
  before acknowledging the job. Reject a competing job until resolved.
* POST `/catalog/v1/activate` selects that staged job idempotently. Serve
  only active mappings and retain prior versions for historical quotes.
* GET `/catalog/v1/observed/{job}` must read the running participant's
  selected policy and active mapping digests. Do not echo a requested
  digest or substitute an installation file for runtime evidence.

Provision separate scoped authorizations for checkout, Woo, worker and
ERP in `participants` with each participant's `origin` and `authorization`.
Use the snapshot connection fields plus the pinned `channel_tax_policy`.
Require a Woo proxy restricted to tax fields on reviewed unsellable drafts.
Do not use shared Appsmith credentials. The service requires both private
`/run/rootedops/catalog-tax.json` and a separate volatile
`/run/rootedops/catalog-tax-authorized` marker. Do not back up either.
Use a single timer host and fence the previous host before failover.

The worker polls immutable effective reviews, stages an active allowlist
and a separate reviewed cohort, verifies Woo tax fields and all four
participants, then commits readiness with MP's revision check. It does
not activate a mapping. Refresh Mapping after approval and again after
activation. A changed revision creates a new job. After four failed
attempts investigate the job history before administrative recovery.
Stop and drain the timer before backing up the private StateDirectory
`rootedops-catalog-tax`. Preserve its complete SQLite database with MP
commit receipts, retained policies and ERP review history. Verify them
together before authorizing a recovered publisher.

On the checkout host, set `COMMERCE_CHECKOUT_CATALOG_RUNTIME` to the
checkout participant’s generated policy path. The verifier reads the
current atomic generation and checks it against the enrolled store and
merchant. A missing or invalid generated file stops checkout proof issuance.
After a catalog change, verify checkout observes the new digest without
restarting the service.

#### Candidate participant bindings

Run one instance of `scripts/commerce_catalog_participant.py PRIVATE_JSON`
per role on loopback behind the role's private TLS ingress. No installation
or enrollment is automatic. The JSON contains `party` (erp, worker, woo or
checkout), `port`, a unique `authorization` header of at least 40 bytes,
`state` (private durable directory), `runtime` (absolute private JSON file
owned by the service account), `source` (readback connection fields for
`commerce_catalog_tax.collect`) and `probe` (fixed argument array starting
with an absolute executable path). Use separate read credentials. Only
the Woo participant needs a tax projection capability. The coordinator
sends a staged change to POST `/catalog/v1/project`. A fresh review,
draft status, exact identity and before-state are required. Keep catalog
edits fenced during rollout. The Woo REST write has no atomic comparison
against a concurrent product publish.

Mount the parent directory for atomic replacement. Use a single writer
per config and retain the stage directory across restarts. The ERP target
is the site's private configuration with `commerce_channel_tax_policy`.
The others start with the enrolled `channel_tax_policy`. The Woo sidecar
also needs the pinned `site_key` and `policy_sha256`. Set
`ROOTEDOPS_CHECKOUT_CATALOG_FILE` to that sidecar only with the required
gate and the private verifier filter already configured. Use the worker's
dynamic reviewed mode. Never use a production config for synthetic tests.

The probe must output one JSON object within five seconds. Invoke the
actual runtime using a local, operator-owned wrapper where necessary.

* ERP uses bench execute `rootedops_commerce.item_tax_review.catalog_observed`
  for the enrolled site.
* Woo uses WP-CLI eval-file `scripts/commerce_woo_catalog_observed.php`.
* Admission uses `production_order.py catalog-observed --config FILE`
  with the worker's existing private environment.
* Checkout uses authenticated GET `/health` on the private verifier.
  Require HTTP success and keep the token out of command arguments.

An unobserved job fences competing stages. On timeout inspect the
private packet, previous digest, active job and MP receipt before retry.
A changed cohort during partial activation requires fenced operator
recovery. A failed observation on a previously ready job returns
`policy_pending`. This does not revoke a prior MP readiness receipt.
Keep activation disabled until the complete private binding is verified.

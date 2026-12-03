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

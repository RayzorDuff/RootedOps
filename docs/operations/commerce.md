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

## Shipping cost reconciliation (staging)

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

RootedOps .env.example defines the proposed disabled COMMERCE_POSTAGE_* and MP_SHIPPING_ACCOUNTING_PASSWORD contract. Deployment projection into the existing ERP site configuration is pending; do not manually enable or submit journals. Migration 066 cost events lack immutable carrier environment provenance: production reconciliation and live ERP endpoint are explicitly blocked until MP provides durable provenance and tests reject TEM/unknown evidence, including restored databases. Draft acknowledgements require the exact amount and draft receipt status; they are not evidence of posting or settlement. TEM/synthetic journals belong exclusively in disposable staging ERP. Review actual shipping expense, clearing liability, existing credit card liability and cost center before configuring; never book a card authorization hold as postage. EPS/card settlement reconciliation is a separate increment.

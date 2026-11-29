# MushroomProcess #127 — shipping integration

MushroomProcess owns assignment, box membership, actual postage/refunds, saved
label bytes, print attempts and physical handover. RootedOps retains the existing
quantity/tracking bridge and idempotent stock-neutral ERP fulfillment receipts.
No checkout-rate, order revenue, stock, merchant account or production service
changes are included here. No new hostname is required.

## Boundaries and gates

The 066 MP schema queues existing Woo/ERP shipment acknowledgements only at actual
handover. Each assignment retains its original movement reference, so partial and
multi-box dispatches use the existing retry contracts. Per-box tracking is copied
to the associated movement packages. The Woo compatibility plugin already displays
tracking and completes an order only when all purchased quantities have receipts.
Installed Woo native fulfillment API/version acceptance is still required before
replacing that bridge; this change does not infer installed capabilities.

Actual postage costs/refunds are independent from the customer-paid shipping
charge. `postage_reconciliation.py` signs immutable MP cost references; the ERP
`rootedops_commerce.postage.record` boundary verifies the signature, site scope,
accounting role, company and USD posting accounts. It creates **draft** Journal
Entries using the existing durable external receipt registry. Same reference and
payload return the same ERP result; conflicting evidence needs reconciliation.
Refunds must refer to an acknowledged original purchase of the same amount/company.
No stock movement, Sales Invoice modification or revenue recalculation occurs.

An accountant must review the shipping expense and funding/clearing account pair
before enabling configuration. The funding account depends on the approved USPS
Payments arrangement; do not assume ordinary website credit-card billing applies.
No account is created, selected or enabled by the example configuration. Draft
review/submission is separate from outbox acknowledgement. ERP native endpoint
acceptance against a disposable Frappe site remains required before deployment.

## Isolated deployment commands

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

## Backup and restore acceptance

`backup/backup-stack.sh` already dumps the complete MP bridge database; the new
shipping tables and bytea PDF artifacts require no separate external storage
service. Existing ERP backups include Journal Entries and Commerce External
Receipts. Protect the dump and private site configs as sensitive data. On a fresh
isolated restore, compare box/unit/audit/cost/print-job counts and saved label
SHA-256 values; preserve purchase UUIDs, ERP external receipt keys and print tokens.
Keep USPS, n8n shipping print, all physical printers and dispatch/accounting workers
disabled during restore. Reconcile purchasing/uncertain/Printing/refund_pending
states before enabling anything. A restored database must never replay purchases
or automatically print queued labels. These live restore checks are still pending.

## Existing USPS application and credential investigation

Raymond reports the approved DANK MUSHROOMS developer app was created November 15,
2026 and has Default Access; reuse it without modifying checkout settings. The
shipping location is Ready to Ship and compatible JADENS 4 × 6 stock is available.
Credit card payment configuration was submitted with a $500 preauthorization
selection, but confirmation is pending. Domestic Labels v3, Payments v3 and Carrier
Pickup v3 access have been requested. Those facts are operator-reported, not a
claim that production label/payment API acceptance is complete.

No USPS credential setup is tracked in current RootedOps sources. To investigate
the installed Woo plugin **without returning credential values**, run this
read-only script through WP-CLI in the authorized environment:

```sh
wp eval-file scripts/commerce_usps_readiness.php
```

It reports only public USPS plugin name/version, active status, hashed option
identities and credential-presence booleans. It makes no network request, changes
no option and does not export, rotate, regenerate or display keys. Actual storage
protection/validity is not inferred. A presence-only PHP harness verifies redaction
in CI. The installed-environment run is pending; no production console/credential
access was available in this work session. If credentials are present, configure
reuse privately on the server while preserving all Woo settings. Never paste them
into chat, issue comments or git. New application creation is unnecessary.

## Rollback

Disable `commerce_mp_postage.enabled`, stop invoking the reconciler and restore the
previous application image/source through the normal workflow. Keep existing
draft JEs, external receipts and MP cost outbox rows as audit evidence; do not
delete them or restore an old whole database over live commerce data. Existing
order, payment, stock publication and shipment reconciliation paths are unchanged.

# Commerce integration source

RootedOps maintains this implementation beside its source. Current responsibilities, contracts and supported tasks are described in [the maintained reference](../../docs/engineering/specifications/commerce.md).

Use actual module signatures and CLI help when changing code; historical installation state is not a current API contract. Detailed original explanations remain in the [engineering source index](../../docs/engineering/archive/README.md).

### Delivery and collection completion

Install the matching fulfillment MU plugin and worker together. Dispatch records movement only.
Automatic completion defaults off. Preserve the notification cutoff. Set a separate
`completion_start_iso` with an explicit timezone at the approved new-order boundary and
`complete_orders` to true only after validating Woo status hooks, Clover dispute handling,
payment match and zero-balance table access, and mail routing. Use the existing private
notification configuration and systemd credential projection. A provider dispute must
place the order on hold or veto `rootedops_mp_allow_completion` before enabling completion.

A package must have terminal evidence and its own Woo receipt. The worker compares
box assignments to every purchased line and matches captured payment or an ERP-backed
zero balance. Woo rechecks live quantities and payment identity under its order lock.
Package emails stay method-specific. Any sent terminal package receipt suppresses
the native completed-order message, including deferred mail. Otherwise Woo owns that
message. Never replay package mail to repair status.

With the timer paused and the same private environment as the notification unit, run
`shipment_notifications.py reconcile-completions --config PATH --order-id ID`
through the service Python interpreter. The preview uses an in-memory ledger.
Review payment, disputes, quantities, delivery times and prior email receipts. Only
after the independent review below append `--apply --ledger PATH_TO_SERVICE_LEDGER`
and the required review file argument.
A review result, missing receipt or ambiguous response requires independent Woo
readback before any retry. A duplicate or reconciled completion requires the Woo
receipt's `evidence_sha256` to match the persisted local claim. Investigate
`completion_conflict` without replaying Woo hooks. Never clear the ledger. Confirm one completed status,
one order receipt, unchanged stock and financial references, and no duplicate mail.

The `rootedops_mp_allow_completion` filter requires a signed single-order clearance.
The trusted worker attests MP line allocation and payment checks.
Manual actual postage requires the recorded purchase reference and nonnegative
amount. Native purchased labels also require print confirmation.
Any sent terminal package suppresses native completion mail across the order,
including deferred sends and manual resend through the same Woo filter.
Review mixed receipts before activation. Recorded status does not prove mail
delivery. Quarantine partial_completion and missing_or_invalid_completion.
Compare persisted Woo status, receipts, hooks, stock and ledger before any
separately approved repair. Never delete history or replay package events.

#### Individual Clover recovery

Keep scheduled completion disabled. Recovery retains the notification and Woo
cutoffs, line coverage, ERP payment match, terminal receipts and order lock.
Use it only for a reviewed processing order with a positive USD Clover payment.
Other gateways and routine workers have no clearance here. Zero-balance orders use
their own policy and key, described in the
[ordinary operating policy](../../docs/operations/commerce.md#ordinary-operating-policy).

1. Run the single-order preview above. Save the evidence digest and
   `terminal_email_sent` result privately. Check the Woo order ID, display
   number, payment ID, amount and currency against the merchant transaction
   and ERP payment. A recorded pickup receipt leaves native Woo mail eligible.
   A sent local delivery receipt suppresses completion mail. Do not apply if
   sending an eligible email has not been separately authorized.
2. Check the exact transaction and merchant in the acquiring processor's
   authenticated dispute and chargeback system. For a Fiserv account with
   [Dispute Manager](https://merchants.fiserv.com/en-us/customer-center/merchants/frequent-support-topics/),
   check the full relevant history including open and resolved cases. Confirm
   account coverage, data currency and the processor transaction crosswalk.
   Stop if the portal is unavailable, delayed, lacks coverage or shows any
   conflicting case. Absence of Woo flags or a successful charge cannot
   establish clearance. This is a human attestation, not a disputes API.
3. In a private regular JSON file (0600) record exactly these fields.
   Use strings for IDs and decimal total. Replace every placeholder from the
   independent review. The timestamp is Unix seconds at the actual check.
   Retain a private audit record referenced by `reference`. Never put card
   details in the file.

```json
{
  "order_id": "ID", "number": "DISPLAY_NUMBER", "merchant": "MERCHANT_ID",
  "payment_id": "CLOVER_TRANSACTION_ID", "currency": "USD", "total": "0.00",
  "source": "acquirer_dispute_manager", "reviewer": "OPERATOR_ID",
  "reference": "PRIVATE_REVIEW_REFERENCE", "checked_at": 0,
  "dispute": "unknown", "chargeback": "unknown",
  "evidence_sha256": "PREVIEW_DIGEST", "terminal_email_sent": false
}
```

4. Only after both checks establish `clear`, supply those two results and
   append `--completion-review PATH` to the individually approved apply
   command above. Run in a restricted, one-shot process. It requires the
   existing `CLOVER_LIVE_MERCHANT_ID`, `CLOVER_LIVE_PRIVATE_KEY` and
   `CLOVER_LIVE_PLATFORM_TOKEN` plus an independent random 32-byte
   `ROOTEDOPS_COMPLETION_KEY` encoded as 64 lowercase hex characters.
   The Woo host must independently pin the corresponding private PHP
   constants `ROOTEDOPS_COMPLETION_KEY` and `ROOTEDOPS_CLOVER_MERCHANT`.
   Never grant the signing key or Clover credentials to notification timers,
   webhook senders or REST clients. Provisioning requires separate approval.
5. The worker fetches the [charge](https://docs.clover.com/dev/docs/get-a-charge-tutorial)
   and merchant payment with expanded refunds and card transaction via
   authenticated GET. Both must match the reviewed order and full amount.
   The signed request expires five minutes after the dispute check. Woo
   verifies it against the exact event, store, merchant, current payment and
   terminal mail decision. A changed snapshot or expired review requires a
   fresh preview and fresh independent checks. Do not replay an uncertain POST.

#### ERPNext delivery status

MushroomProcess owns physical units. The existing authenticated
`acknowledge_shipment` path deduplicates movement references and updates
`Commerce Order State.fulfilled_quantities`. Movement coverage alone does
not establish delivery. Terminal evidence and Woo readback establish
completion. The next admitted Woo revision updates the linked commerce
state. With the Sales Invoice's stock update off and no stock-posting
Delivery Note, the native Sales Order may still show `To Deliver`.

From an authorized bench session inspect the linked documents read-only with
`bench --site SITE execute rootedops_commerce.fulfillment.inspect_lifecycle --args '["danks.store","ORDER_ID"]'`.
Compare unacknowledged quantities by line with MP movements and compare the
last Woo revision's status with current Woo readback. Investigate missing or
conflicting movements separately. Do not fabricate deliveries, write native
delivery percentages, close the order to hide remaining quantities or replay
payments. The external fulfillment view leaves ERP stock and financial
ledgers unchanged.

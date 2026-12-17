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
after explicit per-order approval append `--apply --ledger PATH_TO_SERVICE_LEDGER`.
A review result, missing receipt or ambiguous response requires independent Woo
readback before any retry. A duplicate or reconciled completion requires the Woo
receipt's `evidence_sha256` to match the persisted local claim. Investigate
`completion_conflict` without replaying Woo hooks. Never clear the ledger. Confirm one completed status,
one order receipt, unchanged stock and financial references, and no duplicate mail.

Completion is denied until a separately reviewed order-specific filter on
`rootedops_mp_allow_completion` returns true using current independent dispute
clearance. Missing or stale clearance must veto. Never install an unconditional
allow filter. The trusted worker attests MP line allocation and payment checks.
Manual actual postage requires the recorded purchase reference and nonnegative
amount. Native purchased labels also require print confirmation.
Any sent terminal package suppresses native completion mail across the order,
including deferred sends and manual resend through the same Woo filter.
Review mixed receipts before activation. Recorded status does not prove mail
delivery. Quarantine partial_completion and missing_or_invalid_completion.
Compare persisted Woo status, receipts, hooks, stock and ledger before any
separately approved repair. Never delete history or replay package events.

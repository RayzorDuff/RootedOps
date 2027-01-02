# Integration placement outside n8n

Status: accepted by the operator on 2027-01-01 (#404). Nothing here deploys or activates anything.

## Context

The [integration architecture](../specifications/integration-architecture.md) makes n8n the default for work between applications and asks for a recorded decision for each other path. The [audit](../specifications/integration-inventory.md) found paths that had run outside n8n without one.

## Decisions

| Path | Decision | Reason | Review when |
| --- | --- | --- | --- |
| Checkout tax calculation | Keep the synchronous service | It answers inside the payment request, which cannot wait for a workflow run | #364 changes which checks may refuse checkout, or the tax provider changes |
| USPS postage purchase and cancellation | Keep the restricted worker. n8n may request work and show results through narrow authenticated interfaces; it never receives carrier purchase credentials | It spends money, and an uncertain purchase must stop for review | USPS credentials, the carrier or the purchase interface changes |
| Routine USPS pickup scheduling | Make it remotely operable through n8n | It is ordinary business work and now needs a terminal | The n8n path is accepted, or pickup starts to need purchase authority |
| Order operator API | Keep the synchronous API between the Fulfillment page and RootedOps | The page needs the answer at once, and a workflow would copy the actor token into execution data | Order admission has moved to n8n (#408) |
| Bank CSV import | Keep it in n8n as an authenticated fallback | Plaid coverage is not yet verified | Plaid account coverage and reconciliation are verified; then decide on retirement |
| Native application jobs, hardware workers, backup and recovery | Keep outside n8n | They work inside one application, need local hardware, or must work when n8n does not | One of them starts to move business data between applications |

## Consequences

- The inventory marks the first three services that stay outside n8n as `approved` and links here.
- Native application jobs are jobs such as payroll email and the Plaid synchronization inside ERPNext. The ERPNext job that sends customer changes to WooCommerce crosses applications and still moves under #406.
- Pickup scheduling needs an endpoint that can only schedule, read and cancel pickups. It must not expose the purchase command.
- The bank CSV route must not be published without a Header Auth credential.

## Alternatives

- Moving checkout tax or order decisions into workflows would add a failure point to payment and fulfillment without adding durability.
- Giving n8n the carrier purchase credentials would widen who can spend money.
- Retiring the bank CSV import now could leave accounts without a way to import statements.

# Administrator orders and cash

## Context

WooCommerce sets a cash-on-delivery order to `Processing` before anybody has paid, and an administrator can set any order to that status. The commerce integration admitted only orders with a Clover capture or a reviewed zero balance, and only checkout requests asked the tax service. Orders entered by an administrator therefore had no tax and no evidence, and a cash order had no path to preparation, accounting or completion.

## Alternatives

- **Treat `Processing` or WooCommerce's payment date as payment.** Rejected. Neither shows that money was received.
- **WooCommerce tax rates for administrator orders.** Rejected. This would be a second source of rates beside the ERPNext-reviewed policy.
- **An n8n workflow that posts receipts to ERPNext.** Rejected for this step. The existing order worker owns the financial ERPNext identity, the evidence keys and the exact order link. A workflow would need copies of them, or a new endpoint in front of the same code.
- **A Clover record for cash.** Rejected. It would be fabricated evidence.

## Decision

- Administrator orders use the same tax calculation and verification endpoints as the checkout.
- Cash has its own version of the tax proof. It proves the order and its tax, never a payment.
- The operator's receipt in MushroomProcess is the only evidence of a cash payment. ERPNext posts from that receipt, and WooCommerce is updated last.
- An unpaid order can be prepared only for an exact delivery method named in the reviewed policy. MushroomProcess refuses to confirm its handover before payment.
- Automatic completion of orders paid in cash has a separate policy, key and scope.

## Consequences

Receipts are posted at the start of the existing order worker cycle, with a time limit so that they cannot delay the admission of other orders. The operator approved this step in the existing worker. New workers use n8n, as the integration architecture requires. If order admission moves to n8n, this step moves with it.

A policy must stay in the retained ERPNext history while cash orders that it admitted are open. Partial payments, split payments and cash refunds need a separate design.

The contract is in [Commerce](../specifications/commerce.md#cash-orders); operation is in [Commerce integrations](../../operations/commerce.md#orders-paid-in-cash).

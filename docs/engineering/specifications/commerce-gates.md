# Commerce gate inventory

What can stop a product, a checkout or a delivered order, and why. Use it before adding a gate: extend an existing one, or show why none of these covers the risk.

Scope: source on `main` at `393489c4`, WooCommerce 11.2.3. It describes what the code can do. Which settings are active in production needs an operator's read-only check, listed [below](#to-confirm-in-production).

| Disposition | Meaning |
| --- | --- |
| Retain | protects money, tax, stock, identity or a legal rule, and native WooCommerce does not do it |
| Simplify | the rule stays; its effect on people or its dependencies can be smaller |
| Retire | only served an earlier integration design. Needs the owner's approval and the production check first |

## Before payment

| Gate | Owner and source | Protects | When it refuses | Native in Woo | Disposition |
| --- | --- | --- | --- | --- | --- |
| Tax verification on classic, Blocks and order-pay checkout | ERPNext policy; `rootedops_checkout_tax_gate` | the customer is charged the correct tax, with evidence for the exact order | wrong or unknown tax, or no answer within 7 seconds | No | Retain. Simplified: the message now says what the customer can do |
| Collection, remittance and freight scope | ERPNext policy; `co_gis_policy.py` | no tax is collected without an approved way to remit it | route not approved, municipality unknown, paid freight not reviewed | No | Retain. Legal and policy decisions, see #346 and #245 |
| No-collection decision for other states | ERPNext policy; `channel_tax.py` | no sale is treated as tax-free without a review | state without a reviewed decision | No | Retain, see #246 |
| Product identity and tax class | ERPNext; `checkout_catalog.py` | the right Item and tax class | no mapping, no class, disabled Item, ERPNext away for over an hour | No | Retain. No second product list; one classification per product |
| Payment method listed in the tax configuration | `gateways` in `rootedops_verify_before_payment` | only payment methods whose evidence can be checked | enabled in Woo but not listed | Partly | Retain until the processor work (#375) decides |
| Cash only for named methods | `woocommerce_available_payment_gateways` filter | no unpaid parcel | hides cash; refuses nothing else | Partly | Retain |
| Coupon funding | `channel_tax.py` | discounts that change the taxable amount | a coupon without reviewed funding in a limited policy | No | Retain. Native coupons stay allowed by the standing policy |
| Stock lock | MushroomProcess projection; `rootedops_mp_lock` | no overselling while stock is published | another request holds it for 15 seconds | No | Retain, see below. Simplified: checkout now answers with a message |
| WordPress policy digest equals the tax service's | `policy_sha256` | both sides use the same reviewed policy | during a policy change that updated one side only | No | Simplify later: accept the previous digest for a short, reviewed overlap |
| Catalog sidecar file | `ROOTEDOPS_CHECKOUT_CATALOG_FILE`, `COMMERCE_CHECKOUT_CATALOG_RUNTIME` | the earlier four-participant catalog rollout | a missing file refuses every order | No | Retire. Checkout reads ERPNext directly |
| Separate signed jurisdiction note | `rootedops_checkout_jurisdiction` | the resolver used before dynamic Colorado tax | never by itself; the note is left out | No | Retire once no open order or policy uses it |

An order with nothing to pay passes the same tax check without a payment method. A discount never skips the check, and a zero total never creates payment evidence.

### Why the stock lock stays as it is

One database lock covers each request that saves an order or changes stock, until that request ends. A checkout therefore holds it while the tax service and the payment provider answer, and a second customer can wait.

Releasing it earlier was considered and rejected:

- WooCommerce 11.2.3 saves no order while the customer fills in the Blocks checkout, so skipping draft orders would not shorten any wait.
- The reservation before payment reads the published quantity. Without the lock, stock publication could lower it in between, and the last unit could be sold twice.
- Taking the lock only at stock reduction would move a failure from before payment to after it.

A different design, such as a lock per product, needs measured waiting times from production first.

## Creating and publishing a product

Not changed here. Ordinary draft creation does not depend on checkout, tax or accounting readiness.

| Gate | Protects | Disposition |
| --- | --- | --- |
| SKU, Item and source key must match exactly | stock and orders reach the right product | Retain |
| One **Publish & Activate** approval of content, price, visibility and class | the operator's decision | Retain. It replaced separate approvals |
| Price in ERPNext and WooCommerce equals the approved price | the customer sees the approved price | Retain |
| Classification by an ERPNext user with the accounting role | tax responsibility | Retain |
| Item Group and classification lists refreshed every 12 hours | choices in a form | Simplify: look them up on demand through n8n, see #293 |
| `legacy_24` catalog mode | the first 24 products | Retire after the production check |
| Tax reconciler with four participants (`rootedops-catalog-tax.timer`) | agreement between copies of a product list that checkout no longer uses | Retire, see below |

**Remaining work of #252.** The open items from pull request #273 repair and extend the four-participant rollout. Since products are identified and classified in ERPNext at checkout, that rollout decides nothing for an ordinary sale. Recommendation: do not port them, and retire the reconciler. Owner decision needed.

**Geographic product rules (#251).** ERPNext holds versioned reviews and `geographic_eligibility.py` evaluates them, but neither checkout nor dispatch calls it. Enforcement is a policy decision for products that need it, not a gate for ordinary products.

## After the sale

None of these can refuse a checkout.

| Gate | Protects | Disposition |
| --- | --- | --- |
| Admission: signed tax proof, matching payment, classified Items | correct accounting and stock holds | Retain |
| Payment and receipt matching | no order is treated as paid without evidence | Retain |
| Completion only from delivery records | no completed order that was not handed over | Retain. The #355 pull request turns the error page into a notice |
| Older orders need a reviewed batch | the policy start date is not moved | Retain |

## To confirm in production

Read-only, by an operator, without values in an issue:

1. Are `ROOTEDOPS_CHECKOUT_CATALOG_FILE`, `COMMERCE_CHECKOUT_CATALOG_RUNTIME` and the filter `rootedops_jurisdiction_configuration` set?
2. Is `rootedops-catalog-tax.timer` enabled, and is `catalog_mode` `dynamic_reviewed`?
3. How often did the log `rootedops-checkout-tax` record each `error=`, and did customers meet `Inventory publication busy`, since 1.8.0?

## Evidence for tax scenarios (#346)

All synthetic. They show calculation and refusal, never a right to collect.

| Scenario | Test |
| --- | --- |
| First sale in a state-administered town, by card and cash | `test_commerce_dynamic_jurisdictions.py`, unseen town |
| SUTS and direct home-rule towns; route not approved | `test_commerce_dynamic_jurisdictions.py`, `test_commerce_co_upstream_tax.py` |
| Same ZIP code, different boundaries | `test_commerce_dynamic_jurisdictions.py` |
| Rate change on January 1, earlier order still valid | `test_commerce_dynamic_jurisdictions.py` |
| Discounted, zero balance, pickup, delivery, paid freight | `test_commerce_dynamic_jurisdictions.py`, `test_commerce_zero_balance.py` |
| Recalculate by an administrator, cash | `tests/php/commerce-admin-orders-native.php` |
| Customer messages and a busy store | `test_commerce_checkout_refusals.py` |
| Real WooCommerce, classic and Blocks hooks | `tests/php/commerce-checkout-tax-native.php` |

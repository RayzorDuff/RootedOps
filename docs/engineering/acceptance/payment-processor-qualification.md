# Payment processor qualification and in-person sales

Status: audit and plan of 2027-01-01 for RootedOps [#375](https://github.com/RayzorDuff/RootedOps/issues/375), [#374](https://github.com/RayzorDuff/RootedOps/issues/374), [#330](https://github.com/RayzorDuff/RootedOps/issues/330) and [#373](https://github.com/RayzorDuff/RootedOps/issues/373), with MushroomProcess [#85](https://github.com/RayzorDuff/MushroomProcess/issues/85) and [#175](https://github.com/RayzorDuff/MushroomProcess/issues/175). Audited sources: RootedOps `51e4a17`, MushroomProcess `b8ec141`. Installed hosts were not inspected. Nothing here activates a processor, a market or a tax rule.

The adapter contract is in [Commerce](../specifications/commerce.md#payment-processors).

## Do not do this yet

**Do not collect a card in the WooCommerce app for a cash-on-delivery order, and do not enable the Stripe extension on the live store.** The extension's in-person capture changes the order's payment method from `cod` to `stripe`. RootedOps then holds the changed order as `gateway_review`, while MushroomProcess keeps the earlier cash snapshot, still shows cash as due and still accepts a cash receipt. The customer could pay twice. Phases 2 and 3 remove this gap.

## What exists

| Requirement | State | Evidence or gap |
| --- | --- | --- |
| Separate order, channel, processor, payment and ERPNext identities | Implemented | `mp_commerce_orders`, `mp_commerce_payment_matches`, Commerce Order State, Commerce External Receipt |
| Woo status is never payment evidence | Implemented | `payment_reconciliation.py`, `clover_payment.py`, cash receipts |
| Verified Clover capture, full refund and amount match | Implemented | `clover_sandbox.py`; refunds stop at `refund_review` and are not posted automatically |
| Lost ERPNext response without a second posting | Implemented | Receipt read before every routine write |
| Cash on delivery and at pickup | Implemented | MushroomProcess 109, 111, 114; `routine_cash.py` |
| Local delivery and pickup milestones (#175) | Implemented in source | MushroomProcess 091, 092, 114. Live operator acceptance of all three methods is open |
| Funding, fee and payout plan | Neutral; draft entries only | `settlement_contract.py` names no processor; the ERPNext posting service around it is Clover-only |
| Replaceable adapter, account routing, attempt rules | Added with this document | Contract and synthetic tests; the order worker picks the adapter by the order's processor; nothing uses `ProcessorDirectory` or attempts yet |
| ERPNext capture posting for a second processor | Added, off by default | `capture_processors.py` |
| MushroomProcess match for a second processor | In review | MushroomProcess migration 118; no account is enabled |
| Order worker for a second processor | Added, off by default | `card_processors.py`; no adapter is qualified for live payments |
| Operator review, guided decisions, completion and WordPress clearance for a second processor | Missing | `standing-clover-v1`, `clover_payments` checks |
| Card for an order placed as cash | Missing | Cash tax proof is refused once the payment method changes; card captures must be paid on the checkout day |
| Tax on orders created in the app | Missing | The WordPress adapter calculates for `store-api` and `admin` orders only, so `rest-api` orders have no evidence and are held |
| Tax at a named collection place | Implemented for website pickup | `channel_tax_policy.pickup` taxes at the reviewed origin of each `pickup_location:N` |
| Market site with event dates and its own licence route | Missing | Pickup entries have no event date or remittance identity |

Two couplings are easy to miss:

- **The tax proof carries `merchant_id`.** The example configuration sets it to the Clover merchant. It is part of the tax policy digest, so changing it with the processor would invalidate open tax evidence. Treat it as an opaque identity of the tax configuration and leave it unchanged when processors change.
- **`paid_completion` and its `merchant` claim read Clover live.** Retiring Clover credentials before every Clover order is completed stops those completions.

## Stripe as the first candidate

Findings from published sources, read on 2027-01-01. None was tested on an account.

| Question | Finding |
| --- | --- |
| Direct Stripe extension or WooPayments | Woo documents in-person payments for [the Stripe extension](https://woocommerce.com/document/stripe/admin-experience/in-person-payments/) in the US, including Tap to Pay and the M2 reader. WooPayments is a separate account and contract. Evaluate direct Stripe first: it can be used without Woo, and its API gives independent evidence |
| Phones | iPhone XS or later with iOS 16.7 or later, or Android 13 or later. The WooPayments guide states newer iOS versions, so check the app before buying anything |
| Order created in the app | Documented: build the order, then collect payment |
| Existing cash-on-delivery order | Documented: such orders appear as Processing and can be paid by card |
| Order paid through the REST API | Not stated. Test it |
| Partial amounts | Not stated for Stripe; full amount only for [WooPayments](https://woocommerce.com/document/woopayments/in-person-payments/getting-started-with-in-person-payments/). Split payment stays unsupported |
| Offline | An internet connection is required |
| Test mode | **Not available for in-person payments.** Acceptance of a real tap needs a separately approved small live payment and refund |
| Order reference | Extension 11.3.0 sets the charge as the Woo transaction and puts the displayed order number in the charge metadata for online payments. The metadata that the app sets for in-person payments is unverified |
| Merchant identity | A [charge](https://docs.stripe.com/api/charges/object) does not name its account. The adapter asks which account the key belongs to. Confirm that a restricted read-only key may do so |
| Events | [Signed, repeated and unordered](https://docs.stripe.com/webhooks). They only trigger a new read |
| Fees and payouts | [Balance transactions](https://docs.stripe.com/api/balance_transactions/object) give gross, fee and net. Itemized payout reports need [automatic payouts](https://docs.stripe.com/reports/payout-reconciliation) |
| Permitted business | The [restricted list](https://stripe.com/legal/restricted-businesses) names neither mushrooms nor spores. It prohibits drug-related items and nutraceuticals with harmful claims, and says it is not exhaustive. The application must describe the products truthfully; the operator answers any question from Stripe |

`stripe_evidence.py` is a candidate under the contract. It accepts test keys only.

### Cost comparison

Use real quotes and twelve months of actual sales. For each processor:

`yearly cost = Σ(volume × rate) + Σ(payments × fixed fee) + subscriptions, storage and minimum fees + readers ÷ years used + disputes and unreturned refund fees`

Compute it separately for online and in-person payments, for the current year and for twice the volume. Between two offers, break-even volume is `(fixed₂ − fixed₁) ÷ (effective rate₁ − effective rate₂)`, where the effective rate includes the fixed fee divided by the average ticket. Small tickets make the fixed fee decisive at markets. Record contract length, exit fee, payout delay, reserve terms and API access beside the result. Repeat it when a price changes or once a year. Needed from the operator: volume and count by channel and month, the current Clover statement, and written quotes.

## Market sales and where tax applies

- Colorado generally sources a sale to [where the buyer takes possession](https://tax.colorado.gov/sales-tax-guide). For goods handed over at a booth that is the market. Billing address, warehouse, phone and merchant account do not matter.
- For a local delivery it is the delivery address. Changing from cash to card there changes no tax.
- The guide says sellers at a farmers market have licensing, collection and filing duties for each market. A [special event licence](https://tax.colorado.gov/special-event-sales-tax) covers events with more than three sellers held at most three times a year. Such sales use their own return and cannot go on the ordinary retail return, unless a licensed organizer remits. An event held more often in one place needs a retail licence. Home-rule cities have their own rules. Accounting must record the answer for each market and year.
- **Recommended design:** make each approved market an entry in the existing `pickup` policy with its own `pickup_location:N`, address, event dates, licence and remittance route. This reuses the calculation, signature, ERPNext liability and remittance checks. Do not add a second tax engine.
- **Two remittance routes.** At some markets the seller files. At others the organizer collects the tax at the end of the day. Each market entry names its route. For the organizer route, record the day's tax as paid to the organizer, with the receipt and the exact taxes it covers (town only, or also state, county and district). Otherwise the same tax could be paid twice or part of it missed.
- **Recommended marker for #330:** the market's pickup location on the order. An order from the app without it stays held. This names the place and needs no processor feature.

### GPS

GPS is not needed and should not be built first.

- No Woo document read describes an order location or a custom field filled from the phone's position. The app asks for Bluetooth or location access to connect readers; that does not reach the order.
- The lookup RootedOps uses sends a street address and requires the same address in the answer. The [Department's page](https://tax.colorado.gov/GIS-API) documents no coordinate input, and its developer guide needs a SUTS login.
- A position cannot settle a city boundary. The operator chooses the market once at setup, and each order carries it. A companion page could later suggest the nearest approved market from one consented position, without storing it.
- Without a connection there is no fresh determination. The order stays pending. A same-day signed rate per approved market could be prepared later, after accounting approves its expiry.

## Plan

| Phase | Work | Depends on | Accept when |
| --- | --- | --- | --- |
| 1 | RootedOps: adapter contract, routing and attempt rules, Clover under the contract, Stripe test candidate | Nothing | Shared contract tests pass for four adapters; Clover regression unchanged |
| 2a | RootedOps: ERPNext posts a capture of any explicitly configured processor into its own clearing account | 1 | Native ERPNext suite posts Clover and a simulated second processor; unknown ones are refused |
| 2b | MushroomProcess: changes below | 1 | Native PostgreSQL tests for both processors, attempts and guards |
| 2c | RootedOps: worker gateway map and routing (added, off by default); then completion scope per processor, operator review and WordPress clearance | 2a; 2b before it can work | Installed Woo suite: a switch of new sales, an old-processor refund read, rollback, no double collection |
| 3 | Card at the door (#374): accept the signed cash tax snapshot for a card attempt, and post on the payment day | 2 | The Windsor case and every failure listed in #374 |
| 4 | Market sales (#330, #373): market policy entries, tax for `rest-api` orders, one-step handover | 2b; the tax and return for each market are recorded | Two markets including a shared-ZIP boundary, cash and card, replays change nothing |
| 5 | Stripe qualification | Operator approval of account and test keys | Online test-mode checkout, then one approved live tap, refund and payout |
| 6 | Switch new sales, then retire Clover | 5 and the list below | Every retirement item is signed off |

Phases 3 and 4 work for cash and for Clover as well. Market cash (#330) needs phase 4 but not phases 3, 5 or 6, so it can go first if the next market is close.

### Order of work

The operator decided on 2027-01-01 to move online payments to Stripe first: phases 2 and 5, then the switch in phase 6. Cash sales at markets follow. Card at the door (phase 3) waits until there is demand; until then such orders are paid in cash at the door or by card online.

### Decisions

Operator answers of 2027-01-01:

1. **Posting day.** A card payment at the door is posted on the day it is paid, as for cash.
2. **Market licences.** The operator has settled which licence applies at each current market. Licence details are kept outside this public repository. A licence does not by itself say which town's tax applies or which return reports the sale, so phase 4 still needs that for each market before its policy entry is approved.
3. **Stripe and the product range.** The application describes the products openly. There is no separate advance enquiry; the operator answers if Stripe asks.
4. **Closing Clover.** The operator handles the bank's terms and procedure. It is outside this work.

Still open: whether the new processor gets its own clearing account (recommended, and required by phase 2a), and sales volume and ticket size by channel for the cost comparison.

### MushroomProcess changes for a later wave

Items 1 and the tender rule of item 4 are in MushroomProcess migration 118 (#85), which also refuses cash and a card payment for the same order. The rest is open and belongs to card at the door and market sales.

**Order of integration:** #410, #413, #415, then MushroomProcess migration 118; then set `MUSHROOMPROCESS_REVISION` in `commerce-integration.yml` to the merged commit, so that CI runs the worker against it. Either repository is safe without the other: without 118 the worker holds the orders, and without #415 nothing sends them. Install 118 before any processor is configured in RootedOps.

1. `mp_commerce_match_payment`: replace the literal `clover` with an allow-list of configured processors. Return that list from `mp_commerce_capture_processors() RETURNS text[]`, which the order worker reads before it admits such an order. Keep every other check. Record environment and merchant account as columns; the key `(processor, site_key, payment_id)` cannot tell two merchant accounts apart.
2. Add a payment attempt ledger with the rules of `payment_attempts.py`, written under the existing order lock `520052`.
3. Add `mp_commerce_payment_verified`, true for a full cash receipt or a matched capture. Use it in `mp_shipping_guard_cash` and `mp_commerce_guard_cash_dispatch`. Both guards look only at orders whose snapshot says cash, so they stop protecting an order once its tender changes.
4. `mp_commerce_collect_cash`: refuse while a card attempt is open, unknown, paid or in review. Ingest must keep the ordered tender when Woo changes the payment method.
5. Product Fulfillment and Delivery and Completion: show the amount due, offer cash or card, and show pending and review states. Keep the milestones of #175.
6. Add a market handover that assigns, records payment and hands over in one transaction, without shipment or pickup email.
7. Leave `ecwid_*` and `clover_*` columns and the Clover pollers until #85's parity conditions are met.

### Clover retirement

Keep the account `historical` from the day new sales move. Close it only when each item has a dated, recorded answer:

- [ ] Replacement accepted in phase 5, and a written decision to switch
- [ ] Operator confirms that the bank's closing terms and date are settled
- [ ] No open Clover checkout, unposted capture, pending completion or unsettled payout
- [ ] Refund period and dispute period after the last Clover sale have passed, or the bank confirms how to handle both after closure
- [ ] Charges, refunds, disputes, fees, deposits and statements exported, with checksums, outside Git; retention period approved
- [ ] Every Clover payment reference in ERPNext matched to the export
- [ ] Rollback no longer needed
- [ ] Credentials removed from the worker only after a run without them

Flex Pay Display is optional and blocks nothing here.

## Not established

No live or sandbox provider was called. Not tested: installed plugin and app versions, merchant entitlement, a real tap, payouts, disputes, the app's order metadata, and market licensing. Pages about Stripe in-person payments state no taxes, partial payment or location behaviour.

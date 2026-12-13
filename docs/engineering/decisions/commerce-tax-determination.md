# Commerce tax determination

**Status** Proposed. Existing Woo tax behavior stays in service during validation. No provider, collection expansion or registration has been authorized by this decision.

## Recommendation

Validate a commercial calculation provider against Colorado GIS boundary evidence and the dated authority register. Start the sandbox comparison with TaxCloud Premium and Avalara AvaTax. Use Stripe Tax Basic API as a pay-as-you-go comparison if it meets the same Colorado evidence requirements with Clover processing. Reuse the existing checkout allocations and ERP channel tax contract as the integration boundary. Add a versioned checkout-determination revision before any production switch. Keep registrations, taxability attributes, owner approvals and liability mappings under merchant control.

| Approach | Cost and maintenance | Coverage and integration implications |
| --- | --- | --- |
| A. WooCommerce Tax with verified configuration | WooCommerce Tax extension has no subscription price. Supplemental configuration and ongoing validation take operator time. | Published behavior computes for the store nexus by default and derives tax from shipping destination. Woo says other nexus locations require manual rates. Its documented defaults alone do not establish food, city freight, delivery fees, or durable independent evidence. Confirm installed product, version, address source, hooks, rounding, priority and refund/outage behavior before treating this as the existing implementation. [WooCommerce Tax](https://woocommerce.com/products/tax/) |
| B. Woo tax with independent jurisdiction and reviewed calculation | State single-address GIS is free. Each unsupported rule family adds review and regression maintenance. | A Colorado resolver can establish geography and cross-check a provider. A resolver alone cannot validate product, freight, fees and nexus. If two calculations disagree, block authorization and capture until a determination is available. [Colorado GIS API](https://tax.colorado.gov/GIS-API) |
| C. Commercial determination provider | TaxCloud identifies Premium for real-time checkout and lists filing tiers starting at $20 per filing with a Colorado surcharge. Obtain its Woo/API quote at actual traffic. Avalara Select advertises $799 per state annually or $79 monthly in its non-SST offering. Stripe Tax Basic API lists $0.50 per transaction in registered jurisdictions including 10 calculations, then $0.05 per extra calculation. Registration, filing and support can cost extra. | Test real checkout with each proposed adapter and Clover, including Blocks, historical readback, exact jurisdiction components, product codes, handling, supplier coupons, freight/fees and refund errors. Obtain terms and warranty scope. A subscription or provider statement alone does not establish coverage for a self-collecting city or Greeley freight. [TaxCloud pricing](https://taxcloud.com/taxcloud-pricing/) · [TaxCloud live lookup plan](https://support.taxcloud.com/en-us/articles/understanding-the-difference-between-taxcloud-starter-and-premium-plans-FUxGOUwtFr) · [Avalara Select](https://www.avalara.com/us/en/blog/avalara-product-pulse-july-clearer-costs-smoother-compliance.html) · [Stripe pricing](https://stripe.com/tax/pricing) |
| D. Streamlined-certified service providers | Compensated sellers may receive covered calculation, filing and remittance in member states. Other states and uncovered services can incur fees. | Colorado is outside the SST member list. Evaluate eligibility independently for each registered state. Require documented handling of marketplace transactions and exclude automatic registration and filing from the checkout experiment. [SST compensated services](https://www.streamlinedsalestax.org/certified-service-providers/freeservices) · [SSTRS seller guide](https://www.streamlinedsalestax.org/docs/default-source/guides/sellers-guide-to-sstrs-2026-11-9.pdf) |
| E. Authoritative-data calculation | GIS/authority research and local source feeds have low direct cost where available. Effective-date changes, city interpretations and outages require sustained engineering and tax review. | Use for corroboration and bounded rules that have confirmed adoption, such as an explicitly reviewed no-collection decision. Avoid owning a nationwide local-rule database without an authoritative update contract and maintenance capacity. [Authority register](../context/commerce-tax-authorities.md) |

Actual recurring cost remains open until provider bids distinguish calculation from filing and include Colorado home-rule coverage, refund calls, prepayment recalculations, lookup fees, supported integration versions and dataset refreshes. This increment has no external tax subscription cost.

## Ownership and acceptance

- Resolve where possession transfers first. A tax resolver must return exact destination-match evidence, a stable source record, the effective date, and all tax jurisdiction identifiers. Pickup uses the precise fulfillment location; USPS address validation and postage remain independent. Use the official Colorado GIS single-address method supplied through SUTS. Verify quota, outage behavior, permitted caching, address-unit behavior and historical availability before deciding whether any cache can support checkout.
- Evaluate scope and obligation from reviewed business facts. Represent no collection obligation, exemption and zero consideration explicitly. Unavailable determination and mismatch are separate failure states. A marketplace facilitator, payment processor, collector, settlement holder and remitter can be different parties. Registration authority and valid dates are distinct from monitoring signals.
- Calculate before capture. The provider response must bind to canonical checkout lines, quantities, Item classifications, list and net prices, discount allocation and funding, coupon codes, shipping method and price, location, fees, currency, legal effective date, policy digest and expiry. Invalidate it after an input changes. Keep the Woo-approved checkout snapshot and an immutable provider evidence reference. Test both classic and Store API paths including saved checkout/payment retries. Fail before capture when the verifier and exact source cannot produce a valid result. Publicly expose only a concise checkout availability message.
- Verify independently in ERPNext. Confirm origin and destination, checkout policy and quote authentication, product class, liability accounts, responsibility and effective registration. Recompute expected arithmetic and compare it with Woo and provider amounts. Reconcile the legal rule against authoritative reference data or a second determination where practical. Keep exact rate/component evidence distinct from remittance or tax credit documents.
- Stage and reserve using existing RootedOps and MushroomProcess boundaries, then verify an existing Clover capture or zero payable. Once accounting effects exist, prefer independent readback by durable identity. Complete the MushroomProcess linkage only after verified native financial evidence. MushroomProcess owns physical inventory and fulfillment. Woo order tax calculation must work with carrier purchasing disabled.
- Start sandbox validation with Johnstown pickup, two different tax profiles sharing a ZIP, a previously unseen Colorado address, the Greeley gift basket, taxable and exempt mixed goods, an authorized out-of-state collection case and a reviewed no-nexus sale. Add fee trigger/exemption, partial refund and post-payment amount drift. Restore the disposable site and rerun the same synthetic references to verify membership, lease recovery and zero duplicate effects. Expand only with explicitly verified geographic and commercial coverage.


## Pre-payment verifier implementation

The next increment uses Woo’s native calculator and independently verifies its
result against the same private v2 policy used by ERP. This fits a reviewed
small cohort without adopting a new vendor. The verifier has no accounting or
gateway credentials. It signs only the immutable tax proof. A broker can add
authoritative jurisdiction data without coupling Woo or the worker to a vendor
response format. Use a commercial calculation extension if Woo cannot produce
the reviewed result. A mismatched amount stops payment until the active
calculator and approved policy agree.

Rate computation follows materiality. Net-zero merchandise skips its rate
lookup while preserving class and gross price evidence. An approved
no-obligation scope avoids local rate resolution. An optional-freight
exemption names exact participating profiles and a shipping/pickup offer.
Positive freight in self-collecting cities requires its own reviewed
treatment. The current candidate independently handles reviewed no-fee scopes.
A fee-bearing cart still requires a separate posting and calculation release.
This software adds no subscription charge. Broker and vendor charges depend
on the selected provider and contract. The existing sandbox comparison
remains the way to measure commercial costs and Colorado coverage.

## Colorado provider boundary

Use official Colorado GIS first for current Colorado jurisdiction resolution
and product/rate corroboration. The adapter provides normalized current
jurisdiction evidence to the existing checkout verification contract.
Retain the exact policy profile and private signed evidence with each order.
TTR supplies location codes and row names but no stable per-row IDs or dated
dataset identity. The adapter fingerprints names within level and hashes
the response for evidence correlation. It requires a complete address
echo and performs no cross-request caching. Rate and product assignments
can be derived from reviewed GIS responses against approved Woo and ERP
liability mappings in a subsequent increment. Keep conditional freight
exceptions and independent fees in the effective-dated merchant policy.
Defer additional commercial services until verified collection obligations
or missing Colorado capabilities warrant their cost.

## Native Colorado checkout calculation

Use WooCommerce 11.2.1's `woocommerce_cart_totals_get_item_tax_rates`.
Classic checkout and Store API reuse the same cart totals implementation.
The application calls the protected `/calculate` endpoint once per checkout
address/method/product set in a PHP request. The service resolves each
required classification once and returns native numeric rate IDs with their
reviewed rates. The private `/verify` handler independently obtains current
evidence for positive post-discount consideration. A different address,
rate, item class or native allocation prevents capture. Past paid events
use signed retained evidence without another provider lookup.

Use explicit ERP Item classifications and effective-dated authority keys.
Key a native row by jurisdiction level and normalized GIS name, tax type,
and exact fractional rate. Location codes stay attached to the provider
evidence and cross-check each applicable classification. Account mappings
are reviewed separately by jurisdiction and tax type, including Grocery
versus Sales. Identical display names across levels have independent
identities. If distinct authorities share the same level and normalized
name, pause coverage for that identity until the crosswalk has authoritative
disambiguation.

Provision native rate rows under a reserved Woo tax class in bounded,
reviewed WP-CLI batches. Never assign the reserved class to products or
shipping. Rows are append-only and concurrent provisioning is serialized.
A changed provider rate uses a previously enrolled matching native identity
or stops the dependent checkout until the new rate is reviewed. Historic
rows and the policy used to verify paid orders must be retained. This avoids
writing the global tax table during a shopper request.

Classification 166 yielded geography without a classification answer in
the authenticated civic checks. Positive freight requires all resolved
jurisdictions to be in a reviewed optional freight exemption and the
selected method to be explicitly covered. Free shipping, free pickup and
approved no-collection sales retain their separate dependency tests.
The initial calculation release has no route for taxable freight or
fee-bearing Colorado transactions.

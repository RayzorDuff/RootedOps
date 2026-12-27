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

Provision native rate rows under the reserved `rootedops-co-evidence` Woo
tax class. Never assign the reserved class to products or shipping. Rows
are append-only and concurrent provisioning is serialized with MySQL
`GET_LOCK` using the same lock identity across CLI batches and first-use
dynamic checkout registration. Historic rows and the policy used to verify
paid orders are always retained so historical displays, ERP readbacks and
WooCommerce refunds remain valid across rate changes.

## Dynamic Colorado jurisdiction and rate resolution

Standing business tax policy is separated from dynamically observed
jurisdiction and rate identities through `co_gis.dynamic_jurisdictions`
(version 1). Enabling it allows checkout, WooCommerce, the order worker
and ERPNext to calculate, verify and account for any valid Colorado
destination within the reviewed collection and fulfillment scope—including
previously unseen municipalities, counties, special districts, jurisdiction
combinations and new rates in existing authorities—without modifying
`policy_sha256`, republishing configs, restarting services or retrying
orders.

- **Deterministic under standing policy:** exact-address TTR GIS
  determinations matching reviewed ERP Item classifications (`1`, `623`,
  `235`), valid authority names and ID hashes, levels and tax types in
  `collection_scope`, administration route resolution through dated
  `administration_registry` (`default_by_level` + DR 1002/SUTS home-rule
  `overrides`), ERP liability and remittance-channel assignment through
  `liability_routing` (`authorities` -> `by_jurisdiction` -> `by_level`
  within an authorized route -> `by_route`), append-only WooCommerce
  `rootedops-co-evidence` rate registration (`rootedops_ensure_dynamic_co_tax_rate`),
  and signed `co_gis_rate_ids` binding carried in `rootedops_checkout_tax_v1`.
- **Fail-closed operator review boundaries:** provider outages, ambiguous
  or mismatched address echoes, malformed tax rows, expired
  `administration_registry` windows (`gis_registry_expired`), incomplete
  or tampered registries (`gis_registry_incomplete`), unmatched or drifted
  municipal GIS identities (`gis_authority_unmatched`, enforced by
  requiring `default_by_level.municipal = "unmatched"` across the
  statewide DR 1002/SUTS registry), explicitly
  blocked jurisdictions (`gis_jurisdiction_blocked`), unapproved levels or
  tax types, unreviewed remittance routes such as disabled `home_rule_suts`
  or non-SUTS direct home-rule municipalities (`gis_remittance_unreviewed`),
  fee-bearing carts, and paid freight in any jurisdiction not covered by
  an explicit authority reference or an authorized
  `dynamic_jurisdictions.optional_freight` route (`gis_freight_unreviewed`).
- **Execution placement (`integration-architecture.md`):** WooCommerce
  registers its own native `wp_woocommerce_tax_rates` rows atomically
  inside its owning application boundary (`rootedops-jurisdiction.php`),
  using MySQL advisory locking (`GET_LOCK`) and double-checked reads.
  The checkout tax verifier remains stateless with no WooCommerce DB
  credentials, and no background prepopulation daemon or timer is added.
- **Initial rollout vs SUTS home-rule staging:** state-administered sales
  taxes (including Johnstown and Milliken) are filed through Colorado
  Revenue Online (`remittance_channel: "colorado_revenue_online"`, initial
  ERPNext account `Colorado State Sales Tax Payable - DML`, subject to
  account validation, while preserving existing Johnstown accounting
  history and prior signed policies). Participating home-rule SUTS
  municipalities (such as Windsor, Greeley and Boulder) are configured
  under `home_rule_suts` with `enabled: false` until SUTS enrollment and
  remittance readiness are independently confirmed, and can be enabled via
  standing policy (`scripts/commerce_co_dynamic_policy.py enable-route`)
  without per-city entries. Historical cash farmers market payments
  through the Windsor event organizer require separate historical
  reconciliation and do not constitute an online retail remittance
  workflow, nor do they block the initial state-administered rollout.
- **Reporting and reconciliation:** each signed order quote and immutable
  ERPNext `Commerce External Receipt` preserves per-jurisdiction `level`,
  `jurisdiction_id`, `authority`, `location_code`, `tax_type`,
  `rate_percent`, `effective_date`, `administration_route`,
  `remittance_channel` and `account_head`, allowing shared reviewed ERP
  clearing liabilities (e.g., Colorado DOR / SUTS payable) without losing
  jurisdiction-level filing detail or inventing per-city ledger accounts.

Classification 166 yielded geography without a classification answer in
the authenticated civic checks. Positive freight requires all resolved
jurisdictions to be covered by an explicit per-authority
`optional_freight_reference` or a standing reviewed route rule (such as
`state_administered` under CDOR Special Rule 18) with the selected method
and free pickup alternative explicitly reviewed. Self-collecting home-rule
cities remain excluded from automatic paid-freight exemption unless
individually reviewed. Free shipping, free pickup and approved
no-collection sales retain their separate dependency tests. There is no
route for taxable freight or fee-bearing Colorado transactions.

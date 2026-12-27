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

Authoritative tax determination, RootedOps business configuration, and
transaction-level evidence are separated through `co_gis.dynamic_jurisdictions`
(version 1) without maintaining a static statewide tax database in Git or
inside `channel_tax_policy`:

- **Authoritative upstream tax determination (`integrations/commerce/co_ttr.py`):**
  Colorado DOR's single-address GIS API (`https://api.ttr.services/v1/automation.rates.list`,
  documented inside the authenticated SUTS portal at [Colorado GIS API](https://tax.colorado.gov/GIS-API))
  owns exact address-to-jurisdiction resolution, applicable rates, product
  taxability (`1`, `623`, `235`), `Sales` vs `Grocery` tax types, and combined
  CDOR location codes (`CC-XXXX`). The adapter also preserves optional
  authoritative upstream effective-date (`effectiveDate`/`effectiveOn`) and
  per-row administration/SUTS fields (`selfCollected`/`homeRule`/`administeredBy`,
  `sutsParticipating`) whenever the upstream response supplies them, and provides
  a sanitized `--inspect-raw-schema` CLI mode for public civic probes so the
  operator can confirm live raw payload keys without exposing credentials or PII.
- **Why a minimal, automatically refreshed source-derived cache is retained (`integrations/commerce/co_admin_metadata.py`):**
  The operator confirmed on live upstream credentials (`2026-12-27`, Greeley
  civic probe, classification `1`, location `03-0057`, 3 rows) that
  `automation.rates.list` returns top-level keys `address`, `jurisdictionCode`,
  `productService`, `salesTax`, and `totalSalesTax`, and row keys `answer`,
  `jurisdiction`, `taxType`, `type`, and `value`, with **no** native effective-date,
  administration, or SUTS participation fields (whereas CDOR's public web UI at
  `https://salestaxlookup.colorado.gov/` renders self-administered indicators
  using a browser frontend endpoint that is not a documented merchant API).
  To avoid assuming any unfamiliar municipality is state-administered when
  upstream omits those flags, `co_admin_metadata.py` maintains a minimal,
  automatically refreshed, runtime-only metadata cache (`/var/lib/rootedops-tax-metadata/co-admin-metadata.json`)
  restricted **solely** to municipality administration classification
  (`state_administered`, `home_rule_suts`, `home_rule_direct`) and
  effective-dated transitions derived directly from official CDOR publications
  ([DR 1002](https://tax.colorado.gov/DR1002),
  [SUTS Participating Jurisdictions](https://tax.colorado.gov/SUTS-Jurisdictions),
  and [CDOR sales tax rate changes](https://tax.colorado.gov/sales-tax-rate-changes)
  Tax Memos). It stores zero tax rates, zero product taxability rules, and zero
  ZIP tables; stays out of Git and out of `policy_sha256`; carries SHA-256
  source provenance, completeness bounds (`self_collecting_total >= 60`,
  `state_administered_municipal_count >= 150`), a tamper-evident `cache_sha256`
  seal, and freshness bounds (`max_cache_age_days`); reloads atomically via
  mtime/inode check in `checkout_tax.py` with zero service restarts or policy
  deployments; applies effective-dated transitions (e.g., Gypsum moving from
  `home_rule_suts` to `state_administered` and Sugar City adopting a municipal
  tax on `2027-01-01`) automatically on the date boundary; and is bypassed
  automatically if upstream GIS supplies administration and SUTS fields
  natively. Unmatched municipal GIS identities never default to
  `state_administered` (`default_by_level.municipal = "unmatched"`).
- **RootedOps business configuration (`co_gis.dynamic_jurisdictions`):**
  `channel_tax_policy` (`policy_sha256`) holds ONLY reviewed business rules:
  `collection_scope`, `administration_metadata` trust/freshness settings
  (`mode: "upstream_or_cache"` or `"upstream_only"`, `max_cache_age_days`,
  `default_by_level`, optional `blocked_jurisdictions`), `liability_routing`
  (`by_route`, optional `by_level` within an authorized route, optional
  `by_jurisdiction`), and route-scoped `optional_freight`. Adding a first-ever
  supported municipality, observing a new rate, refreshing CDOR metadata, or
  crossing an effective date never changes `policy_sha256`, requires no policy
  edit, no restart, and no software deployment.
- **Separation of tax calculation from remittance readiness:**
  `calculate_authoritative_tax()` and `checkout_co_gis.calculate_quote_preview()`
  compute authoritative Colorado tax determinations independently of remittance
  configuration, while order acceptance separates four distinct outcomes:
  1. *Previously unseen supported jurisdiction:* calculates, registers an
     append-only WooCommerce `rootedops-co-evidence` rate row under MySQL
     `GET_LOCK`, verifies, and books automatically on first use.
  2. *Authoritative determination unavailable:* provider outage, timeout,
     address echo mismatch, malformed payload, or unavailable classification
     fails closed before payment with HTTP `503` `colorado_gis_review`
     (`gis_http_*`, `gis_timeout`, `gis_address_mismatch`, etc.).
  3. *Unresolved collection/registration obligation or unmatched/stale metadata:*
     blocked jurisdictions, unapproved levels/tax types, unmatched municipal
     identities, or missing/stale/expired administration metadata fail closed
     with `tax_collection_scope_review` (`municipality_administration_unmatched`,
     `jurisdiction_registration_blocked`, `administration_metadata_stale`, etc.).
  4. *Unconfigured or disabled remittance route:* authoritative tax calculation
     succeeds (`tax_calculated: true`), while order acceptance fails closed
     before payment with HTTP `422` `tax_remittance_readiness_review`
     (`remittance_route_disabled:home_rule_suts`,
     `remittance_route_unconfigured:home_rule_direct`, or
     `liability_account_unconfigured`, plus safe `administration_route`),
     preventing unauthorized collection or incorrect financial posting without
     misreporting a generic tax calculation failure.
- **Execution placement & fully automatic metadata lifecycle (`integration-architecture.md`):**
  WooCommerce registers its own native `wp_woocommerce_tax_rates` rows
  atomically inside its owning application boundary (`rootedops-jurisdiction.php`)
  using MySQL `GET_LOCK` and double-checked reads. `rootedops-checkout-tax.service`
  remains read-only (`ProtectSystem=strict`, `User=dankmushrooms`,
  `Group=dankmushrooms`) with zero WooCommerce DB credentials, defaulting to
  `/var/lib/rootedops-tax-metadata/co-admin-metadata.json` when
  `administration_metadata.mode == "upstream_or_cache"`, reloading refreshed
  cache files atomically, and surfacing full `colorado_admin_metadata` freshness,
  provenance, retry, and `alert` telemetry on `GET /health`.
  The metadata refresh lifecycle is fully automatic with zero manual bootstrap,
  zero periodic operator commands, and zero standalone polling daemons or
  host cron/systemd timers:
  - **Orchestration plane (n8n):** committed workflow `RoTaxMeta0000001`
    (`n8n/RootedOps - Colorado Tax Metadata.json`, generated by
    `scripts/render_catalog_n8n_workflows.py`) runs every 6 hours
    (`interval_seconds: 21600`, `max_age_hours: 20`, `warn_expiry_days: 14`)
    and calls the narrowly scoped host endpoint over HTTP with Bearer token
    authentication — no remote shell, SSH, Docker, or filesystem nodes.
    `RoCatOutcomes001` (`n8n/RootedOps - Catalog Run Outcomes.json`) surfaces
    `tax_metadata` refresh failures, backoff, and approaching expiry
    (`attention` / `error`) through n8n's `ATTENTION` outcome.
  - **Least-privilege host boundary (`rootedops-tax-metadata.socket` + `rootedops-tax-metadata@.service`):**
    mirrors `scripts/commerce_catalog_endpoint.py` using systemd socket
    activation (`Accept=yes`, private port `8106`, no `WantedBy=`, short-lived
    per-request process, `RuntimeMaxSec=120`, `User=dankmushrooms`,
    `Group=dankmushrooms`, `StateDirectory=rootedops-tax-metadata` mode `0750`,
    `UMask=0027`, `ProtectSystem=strict`, `LoadCredential=tax-metadata.env` +
    `authorized`). `scripts/commerce_tax_metadata_endpoint.py` exposes only
    `GET /v1/health` and `POST /v1/run` (never accepting arbitrary URLs, file
    paths, or shell commands), enforces exclusive non-blocking `fcntl.flock`
    overlap fencing (`409 busy`), bounded exponential backoff (`1800s` ->
    `21600s` cap), validated atomic writes (`0640` + directory `fsync`), and
    strict last-known-good preservation on upstream errors (`502 error`), while
    recording durable attempt/retry/schedule state in sibling
    `co-admin-metadata-state.json`.
  - **Automatic bootstrap, bounded unmatched reconciliation, and recovery:**
    `deploy_commerce_release_b.py enable-catalog --component tax-metadata`
    automatically runs `--self-test` in the unit sandbox, authorizes, starts
    the socket, verifies `/v1/health`, triggers `POST /v1/run`
    (`reason: "bootstrap"`) to populate the initial cache when absent/stale,
    verifies freshness and `0640` readability for the `dankmushrooms` service
    identity, and fails closed (stopping the socket and removing authorization)
    if bootstrap fails. When `checkout-tax` encounters an unmatched municipality
    or stale/missing cache and `COMMERCE_TAX_METADATA_URL` +
    `COMMERCE_TAX_METADATA_TOKEN` are configured, `MetadataReconcileTrigger`
    dispatches at most one bounded, single-flight, 900s-cooldown background
    `POST /v1/run` (`reason: "reconcile_unmatched"`) without blocking checkout
    or creating an unbounded scrape. `commerce_standing.py` (enrolled host
    reboot recovery), `backup/commerce-timer-fence.sh` (backup pause/drain),
    and `commerce_release.py` (restore fencing of socket + `RoTaxMeta0000001`)
    integrate `tax-metadata` into the standard host lifecycle.
- **Initial rollout vs SUTS home-rule staging and accounting:**
  State-administered Colorado sales taxes (including Johnstown `03-0075`,
  Milliken `03-0097`, and previously unseen statutory municipalities, counties,
  and special districts) route through Colorado Revenue Online
  (`remittance_channel: "colorado_revenue_online"`, ERPNext account
  `Colorado State Sales Tax Payable - DML`), while preserving historical
  `Johnstown Municipal Sales Tax Payable - DML`, `Sales Tax Payable - DML`,
  pinned Woo rate IDs, and prior signed policies. `home_rule_suts` (Windsor,
  Greeley, Boulder, etc.) starts `enabled: false` until SUTS enrollment and
  remittance readiness are confirmed, and activates via standing business policy
  (`scripts/commerce_co_dynamic_policy.py enable-route`) with zero per-city
  entries. Windsor farmers market cash remittances remain a separate historical
  reconciliation matter and never establish online retail remittance readiness.
- **Transaction-level evidence, refunds, and jurisdiction reporting:**
  Each signed `rootedops_checkout_tax_v1` envelope (`determination_sha256`) and
  immutable ERPNext `Commerce External Receipt` preserves `co_gis`,
  `co_gis_rate_ids`, compact per-transaction `co_gis_admin` provenance, and
  per-jurisdiction `level`, `jurisdiction_id`, `authority`, `location_code`,
  `tax_type`, `rate_percent`, `effective_date`, `administration_route`,
  `remittance_channel`, and `account_head`. `tax_contract.summarize_jurisdiction_liabilities()`
  produces jurisdiction-level filing totals reconciled against shared ERP
  liability accounts without creating per-municipality ledger accounts, and
  historical orders/refunds continue to verify cleanly across subsequent rate
  changes and metadata cache refreshes.
- **Remaining business-only operator approvals (distinct from implementation):**
  1. Confirm SUTS enrollment, home-rule remittance workflow, and target ERPNext
     liability account before running `enable-route --route home_rule_suts`.
  2. Confirm whether to authorize state-administered Special Rule 18 optional
     paid freight (`--enable-state-administered-freight`).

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

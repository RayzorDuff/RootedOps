# Commerce contracts

## Authority and synchronization directions

| Information | Authority | Supported direction |
| --- | --- | --- |
| Commercial Item, shared title, short and full descriptions, shared SEO and classification | ERPNext Item / Commercial Product Content | ERPNext to WooCommerce or another channel through a reviewed adapter and mapping |
| Commercial SKU, barcode and base prices | ERPNext Item / Item Price | ERPNext to each channel, with explicitly configured channel overrides |
| Public media, storefront presentation and channel merchandising | WordPress Media Library and WooCommerce for its storefront | Channels may reference public WordPress assets or make their own copies. ERPNext may retain public URLs. |
| Physical inventory, operational identity, lots, shared pools, reservations and fulfillment | MushroomProcess | MushroomProcess availability to channel listings and physical fulfillment progress to WooCommerce and ERPNext |
| Commercial cross-references | ERPNext Commerce Channel Mapping | RootedOps resolves channel IDs to ERPNext Items. MushroomProcess manages operational associations and links to the authoritative records. |
| Commercial Customer and Contact | ERPNext | Authenticated WooCommerce customer signals resolve to ERPNext identities. Approved ERP customer projections can update WooCommerce associations. |
| Authentication and access for both WordPress sites | Authentik and application-specific authorization | Authentik issuer and persistent subject link explicitly to a local WordPress account. WooCommerce and ERPNext purchasing relationships retain their own IDs. |
| Checkout and channel transaction | WooCommerce for the website | Authenticated channel events to MushroomProcess for reservations and fulfillment and to ERPNext for commercial processing |
| Payment events and funding | Clover for Clover transactions | Verified capture, refund and funding references to ERPNext for reconciliation |
| Sales Orders, Invoices, Payment Entries, tax and accounting | ERPNext | ERPNext retains the commercial and financial record; channel and operational records carry durable references |

Shared content edits originate in ERPNext or use a supported write-through service. Explicit channel overrides preserve the shared ERPNext value, and destination changes outside that contract require review. Before enabling publication, reconcile the complete mapped catalog, compare destination values and approve any one-time backfill of newer storefront content. Presence of the hidden-draft projection does not establish a recurring production publisher.

Channel adapters reuse provider-neutral identities and RootedOps workers, n8n orchestration and ledgers. Preserve historical Ecwid identities and existing site keys including `danks.store`. Stock publication and order admission depend on reviewed mappings and shared-pool controls. Channels without reliable inventory and order interfaces need an approved allocation or manual control before activation.

Clover remains the payment processor in use. A replacement is being qualified under the [processor contract](#payment-processors) (#375). Moov is deferred. For Goodie Bag onboarding, verify external IDs, recurring updates, price and availability, orders and cancellation, settlements and fulfillment independently of Ecwid retirement. Initial site or image ingestion alone establishes only initial ingestion.

The shared integration boundary preserves calling application, originating user/event, stable source key, durable ERP references, status and actionable failure. Retried identical work resolves the existing document; conflicting payloads require review. Financial identity is separate from channel order ID and payment processor transaction ID. Corrections/reversals preserve receipts and audit history.

Catalog import/projection preserves SKU/variant, media/SEO and immutable source provenance. Draft editorial projection must not become an inventory writer. Stock publication has explicit writer ownership, reservation adjustment, revision/replay protection and fail-closed mappings. Provider-specific authentication and external activation remain separate from the generic contracts.

Order intake, reservation confirmation/release, physical product assignment, partial shipment, dispatch acknowledgment, invoice/payment and settlement are distinct operations. A local assignment is not proof of carrier delivery, paid financial reconciliation or provider authorization. Unresolved mappings, uncertain external responses and duplicate/out-of-order events must remain visible and recoverable without silently duplicating stock or accounting.

Authority: `integrations/commerce/`, `erpnext/apps/rootedops_commerce/`, relevant `scripts/commerce_*` adapters and application-owned migrations/workflows. Generic runtime examples and validation fixtures remain in place. Historical catalog/order/provider acceptance and earlier API details are retained in the [source record index](../archive/README.md); they do not establish untested live scenarios.

## Cash orders

`Processing` is an operating status and never evidence of payment. The evidence for each tender is separate:

| Tender | Tax proof | Payment evidence | Completion scope |
| --- | --- | --- | --- |
| Clover | version 1, paid while the proof is valid | read-only Clover capture | `standing-clover-v1` or an individual review |
| Nothing to pay | version 1 | none; ERPNext zero-balance receipt | `zero-balance-v1` |
| Cash (`cod`) | version 2 with `tender: cash`, for the order only | operator receipt in MushroomProcess, posted by ERPNext | `standing-cash-v1` |

- **Tax.** The WordPress adapter asks the existing `/calculate` and `/verify` endpoints for administrator orders. No rate, class or policy is kept in WooCommerce. An administrator's cash order is verified when it changes to Processing, before the change is saved. A proof of one version is refused for the other tender by the worker and by ERPNext.
- **Admission.** The order worker stages a cash order like any routine order. `mp_commerce_defer_cash` releases preparation only for an exact `method:instance` that the policy names. MushroomProcess refuses to confirm collection or delivery, and any carrier shipment, of an unpaid cash order, whatever the caller.
- **Receipt.** `mp_commerce_collect_cash` (`mp_commerce_receive_cash` for existing callers) records one full-amount receipt with its operator, the cash given and the change. Change must be returned: no accounting rule exists for money above the total. An earlier day of payment is evidence only (`occurred_on`); `received_at` stays the time of recording and decides the posting day. The order worker reads due receipts, signs each one with a separate key, calls `routine_cash.post_receipt`, reads the native documents back and only then acknowledges them. WooCommerce gets its receipt last. Each step is idempotent by receipt ID and is retried with a delay.
- **Failure and recovery.** A permission refusal carries only `DocType:permission` names (`missing_permissions`), which become the receipt's error code. Every attempt and resume is kept in `mp_commerce_cash_events`. `collection` and `accounting` are separate states, so an accounting failure never makes a paid order collectable. `routine_cash` clears `ignore_permissions` on the mapped invoice, because ERPNext releases differ in setting it.
- **Placement.** Receipt posting is a step of the existing order worker, because that worker already owns the financial ERPNext identity, evidence keys and the exact order link. There is no new service, timer, n8n workflow or request ledger.
- **Completion.** WooCommerce checks its own stored receipt, amount, package receipts and a clearance signed with a key that no other scope shares.

## Payment processors

`integrations/commerce/payment_processors.py` is the contract for any card processor. It activates nothing.

- **Evidence.** An adapter reads its processor and returns one normal form: processor, environment, merchant account, payment reference, captured and refunded amounts and the order identity. `orders.match_capture` applies the same checks to every processor. Authorizations, declines, device screens and Woo statuses are not evidence.
- **Capabilities.** An adapter declares what it provides. Anything else raises `UnsupportedCapability`. `ProcessorUnavailable` means unknown, neither paid nor unpaid. Requesting, voiding and refunding money are named but no adapter provides them.
- **Accounts.** `ProcessorDirectory` keeps two questions apart. A route for channel, site and tender names the one `active` account for new sales. `for_payment` finds the account that took a recorded payment, also when it is `historical`, and never substitutes another. Switching or rolling back changes routes only.
- **Attempts.** `payment_attempts.py` holds the rules for collecting one order: one open attempt at a time, exact amount, order revision and tax evidence, no cash while a card result is unknown, and `review` when a second payment appears. The ordered tender is not rewritten. Storage belongs to MushroomProcess and is not built yet.
- **ERPNext posting.** `clover_payment.reconcile_capture` posts for Clover and for any processor that both `commerce_capture_processors` in `site_config.json` and `processors` in the routine policy name with the same merchant and clearing account. Each needs its own evidence key and clearing account. Clover receipts keep their stored identity; other receipts include the processor. Restores remove the setting. No example or host enables one.
- **Order worker.** `routine_order_policy.processors` maps a further processor to its Woo gateway and merchant account. It also needs an adapter in `card_processors.QUALIFIED`, which is empty, and its own key in `COMMERCE_CAPTURE_EVIDENCE_KEY_<PROCESSOR>`; the worker credential allow-list gets that name when the first adapter is qualified. An incomplete entry stops the cycle before any work. MushroomProcess (migration 118) must list the processor in `mp_commerce_capture_processors()`. Until it does, those orders stay at `gateway_review` and ERPNext posts nothing for them. Before ERPNext posts a capture, the worker also has MushroomProcess match it in a transaction that is rolled back; a refusal stops for review with nothing posted. An order admitted with another tender stays held when its payment method changes.
- **Settlement.** An adapter can turn payout detail into lines for `settlement_contract.py`, which is the same for every processor.

Clover is the only adapter in use; the order worker constructs it directly, and operator review, guided decisions and completion accept only Clover card orders. `stripe_evidence.py` is a test-key-only candidate. See the [qualification and plan](../acceptance/payment-processor-qualification.md).

## Shipping and actual-postage contracts

The 066 MP schema queues existing Woo/ERP shipment acknowledgements only at actual
handover. Each assignment retains its original movement reference, so partial and
multi-box dispatches use the existing retry contracts. Per-box tracking is copied
to the associated movement packages. The Woo compatibility plugin already displays
tracking and completes an order only when all purchased quantities have receipts.
Installed Woo native fulfillment API/version acceptance is still required before
replacing that bridge; this change does not infer installed capabilities.

Actual postage costs/refunds are independent from the customer-paid shipping
charge. `postage_reconciliation.py` reads immutable MushroomProcess migration 072
cost events from `public.mp_shipping_actual_cost_events` (`carrier_environment IN ('production', 'manual_actual')`)
and signs them; the ERP `rootedops_commerce.postage.record` boundary verifies
the signature, immutable provenance (`tem` and `unknown` are always rejected),
site/order scope, accounting role, company and USD posting accounts. It creates
**draft** Journal Entries only (`docstatus=0`; automated submission is prohibited)
using the existing durable external receipt registry. Same reference and payload
return the same ERP result; conflicting evidence needs reconciliation. Refunds
must refer to an acknowledged original purchase of the same amount, provenance
and company. No stock movement, Sales Invoice modification or revenue
recalculation occurs.

An accountant must review the shipping expense and funding/clearing account pair
before enabling configuration. The funding account depends on the approved USPS
Payments arrangement; do not assume ordinary website credit-card billing applies.
No account is created, selected or enabled by the example configuration. Draft
review/submission is separate from outbox acknowledgement. EPS/card settlement
reconciliation remains a separately documented follow-up increment.

MushroomProcess owns assignment, boxes, actual postage/refunds, label artifacts, printing and physical handover. RootedOps retains the quantity/tracking bridge and stock-neutral ERP fulfillment receipts. No new checkout rates, stock changes, revenue calculation, purchases or pickups are authorized. See the [operating procedure](../../operations/commerce.md#shipping-cost-reconciliation).

## Clover funding and fee reconciliation

Clover charge details identify transactions, not actual deposit composition or processing fees. The settlement contract requires a reviewed funding report, merchant statement or verified funding API with merchant/currency, source hash, funding identity and matched bank evidence. Gross clearing is checked against posted ERP GL by channel and voucher. Actual withheld fees, separate fee debits, posted reversals and explicitly classified adjustments are distinct; gross less net is not inferred as fees. Reimports resolve the same draft; conflicting or reused bank, line or voucher references and unbalanced evidence stop for reconciliation. No automatic submission or live merchant acceptance is implied.

Implementation: `erpnext/apps/rootedops_commerce/rootedops_commerce/clover_settlement.py`, `settlement_contract.py` and `integrations/commerce/import_clover_funding.py`. See the [operating procedure](../../operations/commerce.md#clover-settlement-staging).

Provider references: [charge API](https://docs.clover.com/dev/reference/getchargescharge), [charge example](https://docs.clover.com/dev/docs/get-a-charge), [Finances and deposits](https://docs.clover.com/dev/docs/test-merchants-get-the-new-clover-dashboard), [monthly statements](https://clover.streamlinepayments.com/hc/en-us/articles/4493016775188-How-can-a-merchant-access-their-monthly-statement). Merchant-specific funding API and export layout remain unverified.
## Dynamic reviewed catalog mapping contract

`integrations/commerce/catalog_mapping.py` and `rootedops_commerce.catalog_mapping`
implement a versioned, explicitly reviewed catalog activation contract replacing
the fixed 24-product (`ecommerce_id` 62–85) cohort while keeping `legacy_24`
available for controlled cutover and rollback:

- `load_reviewed_cohort` reads active, paused, disable-pending, disabled, and
  order-admission mappings from MushroomProcess `public.mp_catalog_worker('active_cohort')`,
  enforcing unique `ecommerce_id`, `woo_id`, SKU, and `source_key` identities and
  failing closed on unsupported `catalog_mode` values or a missing MushroomProcess
  connection in `dynamic_reviewed` mode.
- `scripts/commerce_stock_publish_local.py`, `integrations/commerce/mp_publication.py`,
  and `integrations/commerce/production_order.py` (`review`, `work-once`, `cycle`,
  `publish`) consume the same cohort revision without falling back to stale static
  `orders.json` entries in `dynamic_reviewed` mode, preserving `rootedops-fulfillment.php`
  stock-decrement, cutoff, discounted/zero-balance, and `_rootedops_source_key` protections.
- `validate_legacy_24_rollback` enforces rollback preconditions whenever `legacy_24`
  runs against an active MP `074` database, refusing to reactivate disabled/paused
  legacy mappings (`62..85`), publish drifted identities, or orphan active or
  open-order non-legacy mappings.
- New product creation (`execute_new_product_request` + `rootedops_commerce.catalog_mapping.create_or_link_product`)
  establishes canonical ERPNext `Item`, `Commercial Product Content` (`Draft`),
  and positive reviewed `Item Price` before creating non-sellable WooCommerce
  drafts (`status=draft`, `stock_quantity=0`, `backorders=no`) with durable
  `idempotency_key` reconciliation on uncertain timeouts.
- Editorial drift detection (`detect_editorial_drift`) is strictly read-only,
  never writes live WooCommerce descriptions/SEO, never reverse-syncs into ERPNext,
  and protects WooCommerce storefront media. See
  [Inventory & Commerce Mapping](../../operations/commerce.md#inventory--commerce-mapping-catalog_modedynamic_reviewed).
- **Recurring commercial catalog publication (`MushroomProcess#86`)**: `rootedops_commerce` `0.3.12` (`catalog_publication.py` and extended `Commerce Channel Override`) + `integrations/commerce/catalog_publication.py` + `scripts/commerce_catalog_publish.py` implement reviewed initial reconciliation, digest-locked ERP backfill, recurring ERPNext-to-WooCommerce projection of shared titles, short/full descriptions, shared SEO metadata, base prices with explicit channel overrides, and commercial identifiers (SKU/GTIN) across simple products and variations with `context=edit` readback, durable SQLite receipts, revision-aware retries, and strict protection of WordPress imagery, physical stock, reservations, orders, and non-sellable draft status. See [Recurring Commercial Catalog Publication acceptance](../acceptance/recurring-catalog-publication.md).
- **Google Shopping & Meta commerce feed migration (`#155`)**: `integrations/commerce/channel_feeds.py` and `scripts/commerce_channel_feeds.py` generate validated Google Merchant Center RSS 2.0 XML (`g:` namespace) and Meta Commerce Manager CSV feeds grounded in ERPNext commercial authority, MushroomProcess-derived availability (with stale-stock drift exclusion), WordPress public media (`https://dankmushrooms.net`), and reviewed external offer/retailer ID crosswalks with legacy Ecwid diff verification. See [Google Shopping & Meta Commerce Migration Plan](../../operations/google-meta-commerce-migration.md).


### Publish and activate authorization (MushroomProcess 105)

- `mp_catalog_publish_authorizations` holds one row per submission; at most one per mapping is open. States: `accepted`, `processing`, `waiting`, `needs_decision`, `failed`, `completed` (outcome `available` or `active_no_stock`), `cancelled`, `expired`. Stages: `products`, `content`, `compliance`, `publication`, `activation`, `storefront`.
- `mp_catalog_publish_plan` derives the first unfinished step from the existing request ledgers and readbacks. `advance_publish_authorization` queues that step through the unchanged 099 operator functions in the operator's name. The authorization is not a second request ledger.
- `request_key` identifies a submission. The same key and inputs return the same authorization; the same key with other inputs is refused.
- `execute_catalog_requests` repeats advance, requests and classifications for up to seven rounds per run, until nothing is left.
- The classification contract is `tax_classification_options()`, `catalog_item_classification(item)` and `record_catalog_classification(item, category, operator, request_id, mapping, expected_prior)`. Outcomes are `recorded`, `unchanged` or `refused` with a code. MushroomProcess accepts a completed save only with a readback that shows the chosen category.
- `editorial_html.compare_html` returns `identical`, `serialization` or `content`. MushroomProcess stores the pair of ERPNext and WooCommerce hashes that a content comparison verified, so the stock publisher's hash-only readback does not report the same pair as drift.

### Publication authorization and completion scopes

- The stock marker holds `stock:<policy sha256>`, `projection:<DSN file sha256>` and `target:<sha256 of the reached target>`. The publisher recomputes the first two from its own systemd credentials before connecting and the third from the open connection. A marker of any other shape is refused.
- The stock login may execute only MushroomProcess `mp_stock_publisher(jsonb)` (actions `active_cohort`, `inventory`, `confirm_stock`, `record_visibility`). Activation tests effective rights as that login, including inherited and `PUBLIC` ones. A maintained unit never falls back to direct table reads.
- WordPress settings are compared with the proposed stock policy (`shop_check`) before any previous publisher stops: origin, integration switch, required functions, and an integer cutoff equal to the policy's.
- An isolated target is identified by the declared database host and PostgreSQL system identifier in addition to its database name.
- WooCommerce order completion accepts two signed scopes with separate keys: the Clover clearance (`ROOTEDOPS_COMPLETION_KEY`) and `zero-balance-v1` (`ROOTEDOPS_ZERO_BALANCE_KEY`). Equal keys disable the second scope. It requires the same policy ID in the worker's `zero_balance_completion` block and in `ROOTEDOPS_ZERO_BALANCE_POLICY`, a 0.00 total, and no payment method, transaction or refund.
- Automatic completion is authorized per order by MushroomProcess migration 103. `mp_commerce_completion_evidence` returns ready or the first unmet reason; `mp_commerce_record_completion` records `authorized` with the evidence and policy digests before WooCommerce is asked, and `completed` or `review` after. `completed` is final. The audit table is append-only.
- A refused completion is held until its evidence or policy digest changes. A lost reply is settled from the WooCommerce receipt and never by a second request with different evidence.
- The notifications, admission and scheduler units receive a copy of their activation marker (`<component>:<policy sha256>`) as a systemd credential and exit before any connection when the policy differs.
- The scheduler reads the order inbox and uses WooCommerce's own webhook object for redelivery. It does not sign, build or change an order payload. The receiver answers WooCommerce's unsigned connection ping (`webhook_id=N`) with 200 and stores nothing.

The [gate inventory](commerce-gates.md) lists what can stop a product, a checkout or a delivered order, and why.

## Checkout tax policy v2

ERP policy approval must cover the exact collector, storefront, effective
dates, address sourcing, item and fulfillment method, Woo settings and ERP
liability account. Give each policy revision a new ID, preserve the effective
interval and canonical digest in both destinations, and record the reviewer,
approval reference, authority publication and jurisdiction evidence. Match the
rule to the applicable date before admitting an order. The current routine
implementation uses the UTC checkout day. Any authority or accounting requirement
for a different transaction date basis must be resolved before approval.

| Area | Established basis and required approval evidence |
| --- | --- |
| Colorado state and state-administered local | Review each state, city, county and special district component, its authority, rate and applicable exemptions. Record the effective DR 1002 edition and exact GIS jurisdiction set. [Colorado Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide), [DR 1002](https://tax.colorado.gov/DR1002) |
| Self-collected home-rule municipalities | Review the city's ordinance and administration on the transaction date for food, freight, coupons, fees, sourcing and registration. Confirm coverage even where a city participates in SUTS. Greeley's municipal treatment remains an operator decision. [Colorado local tax administration](https://tax.colorado.gov/local-government-sales-tax), [Greeley Sales Tax](https://greeleyco.gov/Business/Business-Operations/Sales-Tax) |
| Grocery food and cultivation supplies | Colorado has an exemption for qualifying food for home consumption, and local treatment can differ. Review each grocery SKU against that definition and each local rule. Review cultivation SKUs and any agricultural exemption prerequisites by product and use. Record the approved class and tax treatment per jurisdiction. [Colorado Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide), [Agriculture guidance](https://tax.colorado.gov/sales-use-tax-topics-agriculture) |
| Freight | Associated delivery charges generally enter Colorado's taxable purchase price unless separately stated and separable. An actual no-charge pickup alternative can establish separability, subject to the facts and the restriction on overstated or shifted charges. Record method-specific customer choice, invoice presentation and the approved treatment and base for every applicable authority. A fully discounted cart with paid freight still requires this review. [Colorado Sales Tax Guide, calculation of tax](https://tax.colorado.gov/sales-tax-guide#calculation-of-tax) |
| Discounts | A retailer-funded store coupon generally reduces Colorado's taxable selling price. Manufacturer or other reimbursed coupons can require a different base. Approve coupon funding, applicable gross/net basis, line allocation, rounding and jurisdiction treatment. Keep owner-distribution or use-tax treatment separate. [Colorado Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide) |
| Pickup and local delivery | Colorado generally sources possession at the seller's business to that location, and delivery elsewhere to the receipt location. Require the pickup facility or actual delivery address, the approved source basis and effective local rules. This version routes pickup and delivery needing a different basis to review. [Colorado Sales Tax Guide](https://tax.colorado.gov/sales-tax-guide) |
| Retail delivery fee | Review motor vehicle delivery into Colorado, whether any item is subject to state sales or use tax, qualified retailer eligibility, and current fee period. The state has a prior-year qualifying retailer exemption and rules for businesses with no prior-year sales. Keep fee liability and any home-rule tax on the fee separate from sales tax and freight. Routine v2 admits only cohorts with an explicit approved `not_due` disposition covering every admitted cart. Actual fees, retailer-paid fees requiring recognition, or uncertain applicability go to review. [DR 1786](https://tax.colorado.gov/DR1786), [Fee rates and municipal treatment](https://tax.colorado.gov/retail-delivery-fee-rates) |
| Interstate | For each ship-to state document physical and economic nexus, thresholds and measurement periods, registrations, marketplace responsibility, collection start or end dates, and local sourcing/rules. Colorado's inbound remote-seller rules are Colorado-specific. Keep outbound states outside routine coverage until their own official authorities and the operator review support the decision. [Colorado out-of-state business guidance](https://tax.colorado.gov/out-of-state-businesses) |
| Jurisdiction records | Retain the full-address provider response privately, with the provider and dataset edition, match quality, stable IDs, effective day and evidence reference. Establish policy from authority material even when GIS also reports rates. Preserve revisions and prohibit ZIP-only resolution. [Colorado GIS](https://tax.colorado.gov/GIS-info), [GIS API](https://tax.colorado.gov/GIS-API) |

### Product identity and classification

WooCommerce owns publication, purchase eligibility and order placement. MushroomProcess owns physical stock and
reservations. ERPNext owns the Item behind a WooCommerce product and its tax classification. No component keeps a
second list of products that may be sold.

- `integrations/commerce/checkout_catalog.py` reads both facts for the cart's products through
  `rootedops_commerce.item_tax_review.checkout_products`. Its cache holds complete ERPNext answers only.
- Checkout evidence and the order quote may carry `item_tax`: Item to `review_id`, `commercial_class` and
  `gis_classification`. `determination_sha256` covers it. The order worker applies it over the installed policy.
  ERPNext accepts it only when each entry equals the immutable `Commerce Item Tax Review` in force on the order date.
- `policy_sha256` covers the reviewed tax rules only. Product changes do not change it. Evidence without `item_tax`
  is validated as before.
- `mappings` and `item_classes` in an installed policy are earlier records, used only where ERPNext holds none.
- Order admission takes its mappings from MushroomProcess's active cohort without a minimum size. A line without
  a MushroomProcess mapping is held for ERPNext entry; no inventory identity is created.

### Dynamic Colorado jurisdiction and rate resolution

When `co_gis.dynamic_jurisdictions.enabled` is `true`, standing RootedOps business configuration remains covered by `policy_sha256` while upstream Colorado GIS determinations, source-derived municipal administration metadata, and newly observed WooCommerce rate IDs evolve independently as transaction data:

- `co_gis.dynamic_jurisdictions` defines `collection_scope` (`state: "CO"`, `allowed_levels`, `allowed_tax_types`, `require_state_row`), `administration_metadata` trust/freshness rules (`mode: "upstream_or_cache"` or `"upstream_only"`, `max_cache_age_days`, `default_by_level` requiring `municipal: "unmatched"`, optional `blocked_jurisdictions`), `liability_routing` (`by_route`, optional `by_level` within an authorized route, optional `by_jurisdiction`), and optional `optional_freight` (`allowed_routes`, `review_reference`, `authority_references`, `excluded_jurisdictions`). No statewide municipality database is embedded in `channel_tax_policy` or committed in Git; business policy candidates are staged by `scripts/commerce_co_dynamic_policy.py` (`prepare` / `enable-route`) using `config/commerce-co-dynamic-tax.example.json` as schema reference.
- Upstream Colorado GIS (`integrations/commerce/co_ttr.py`) supplies exact address/jurisdiction resolution, tax rates, product taxability, and optional native upstream administration/SUTS fields if present. Because live `automation.rates.list` omits administration/SUTS/effective-date fields (confirmed via operator civic probe on 2026-12-27), `integrations/commerce/co_admin_metadata.py` maintains an automatically refreshed, minimal, effective-dated runtime cache (`/var/lib/rootedops-tax-metadata/co-admin-metadata.json`, overrideable via `COMMERCE_CO_ADMIN_METADATA_CACHE`) derived from official CDOR DR 1002, SUTS Participating Jurisdictions, and Tax Memo sources with SHA-256 provenance, completeness bounds, tamper-evident `cache_sha256`, and durable sibling run-state (`co-admin-metadata-state.json`).
- Metadata lifecycle orchestration follows `docs/engineering/specifications/integration-architecture.md` with zero manual bootstrap or recurring operator commands:
  - Committed n8n workflow `RoTaxMeta0000001` (`n8n/RootedOps - Colorado Tax Metadata.json`) schedules refresh runs every 6 hours against the socket-activated host endpoint `rootedops-tax-metadata.socket` + `rootedops-tax-metadata@.service` (`scripts/commerce_tax_metadata_endpoint.py`, private port `8106`, `Accept=yes`, `StateDirectory=rootedops-tax-metadata` mode `0750`, `UMask=0027`, Bearer `COMMERCE_TAX_METADATA_TOKEN`, `LoadCredential=tax-metadata.env` + volatile `tax-metadata-authorized`).
  - `POST /v1/run` enforces exclusive `fcntl.flock` overlap fencing (`409 busy`), bounded exponential retry backoff (`1800s` -> `21600s` cap), freshness skip (`200 idle` or `200 attention` within 14 days of `valid_through`), atomic `0640` publish + directory `fsync`, and strict last-known-good preservation on upstream errors (`502 error`). `GET /v1/health`, `checkout-tax` `GET /health`, `deploy_commerce_release_b.py catalog-status --component tax-metadata`, and n8n `RoCatOutcomes001` (`ATTENTION`) surface freshness, `valid_through`, provenance, consecutive failures, next retry, and next scheduled run.
  - `deploy_commerce_release_b.py enable-catalog --component tax-metadata` automatically executes sandbox `--self-test`, verifies `/v1/health`, bootstraps the initial cache via `POST /v1/run` (`reason: "bootstrap"`), validates freshness and `0640` group readability for `rootedops-checkout-tax.service`, and fails closed if bootstrap fails. `checkout_tax.py` reloads cache updates atomically with zero restarts and triggers at most one single-flight, 900s-cooldown background reconciliation (`reason: "reconcile_unmatched"`) on unmatched/stale metadata when `COMMERCE_TAX_METADATA_URL` and `COMMERCE_TAX_METADATA_TOKEN` are configured. Unmatched municipalities never default to `state_administered`.
  - Reboot recovery (`commerce_standing.py`), backup fencing (`backup/commerce-timer-fence.sh`), and restore fencing (`commerce_release.py`, fencing both `rootedops-tax-metadata.socket` and `RoTaxMeta0000001`) manage `tax-metadata` alongside the other commerce components.
- Tax calculation (`co_gis_policy.calculate_authoritative_tax` / `checkout_co_gis.calculate_quote_preview`) is separated from remittance readiness and order acceptance:
  - Provider outages, address mismatches, and malformed responses fail closed with `colorado_gis_review` (HTTP `503`).
  - Unresolved collection/registration obligations, unmatched municipal identities, and missing/stale/expired administration metadata fail closed with `tax_collection_scope_review` (`422` or `503` for transient metadata unavailability/staleness).
  - Unconfigured or disabled remittance routes (e.g., disabled `home_rule_suts` or unconfigured `home_rule_direct`) calculate authoritative tax cleanly (`tax_calculated: true`) while refusing order acceptance with HTTP `422` `tax_remittance_readiness_review` (`remittance_route_disabled:<route>` / `remittance_route_unconfigured:<route>`).
  - Unreviewed paid freight fails closed with HTTP `422` `tax_shipping_policy_review` (`freight_jurisdiction_unreviewed`).
- `/calculate` returns deterministic dynamic rate specifications keyed by `co:<24-hex>` with `dynamic: true`, `rate_percent`, and canonical `native_label`. `rootedops-jurisdiction.php` resolves or atomically inserts an append-only row in `wp_woocommerce_tax_rates` under reserved class `rootedops-co-evidence` using MySQL `GET_LOCK` and double-checked reads, never modifying or deleting historic rate rows.
- `/verify` independently obtains the Colorado GIS determination and compact per-transaction `co_gis_admin` provenance, extracts a bijective `co_gis_rate_ids` map (`co:<24-hex>` -> numeric Woo `rate_id`) from the order's `tax_lines`, verifies line and total arithmetic, and signs `co_gis`, `co_gis_rate_ids`, and `co_gis_admin` inside `rootedops_checkout_tax_v1` (`determination_sha256`).
- The order worker and ERPNext (`rootedops_commerce.co_gis_policy.effective_rule` and `tax_contract.validate_channel_evidence`) replay the unchanged standing policy (`policy_sha256`), verify `co_gis_rate_ids`, `co_gis_admin`, and every enriched component field (`rate_percent`, `tax_type`, `location_code`, `effective_date`, `administration_route`, `remittance_channel`, `account_head`), post the exact ERP Liability GL rows, and persist complete jurisdiction-level evidence in `Commerce External Receipt` (`tax_contract.summarize_jurisdiction_liabilities` aggregates filing totals across shared liability accounts).
- Legacy static `co_gis.authorities` policies, legacy inline `administration_registry` policies, and previously signed proofs remain backward compatible.

Version 2 verifies signed, tax-exclusive USD shipments using a single reviewed
Woo method instance. It verifies the approved rate percentage against each
allocation using the net merchandise amount or the separately stated freight
line amount with cent half-up comparison, then independently reconciles per-rate
merchandise and freight totals and exact ERP liability rows. The approved
rounding rule selects whether the component total sums rounded line amounts
or rounds the subtotal of unrounded allocations. Use cohorts whose approved
calculation fits that model. Mixed freight bases, alternative rounding, coupon
reimbursement, jurisdictions with incompatible rules and fee posting require
separate approved implementation or review. A freight class identifies the
non-stock charge line and does not provide its rate or exemption.

These requirements contain no approved production rates, nexus determinations,
municipal decisions or retailer fee exemption. Operator approval is still
required for the jurisdiction/method cohorts, exemptions, retailer status,
liability accounts and Woo parity. See the
[operator contract](../../operations/commerce.md#address-resolution-contract).

### Release and recovery interface

`scripts/commerce_release.py` is the one entry point for bringing commerce software up to date. Bare-metal recovery (RootedOps #306) calls it instead of keeping a second procedure. It answers the version 1 deployment component protocol, so the recovery orchestrator registers it as one `CliComponentAdapter` (`commerce-c6-suite`) with this fixed command prefix:

```text
python3 -B scripts/commerce_release.py --component-interface --mp-repo PATH --dotenv PATH --profile PATH
```

`preflight`, `apply` and `verify` run the steps below for exactly the planned RootedOps and MushroomProcess revisions. `activate` installs and activates only the scoped stock publisher for a reviewed policy digest, and is refused while a previous publisher is active; a populated production host uses the cutover instead. `rollback_or_fence` removes every commerce authorization and stops the commerce timers.


- Fresh installation, restore and upgrade differ only in what already exists. Each step reports `current`, `pending`, `unconfigured`, `manual` or `blocked`; a missing container or credential is `unconfigured` and never stops unrelated steps.
- Host differences are data: `--profile` names containers, databases, the ERPNext site and an isolated target. A null value leaves that part unmanaged.
- `apply` accepts only the SHA-256 of a stored plan, which covers both revisions, the profile and the pending steps. It is resumable, and exit status 0 means that every step ended `current`, `unconfigured` or `manual`.
- It writes no authorization marker, enables no timer and does not run the stock and catalog cutover. A recovery therefore ends with writers off. Enabling them is a later reviewed step on that host, with new activations; markers and projections are never restored.
- The check-only step `reboot_recovery` reports what an ordinary reboot would bring back ([decision](../decisions/commerce-standing-authorization.md)). On a host that a restore fenced, a reviewed `enroll` releases the fence before any activation.
- After a restore, `provision_stock_publisher.py provision` reconciles the login with the credential in the restored `.env`.
- It never builds or promotes an ERPNext image and never changes the WordPress image.

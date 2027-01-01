# Ecwid retirement readiness

This source review covers December 11, 2026. Keep the subscription active pending the retirement gates below. [RootedOps #26](https://github.com/RayzorDuff/RootedOps/issues/26) coordinates the exit. The original umbrella #20 remains closed.

## Evidence baseline

| Repository | Reviewed main SHA | Source version |
| --- | --- | --- |
| RootedOps | `f361542956b02de1240132c66bd0d619e522c7d2` | 1.7.0, `rootedops_commerce` 0.3.10 |
| MushroomProcess | `ba1a883da20f507ac1fe55fae92a0b68214c753f` | 1.4.0 |
| SignatureGate | `5e75b91e57350638f229e608205519e655b67183` | 1.4.0 |

Installed revisions, deployment config and last-success readbacks remain unverified. The execution environment could not resolve the production SSH alias. No production credentials, authorized Ecwid exports or merchant statements were available. Issue evidence is useful for scoping and retains its recorded environment and acceptance date.

RootedOps #221 and MushroomProcess #143 are merged. The coordinated issue record reports 11 and 15 successful CI checks on their respective PR heads, `4de20ba8652659be7b131f9d6ca41783907b3dca` and `7582b64b4b45bbb8c2839a4b5f9455fd87cf152b`. Those heads include the #217/#139 discounted order pair and the staged shipping work. Clover funding [PR #114](https://github.com/RayzorDuff/RootedOps/pull/114) was open at `7dd14a01b3885f65f9fa9c193ec31243875af8c1`. It prepares draft settlement journals from reviewed funding and matching bank/clearing evidence. It cannot establish entitlement continuity or actual production settlement.

## Tracking disposition

| Tracker | Disposition |
| --- | --- |
| RootedOps #1, #3 | Retain integration registry and commercial order lifecycle acceptance. Verify retries, posting and channel/processor identities. |
| RootedOps #2 | Closed catalog service milestone. Historical evidence covers 22 installed migration-cohort catalog records and separately reports a 24-row inventory crosswalk. Keep production editorial acceptance under MP #86. |
| RootedOps #4 | Deferred. Continue Clover. |
| RootedOps #20, #26, PR #114 | Preserve #20 as history. Use #26 for coordinated exit, merchant independence and funding evidence. Keep PR #114 under review. |
| RootedOps #131, #156 | Reconcile historical orders and customer identities. Delay notifications until account access and fulfillment are accepted. |
| RootedOps #149 | Continue Dank Authentik and explicit account linking. Preserve Woo and ERP purchasing identities. |
| RootedOps #152, #155 | Prove redirects/QR continuity and verify or obtain explicit disposition of Google and Meta commerce feeds. Preserve stable site keys. |
| RootedOps #166 | Reconcile the running WordPress deployment against the reproducible configuration and backup. |
| RootedOps #215, PRs #217/#221 | Candidate code merged. Native CI is distinct from installed worker and operator acceptance. |
| RootedOps #222, MP #80/#145 | Dynamic stock and admission mapping work remains open. Preserve disabled/unmapped and UPC/GTIN coverage under the same mapping workflow. |
| MP #85/#86 | Continue channel/processor separation and shared ERP content projection. Track live editorial acceptance in #86. |
| MP #110 | Keep internal routing audit independently scoped. |
| MP #127/#144, PR #143 | Integrated shipping code merged. Continue operator acceptance and keep shipping enhancements separately tracked. |

## Worker register from source

| Flow | Source and behavior | Installed evidence needed |
| --- | --- | --- |
| ERPNext to Woo shared content | `editorial_projection.py` supports one reviewed, hidden simple draft with ID/SKU/provenance checks and protected-field readback. `catalog_sync.py` reconciles native ERP headings/descriptions; it does not publish Woo content. | Approved initial full-population comparison, recurring execution and destination readback. Price, barcode, classification, media references and variation coverage need separate checks. |
| MP to Woo stock | `commerce_stock_publish_local.py` and `mp_publication.py` enforce the reviewed IDs 62–85, single owner per pool, reservation adjustment and revision/readback checks. `commerce_woo_recurring.py` also contains historical reviewed draft stock logic and a local lock. | Inspect `dank-woo-stock.timer`, service entry point and revisions. Prove writer ownership and full mapping coverage. |
| Woo to ERP customers, ERP to Woo customer projection | WordPress customer MU plugin emits Woo customer signals. RootedOps customer worker and Frappe customer links separate Woo IDs from ERP customer/contact. | Inspect running customer timer, signal/backlog, destination links and installed outbound projection behavior. |
| Woo to MP and ERP orders | Signed webhook intake, durable inbox and restricted order processing. Reviewed ERP and MP reservations/confirmation have independent evidence. | Release versions, effective admission allowlists, worker receipt, oldest event and expected versus processed orders. |
| Clover to ERP capture and settlement | Capture reconciliation and ERP receipt registry are separate from the historical MP Clover polling/webhook workflows. Funding draft code is in PR #114. | Current Clover polling scopes, merchant/environment, real order-to-payment and funding-to-bank trace. |
| MP to Woo and ERP fulfillment | Dispatch/acknowledgment workflows, WordPress tracking bridge and ERP fulfillment receipts. MP 066 hands off actual dispatch, and later shipping migrations extend provenance. | Compare installed Appsmith and n8n exports and database migrations. Trace one partial and one multibox dispatch to both destinations. |
| Authentik to WordPress | Tracked Authentik MU code and Dank implementation #149. | Verify issuer/subject and customer linking in Dank independently of accepted Rooted Psyche board work. |
| External commerce feeds | #155 tracks Google/Meta migration. Goodie Bag initially ingested the public site. | Actual source and diagnostic screens, stable feed IDs, approved products, availability/price freshness and public URLs. |

On the host, privately inventory timers and their services, cron, Compose scheduler processes, WordPress plugins/MU plugins/webhooks/Action Scheduler, Frappe hooks and jobs, n8n active and inactive workflows, MP triggers and Appsmith exports. Collect exact code/workflow revisions and execution identities. For each installed writer capture trigger, expected latency, limits/backoff, last success and readback, expected/processed counts, failure/quarantine and backlog age. Preserve ledger identities and checkpoints. Keep credentials, personal records and raw evidence out of Git.

## Ecwid references and classification

| Reference | Classification and disposition |
| --- | --- |
| MP Ecwid Catalog Sync - PGSQL and Ecwid Order Updated - PGSQL | Legacy Ecwid API/webhook exports marked inactive in source. Confirm installed status and credential usage. |
| MP Ecwid Order Updated legacy workflow | Export is marked active. This is a restore/import risk to verify independently of installed n8n status. Rehearse with retired writers disabled before network access. |
| MP Commercial Inventory Sync, Clover reconciliation workflows and older fulfillment exports | Compatibility or potential runtime dependency. #20 previously recorded an enabled revised schedule after the older sync was archived. Inspect the actual Ecwid HTTP branches/bindings, not only workflow names. |
| RootedOps Ecwid extraction, catalog migration and history tools | Deliberate migration tooling. Retain offline readers and guarded import capability. Review host scheduling and credential presence. |
| Woo Ecwid history MU plugin, source markers and order/customer crosswalks | Historical provenance/compatibility. Preserve IDs and suppression of live downstream side effects. |
| Legacy routes, domain/QR, feeds and backups | Live disposition unknown. Check hosted links and redirects, Ecwid subscriptions and provider connections, recovery environments and production schedulers. |

## Retirement gates

| Requirement | Result | Required evidence |
| --- | --- | --- |
| Complete protected Ecwid archive | BLOCKED | Final export and restore/read checks with timestamp, source counts, hashes and retention. Include catalog/media, customers, orders/lines, tender, refunds, discounts, taxes, shipping and fulfillment. |
| Historical orders and financial totals | BLOCKED | Source ID crosswalk and count/amount reconciliation across destinations and archive. #131 reports historical ERP sales still to review. Check existing ERP references before any approved backfill. |
| Customer identities | BLOCKED | Full migration/archive/merge/exclusion partition and Woo/ERP readback, including guest and shared emails. |
| Catalog migration and exclusions | BLOCKED | Full ERP, Woo, MP and archive population comparison, including disabled records, variations, UPC/GTIN and pool eligibility. Existing cohort evidence is narrower. |
| Unresolved Ecwid orders | BLOCKED | Final open orders, refunds and fulfillment disposition from the source. |
| Required runtime Ecwid dependencies | BLOCKED | Installed n8n, WordPress, external feeds, queues, credential use and scheduled jobs verified during observation. |
| Replacement stock and order processing | BLOCKED | Production readbacks and representative orders. Test paid/pending/failed, discounts and free shipment, zero balance, guests/accounts, local delivery/pickup, dispatch, refunds, duplicate/out-of-order delivery and retry. |
| Clover independence | BLOCKED | Determine whether Ecwid is direct-billed or linked through Clover Sell Online. Match the Ecwid line item to the agreement and obtain merchant-specific confirmation of Woo gateway/API, POS/Flex, refunds/history, funding and settlement continuity. |
| Google and Meta | BLOCKED | Accepted feed/approval diagnostics and attribution or explicit operator disposition. |
| Legacy links and QR | BLOCKED | Check actual historical QR and public destinations without requiring Ecwid. |
| Backup and restore | BLOCKED | Rehearse archive reading and isolated recovery with disabled legacy writers, preserved acknowledgments and no historical replay. |
| Shutdown procedure | PASS | Procedure below prepared. Approval and execution are separate. |

The operator reports Clover currently works. Ecwid documents an ordinary billing cancellation that immediately restricts store/admin access and a separate Sell Online connection through Clover. Public help does not identify the Dank Mushrooms billing arrangement. Before a subscription change, obtain merchant-specific evidence and capture any access-dependent records. New Clover developer approval, Moov, Goodie Bag and unrelated shipping features do not gate retirement absent a demonstrated dependency. Keep the January 4 Clover development follow-up separate.

## Final protected archive review

1. Verify the store identity against the active storefront and record the export timestamp and approved UTC cutoff. Capture every page of orders across all statuses, customers, products, variations, SKUs, GTINs and content. Capture linked media bytes, not only URLs. Preserve the original files with their source filters, page boundaries, count reports and retrieval timestamps.
2. Capture order lines, discounts, taxes, shipping amounts and fulfillment evidence. Capture tender references, verified payment and refund evidence, and the separate merchant settlement records where relevant. Export a protected integration inventory with webhook and feed identifiers, account/asset ownership, activation status and configuration references. Keep secrets outside the archive manifest and source repository.
3. Normalize each dataset offline with stable source IDs. Independently reconcile the populations with source counts by status and entity type, variations with their parent product, and recorded order lines, tenders and refunds with the order identities. Investigate missing, repeated, truncated and excluded populations. Preserve the original exports and count artifacts beside the normalized datasets.
4. Run the [offline manifest verifier](commerce-runtime.md) against a restored copy. Inspect the archived media, historical commercial records and payment evidence while Ecwid connectivity is unavailable. Record the location, protection, restore time, recovery point and reviewer. Hold unresolved financial identities, currency and payment decisions for separate accounting approval.

Approved historical review can continue from protected archives only after all identity, source-count, currency, tender, refund, recognition and bank evidence needed for that decision is readable without Ecwid. Keep any case that still requires a live source check open before cancellation. A change to the retirement gates requires a separate operator decision.

## Clover continuity review

**Owner decision, 2026-12-24:** written provider confirmation is not required for retirement. The owner may instead record an explicit acceptance of the unverified continuity risk; see the [retirement procedure](../../operations/ecwid-retirement-readiness.md#4-record-the-other-decisions). This is not provider verification. Retaining Clover processing, completing the archive before cancellation and verifying WooCommerce payments afterwards remain required. The review below is the path to provider confirmation.

Have the merchant administrator match the Ecwid line item and billing action to the actual agreement, merchant and gateway identities. Obtain written provider confirmation that the proposed change preserves WooCommerce payment processing, current API access, Clover Flex/POS and merchant entitlements, earlier transaction lookup, refunds, funding, settlements and reporting. Record the account owner, support case and exact Ecwid-only action in protected evidence. Review the active payment and POS readbacks immediately before and after any separately approved subscription change.

## Deployment, rollback and shutdown

1. Review and merge the audit candidate under the normal Git process. Run the offline comparison against protected snapshots. No service installation, migration or production configuration change is required for the comparison. To revert it, revert the PR and retain the captured inputs and private evidence.
2. Before any worker promotion, record the installed image/revisions, configuration identity, mapping revisions, inbox/outbox and pending work. Rehearse on an isolated copy with external writers fenced. Verify single ownership for each field, reviewed backfill, stable IDs and readback. Under operator approval promote the reviewed repository candidate through normal service deployment. If drift occurs, stop the affected schedule, drain or reconcile in-flight work, restore the previous known-good service configuration and preserve ledgers. Verify current destinations before retrying or reversing any write.
3. With operator approval, finish and verify final Ecwid exports. Disable confirmed obsolete Ecwid triggers and ingress, and preserve their private configuration for recovery. Observe the replacement across its agreed schedule and normal transactions.
4. Confirm the exact Ecwid-only billing action with the operator. Preserve the broader Clover merchant account and working gateway. Revoke retired Ecwid bindings at the approved stage, then cancel only the verified Ecwid subscription with separate explicit approval. Retain the confirmation and final billing. Check Clover availability and replacement sync afterward. If the change affects merchant operation, stop further changes and use the recorded provider support and recovery path. Permanent account deletion requires separate authorization.

## Remaining integration work

Implement production editorial projection under MP #86 with reviewed initial field values, explicit override semantics, readback, drift reporting, and distinct catalog and inventory writer permissions and checkpoints. Implement dynamic mapping lifecycle under #222/#145 with stock ownership, disabled mappings, existing reservations and historical receipts preserved. The offline editorial comparison exercises 23, 24, 25, 100 and 500 records. API pagination, throughput, backoff, overlapping runs, concurrent reservations and backlog recovery still require isolated execution of the real workers.

For Goodie Bag in January, verify initial and ongoing ingestion separately, stable product/variant IDs, price/stock updates, cancellation and order interfaces, settlement reporting and fulfillment responsibilities. Use shared ERP content, WordPress media and MP pools. If channel capabilities do not support reservation safety, review bounded allocation or manual order intake before enabling sales.

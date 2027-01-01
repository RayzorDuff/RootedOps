# Commerce tax hardening acceptance

RootedOps baseline is `32e72d9b10c4bba8338f791b2764b39b662f69a2`. GitHub compared this commit with `main` on December 13, 2026 and reported identical commits. The read-only MushroomProcess checkout was `525f6376f4ab7aecf89b316d32c94a8f2e061ee0`. PostgreSQL fixture schema came from the RootedOps CI pin `3fa7606e45556844caf297daa17c9ac02d864c0d`. See the [installed commerce evidence](commerce-runtime.md) and [coordinated release rehearsal](commerce-release.md) for prior ERP and warehouse integration acceptance.

| Tracker | Verified title and status |
| --- | --- |
| [RootedOps #235](https://github.com/RayzorDuff/RootedOps/issues/235) | Operational order admission and accounting review workflow without per-order shell commands, open |
| [RootedOps #240](https://github.com/RayzorDuff/RootedOps/issues/240) | Scheduled order admission worker deployment (disabled until activated), closed |
| [RootedOps #241](https://github.com/RayzorDuff/RootedOps/issues/241) | Verify reviewed freight and resolve checkout tax destinations, closed |
| [RootedOps #242](https://github.com/RayzorDuff/RootedOps/pull/242) | Integrate reviewed tax and order admission safeguards, merged into the baseline |
| [RootedOps #243](https://github.com/RayzorDuff/RootedOps/issues/243) | Persist WooCommerce and ERP dispatch acknowledgments, closed |
| [RootedOps #215](https://github.com/RayzorDuff/RootedOps/issues/215) | Support reviewed discounted and zero-balance Woo orders through actual fulfillment, open |
| [RootedOps #26](https://github.com/RayzorDuff/RootedOps/issues/26) | Validate and integrate Clover WooCommerce checkout, payment reconciliation and Ecwid subscription exit, open |
| [MushroomProcess #127](https://github.com/RayzorDuff/MushroomProcess/issues/127) | Tracking: Integrated fulfillment, USPS shipment preparation, label printing, carrier pickup and delivery, open |

## Existing behavior

The installed baseline contract verifies an authenticated Woo snapshot and can compare observed Woo tax allocations with an approved class, rate and liability profile. The worker stages the ERP order under approved scope, uses the MushroomProcess-owned commerce ledger and reservation functions, and verifies Clover using read-only merchant evidence. Routine financial scope requires a current signed v2 tax packet. The current v2 policy supports a single shipping line, a reviewed freight class, explicit exemption/zero amounts, line or subtotal rounding, and an approved fee-not-due result. It blocks pickup, fee-bearing carts, refund handling and unsupported classes or locations. Explicit destination overrides and configured full-address profile lookup are supported. The Woo MU plugin supplies jurisdiction metadata from an injected lookup and can continue checkout when none is available. It does not calculate, bind or enforce final checkout tax before payment. The earlier tax adapter accepts a provider callable and rejects discounts or fees it cannot encode. No approved production calculator is wired through it.

The systemd services separate receipt, admission and operator access. The worker's authorization and projected environment live in tmpfs and intentionally clear across reboot or restore. The existing operator API reads scoped status and ERP links. It does not yet consolidate authoritative provider health, full tax coverage, or registration reporting. The ad hoc paid reconciliation previously retried the same verified Clover identity, but no evidence available here isolates the cause of the original HTTP 500. The restricted scope and durable accounting receipts are retained.

The source and earlier installed acceptance identify Clover's gateway, the Woo MU extension surface, and ERPNext 16.13.0 with Frappe 16.14.0. The current production tax plugin inventory, settings and active checkout behavior remain unverified. Docker and systemd read access were unavailable in the development environment. Use an authorized Woo read-only administration or isolated restore inspection for active plugins, versions, Woo tax mode, rates/ZIP priorities, refund and checkout hooks, gateway and checkout path. Avoid raw configuration exports that contain keys, addresses or tokens. A configured Woo tax mode is distinct from a passed tax determination test.

The retained commerce release and admission work references were reviewed without importing changes. The inbox change is additive in the RootedOps-owned PostgreSQL schema. No MushroomProcess migration, Appsmith export, inventory synchronization writer, USPS integration, Ecwid retirement or BookWorks publication changed. Give the respective maintainers the reviewed rollout and recovery window before installation.

## Synthetic verification

| Test | Result and limits |
| --- | --- |
| `CaptureFlow.test_routine_reads_financial_identity_before_repeating_a_write` | Simulated both a 500 before posting and a lost response after commit using an already-authorized $8.55 synthetic processor identity. The latter recovery read the durable ERP result and sent one write in total. This fixture does not decide Greeley tax. |
| `NativeInboxTests.test_financial_retry_backoff_concurrency_and_restart` | PostgreSQL verified exclusive claim, persisted retry due time, unrelated order eligibility, expired lease recovery, stale-lease fencing and exhaustion. |
| Native inbox receipt and reservation checks | PostgreSQL verified concurrent receipt deduplication, lost ERP response convergence, lease fencing and ordered delivery. |
| `NexusMonitorTests` | Synthetic thresholds and financial bases, exact cross-source deduplication, incomplete source coverage, refunds, marketplace inclusion, geographic rejection, reviewed absence of obligation and registration effective-date transition. No actual nexus conclusion. |
| `TestRoutineOrder` | Native CI cases exercise the ERP no-posted-effect response and sanitized rollback along with existing paid, promotional and owner-distribution flows. Local Frappe/ERPNext container execution unavailable. |
| Live-provider and browser checkout | Pending. An initial broader local PostgreSQL run reached a native Woo case whose fixed port 8100 was occupied. The independent focused PostgreSQL rerun excluded network Woo tests. No live external-provider, deployed checkout, Test3 restore or browser fulfillment acceptance occurred. |

## Remaining delivery dependencies

1. Obtain private business history and registration facts for every channel and physical location. Crosswalk canonical transactions including Clover captures, ledger mirrors and historical Ecwid and in-person sales. Obtain tax reviewer sign-off on states with documented absence of nexus, effective registration and marketplace responsibility.
2. Run an authenticated public-address Colorado GIS probe and obtain any required tax-provider sandbox access. Verify reviewable municipality-specific Greeley freight treatment for the synthetic gift; separately verify locality, grocery class, delivery fee trigger and current city code. Keep exact historical cases private.
3. Build and exercise the before-capture quote, verifier and outage behavior described in the [decision](../decisions/commerce-tax-determination.md). Include pickup/delivery and tax/fee liability mapping. Test the ordinary website checkout and independently authenticated Woo-to-ERP-to-MushroomProcess path with authorized synthetic inputs. Test provider unavailability, destination change, duplicate and out-of-order notifications, concurrent/ambiguous financial effects, refund/cancellation and a fresh daily recovery target.
4. Complete authoritative coverage for the remaining states and local profiles and publish verified coverage by date and scenario. The current [authority register](../context/commerce-tax-authorities.md) indexes all 51, with verified evidence for selected rules and explicit unknowns. An offline threshold report does not authorize checkout or establish a current merchant obligation.
5. Approve commercial and privacy terms before provider enrollment or sharing live data. Select desired collection/filing responsibilities, whether a qualifying delivery fee is absorbed or passed on, approved price/coupon/freight policy, and separate accounting for owner distributions and promotions. Obtain a current read-only production plugin/configuration inventory and coordinate restored environment ownership before activation.

No production order, charge, Tax/SUTS registration, ERP configuration, fulfillment action or carrier purchasing was operated for this increment.

## Pre-payment candidate acceptance

The dependent increment keeps the existing financial retry release independent.
Working scope is approved USD profiles, a known Colorado pickup origin, state
no-obligation decisions with local coverage, and reviewed zero-consideration
transactions. The protected resolver and checkout paths can run independently
from payment and carrier services. Pre-payment proof is active only when
explicitly configured. No production credential use, checkout setting change,
real order activity, registration or carrier authorization occurred.

The Python synthetic cases exercise exact proof and policy binding, changed
cart/destination, expired proof, provider unavailability, out-of-scope requests,
a previously unseen reviewed no-collection address, seller-funded zero
consideration, Colorado-style pickup and explicitly covered optional freight.
The $8.55 profile is synthetic and does not establish Greeley policy.
The hosted native Woo fixture exercises native tax calculation, rejection on a
synthetic verifier outage, and proof persistence through the classic hook.
Browser checkout, real merchant capture, independently reviewed Greeley
checkout, authenticated GIS and buyer-to-fulfillment acceptance are separate
and remain pending.

Operator prerequisites are the installed Woo configuration audit with pickup
coverage, a privately published policy and mapped catalog, a validated
verifier and ingress, approved/verified GIS terms and API methods if the
cohort needs exact addresses, and current reviewed business history and nexus
facts. The service supports an aggregate ceiling as a historical evidence
path when a dated reconciled upper bound disproves all required triggers.
No actual merchant upper bound or no-collection policy was approved.

## Official Colorado GIS adapter

`test_commerce_co_ttr.py` verifies the fixed host and method, outbound
classification, current-day limit, matching address and unit, the existing
signed profile contract, private file permissions, API failure handling, and
precise arithmetic excluding exempt rates. Synthetic malformed responses,
unknown taxability, echo mismatch and unsupported routes fail closed. The
official reference was inspected privately. No merchant GIS credential was
configured for this acceptance and no authenticated provider response or
municipal rate was asserted. Run the three public classification-166 probes
in the [operating guide](../../operations/commerce.md) before an isolated Woo
checkout using live GIS. A profile requires separate freight and fee review.

## Dynamic Colorado calculation

Authenticated public civic results supplied by the operator for
2026-12-13, as percentages for classes 1, 623 and 235, were Greeley
7.01/3.46/7.01, Boulder 9.195/3.86/9.195 and Johnstown
6.40/3.50/6.40. A read-only Greeley 623 probe in the development
session independently returned 3.46% with municipal type Grocery.
Class 166 returned geography without classification, so it supplies
no freight determination.

The deterministic fixtures cover mixed city Sales and Grocery, separate
Boulder county/city/district rates, native rate rollover rejection and
signed replay into reviewed ERP liabilities without GIS network use.
The native CI fixture exercises Woo cart calculations, classic order
tax rows and the Store API cart response. Actual checkout and passage
through Product Fulfillment still require isolated end-to-end acceptance.

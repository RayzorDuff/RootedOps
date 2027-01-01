# Acceptance records

Acceptance establishes specific assertions for a recorded source, data set and environment. A successful capture is different from independent restoration, and restored data checks are different from authenticated application/provider acceptance.

The accepted baseline includes independent isolated Test3 recovery and the supervised production backup/release adoption recorded in the existing source records. These results are not repeated by this documentation project. The first unattended integrated timer-fencing run is routine monitoring, not a reopened development gate.

Start with the archived [merge/readiness record](../archive/source/doc/test3-merge-readiness-2026-11-30.md), [continuation record](../archive/source/doc/test3-continuation-2026-11-30.md) and [coordinated release records](../../../releases/archive/coordinated/2026.12/REVIEW.md). Their statements are scoped to their original checkpoint; the later [backup disposition](https://github.com/RayzorDuff/RootedOps/issues/160#issuecomment-7391668261) supersedes earlier recurring-adoption gates.

The [Ecwid retirement readiness review](ecwid-retirement-readiness.md) records the commerce evidence baseline, open gates and shutdown procedure.

Preserve remaining functional limits: complete commerce/payment/settlement/refund/reconciliation, delivery/carrier, optional document storage, QR continuity, broader routing and application-specific security matrices are not implied by infrastructure health. Keep original private logs/records out of Git; sanitized acceptance should link exact source identities and limitations.

See the [commerce runtime observation](commerce-runtime.md) for installed evidence and pending checks.
Additional focused acceptance records:

- [Identity and access](identity-access-gates.md) separates isolated board-session evidence from identity-provider and private-data gates.
- [Administrator orders and cash](administrator-and-cash-orders.md) lists isolated evidence and what still needs an operator.
- [Payment processor qualification and in-person sales](payment-processor-qualification.md) audits replaceable processors, card at delivery, market sales and Clover retirement, and lists the phases and open decisions.
- [Commerce tax hardening](commerce-tax-hardening.md) covers the installation baseline, finance retry checks and outstanding checkout gates.
- [Inventory & Commerce Mapping acceptance (Assignment A)](inventory-commerce-mapping.md)
- [Recurring Commercial Catalog Publication acceptance & capacity benchmarks (Work Package B)](recurring-catalog-publication.md)
- [ERPNext image recovery and platform upgrade](erpnext-platform-recovery.md) separates isolated evidence from the host and operator gates (#369).

- [MailFlow custom images](mailflow-images.md) records native build, upgrade and recovery evidence.

- [OrgWorks](orgworks.md) records native browser, credential and recovery acceptance.
- [Commerce reboot acceptance](commerce-reboot.md) covers reboots, pauses, interrupted upgrades, restores and copied hosts on a disposable machine.
- [Omnigent manual task recovery](omnigent-manual-task-recovery.md) separates the observed cross-account recovery from synthetic coverage.
- [Omnigent ChatGPT migration and shared context retrieval](omnigent-chatgpt-migration.md) records isolated synthetic `v0.24.0` API acceptance, backup/restore verification, multi-scale search benchmarks, seven-scenario retrieval qualification, and explicit real-vs-mock component coverage (#208).

See the [coordinated release rehearsal](commerce-release.md) for prerequisites and rollback.

The [Omnigent repeatable rollout record](omnigent-repeatable-rollout.md) lists the Test3 evidence for the plan/apply/verify/rollback script and what it does not establish.

The [free-worker activation record](omnigent-free-worker-activation.md) lists live public-catalog observations and the exact blockers per free provider.

The [launch authorization record](omnigent-launch-authorization.md) scopes what the Omnigent execution-boundary acceptance did and did not establish.

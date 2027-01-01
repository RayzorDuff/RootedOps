# Integration architecture — normative platform contract

Status: effective on main, 2026-12-19. Owner: RootedOps. Remediation: [#293](https://github.com/RayzorDuff/RootedOps/issues/293).

Applies to RootedOps, OrgWorks, MushroomProcess, SignatureGate and their UI/integration components. New work and material changes MUST follow this contract immediately. Existing deployed deviations are candidates for evidence-based remediation, not authorization to rewrite or disable them. Preserve existing domain, commerce, identity and recovery contracts.

## Boundaries and authority

An external system is any independent application/service, even when co-located on the same host or Docker network. WordPress/WooCommerce, ERPNext, Documenso, GiveButter, Clover, USPS, MailFlow, Authentik and other applications are external to an operational application. Another application's database is not an internal datasource. Deployment location is not an architectural boundary.

Appsmith owns operator presentation and authenticated actions. Prepared, least-privilege access to the owning PostgreSQL database is appropriate for internal reads and guarded domain transactions. External actions route through authenticated n8n workflows by default, not browser JavaScript, direct external datasource credentials or host shell calls. Enforce individual actor and organization/record authorization server-side; never trust client-supplied identity alone.

PostgreSQL/application domain services own durable state and atomic business invariants. ERPNext owns commercial catalog/content/prices and accounting; MushroomProcess owns production lineage, physical inventory and reservations; SignatureGate owns participant, agreement and contribution operational records; Woo is a channel projection and order source, not the inventory or accounting authority. Preserve provider-neutral identifiers and existing RootedOps ERP service/idempotency contracts (#1/#2). OrgWorks owns its provisioning lifecycle ledger; Authentik remains identity authority.

## Execution placement

| Responsibility | Default |
| --- | --- |
| Cross-application business orchestration, external API calls, business schedules, webhook routing, notifications | n8n |
| Atomic internal transactions, validation, domain calculations and native application hooks | Owning application or PostgreSQL |
| Hardware printing, infrastructure deployment/backup/recovery, host management | Local specialized service or timer |
| Restricted purchasing/financial execution, long-running or resource-intensive work | Narrow specialized worker only when justified |

n8n is the default orchestration plane, not the sole runtime or business database. Reuse tested Python/PHP/SQL/JavaScript domain code behind narrow authenticated APIs. Native webhook receivers may validate signatures and durably accept events when required; orchestration proceeds via n8n by default. Native application background jobs remain appropriate for internal responsibilities. Do not introduce a standalone polling loop, service, timer, duplicate workflow engine or direct cross-system adapter as the default for business integration. Do not use unrestricted shell/SSH or Docker socket access from n8n as a substitute for a narrow interface.

## Portability and security

Use documented versioned API contracts, configurable endpoints, TLS, authenticated service identities and least-privilege scopes. Do not depend on localhost, container names, shared filesystems or direct cross-application database writes as application contracts. Prove that Woo/WordPress and ERPNext can be independently hosted without rewriting orchestration. Explicitly document any existing co-location dependency and its remediation or exception. RootedOps owns shared deployment/recovery; application repositories own their workflows and domain schemas.

Keep provider credentials out of Appsmith/browser, Git, logs and business receipts. Verify installed n8n edition's credential/editor isolation; use restricted instances or workers when required. Never broaden purchasing, accounting or identity privileges to make orchestration convenient. Preserve signature verification, replay protection, actor attribution, organization isolation and explicit approvals.

## Durable execution contract

Persist approved intent, stable source/idempotency keys, correlation IDs, step state, attempts, leases/fencing where required, external identifiers, sanitized receipts and actionable errors in the owning durable ledger. n8n execution history is diagnostic, not authoritative business state. Acknowledge inbound events only after durable acceptance where required. Handle duplicates, out-of-order events, concurrency, partial success and ambiguous remote outcomes; reconcile remote state before retrying a non-idempotent action. Never fabricate payment or fulfillment evidence. Retain immutable accounting/carrier receipts and existing authorization/quote expiry checks.

A workflow may invoke restricted workers asynchronously through authenticated APIs or a documented durable queue; surface correlation and outcome in n8n and operator UI. Avoid duplicate schedulers/writers. Define timeout, bounded retries/backoff, manual review, safe resume and cancellation semantics. No blind retry of irreversible operations.

## Operator experience and source control

Routine business failures MUST be remotely diagnosable without SSH: expose workflow execution, correlation ID, failed step, sanitized error, durable status and permitted resume/reconcile action. For worker exceptions expose equivalent correlated status through n8n or an approved operator interface; host logs remain supplemental. Configure execution retention/redaction appropriate to personal and financial data; do not retain secrets or sensitive payloads merely for visibility.

Version workflow exports, supporting code, schemas, tests and deployment/import procedures in the owning repository. Preserve workflow IDs, credential bindings, activation state and private configuration conventions. No untracked production-only workflow edits: reconcile emergency edits back to source through reviewed procedures. Document triggers, contracts, ownership and operational diagnostics.

## Exceptions and review gate

Before introducing or materially expanding a non-n8n cross-application orchestration path, document why n8n plus a narrow helper cannot satisfy the requirement, alternatives, security/performance/reliability evidence, owner, interface, deployment/recovery, remote diagnostic path, tests, and review/retirement trigger. Obtain explicit operator approval before implementation; record the decision in maintained engineering decisions and the integration inventory. Existing services are not automatically approved exceptions. Hardware/infrastructure and internal domain execution are normal placements, not blanket permission for external orchestration.

Every integration PR identifies execution placement, authority, external interfaces, durable state, operator diagnostics, recovery and any approved exception. If a requirement conflicts with this contract, stop that portion and seek a decision rather than silently adding a daemon. No automatic migration or production action is authorized by this document.

## Reference pattern: product publication

Appsmith submits approved MP draft intent; MP validates and persists a durable request; n8n orchestrates authenticated ERP commercial item resolution/upsert and Woo channel publication, then records verified mappings and outcome through owning APIs. Preserve existing approval, identity and inventory controls. If Woo fails after ERP succeeds, reconcile and resume without duplicate ERP items. Do not activate an incomplete or unverified mapping. Existing implementation must be inspected before selecting migration steps.

## Verification and recovery

Test synthetic success, duplicate/concurrent/out-of-order events, partial/ambiguous failure, outage/restart, authorization denial, safe resume and independent host endpoints. Validate operator diagnosis and correlation. Restore workflows, encrypted credentials/keys, durable queues and specialized workers using existing recovery contracts; restored test environments must not send live mail, purchase postage, charge payments, post accounting or mutate production inventory. Backups and bare-metal recovery must not require a functioning n8n instance.

Migrate incrementally under #293: inventory actual source and runtime, classify each integration, approve disposition, test isolated replacement, fence/drain old writers, preserve pending state and rollback, activate exactly one writer, retire obsolete services only after acceptance. Do not disrupt active commerce acceptance or replay real completed orders. No production deployment, activation, migration or live external action without separate operator authorization.

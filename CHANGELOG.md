# Changelog

This changelog summarizes meaningful RootedOps milestones. Complete historical entries, including incremental development phases and their original wording, are preserved in the [indexed changelog source record](docs/engineering/archive/source/doc/CHANGELOG.md). [Release records](releases/README.md) retain exact versions and provenance.

## [Unreleased]

- Prepare clean bare-metal Test3 reinstallation and recovery lifecycle hardening (#239, #148, #166, #175, #212):
  - Declare a shared named `erpnext_assets` volume across ERPNext services (`:ro` on `erpnext-frontend`), symlink both `rootedops_payroll` and `rootedops_commerce` public assets in `erpnext-configurator` and `docker/erpnext-bootstrap.sh`, verify all six required ERPNext apps in `docker/erpnext-custom.Dockerfile` and `docker/erpnext-bootstrap.sh`, and run `erpnext-bootstrap` with `--no-deps` in `scripts/host_recovery.py`.
  - Harden credential-free clean installs in `scripts/host_recovery.py` and `linode_bootstrap.sh`: support explicit `--hostname-suffix`, prevent generated fake tokens for external commerce/USPS/Omnigent/rclone keys, disable external sync toggles by default, switch Rooted Psyche Board mounts in `docker/docker-compose.wordpress.yml` to `create_host_path: false` with isolated read-only test fixtures (#148), refuse empty-install `start` on restored targets, and record mode-0600 `startup-failure.json` diagnostics on startup failure.
  - Align `scripts/recovery_acceptance.py` with `recovery_bundle.LIVE_DATABASES` (covering optional `omnigent-postgres`) and extend `backup/commerce-timer-fence.sh` to fence `dank-usps-label@production.timer` when installed.
  - Add deterministic recovery-side artifact ownership, allocated-vs-apparent disk accounting, and hash-approved guarded cleanup tooling (`scripts/recovery_artifact_cleanup.py`) alongside the operator-ready clean Test3 rebuild runbook (`docs/operations/test3-clean-rebuild.md`).

- Run MushroomProcess catalog requests automatically so operators manage products without terminal steps (RootedOps #297, MushroomProcess #145, migration 099). Two inactive-by-default n8n workflows schedule two socket-activated host endpoints (`scripts/commerce_catalog_endpoint.py`), with no daemon or host timer. The first executes creation, link verification, reviewed publication, editorial checks and visibility changes (with recovery and bounded reconciliation). The second refreshes ERPNext Item Groups on request and every 12 hours using a read-only ERPNext key. Each endpoint requires its own bearer token and a volatile authorization bound to the digest of its reviewed role projection, so restores, reboots and credential changes leave processing disabled until an administrator authorizes it. Each run records a heartbeat and correlation ID in MushroomProcess. The deploy helper installs the units, projects the `catalog-requests` and `catalog-metadata` roles, binds the sockets to a private bridge address and preserves matching authorizations during in-place upgrades. The backup fence stops the sockets and drains running requests. `scripts/install_n8n_workflows.py` imports the workflows with fixed IDs. See the [catalog request execution decision](docs/engineering/decisions/catalog-request-execution.md).

- Fix saving Commercial Product Content with formatted or empty descriptions ("This Item's description is managed by Commercial Product Content") (MushroomProcess #145). ERPNext stores a cleaned copy of the Item description (or the item name when empty), so the Item guard, the content projection and the Item dialog now compare in that stored form; direct Item description edits are still refused. The Item dialog can set the ERPNext publication status, which never publishes WooCommerce. The catalog request worker executes MushroomProcess 098 publication requests: after checking that ERPNext content is Published and its Item Price matches WooCommerce, it writes only the canonical title, descriptions, SEO metadata, status and declared visibility and verifies by readback that price, tax, stock and images are unchanged. Read-only editorial checks are also supported. The commerce guide lists where each product field is edited and where SEO appears.

- Record ERPNext leaf Item Groups for MushroomProcess's new-product form with `scripts/commerce_catalog_requests.py --refresh-item-groups` (MushroomProcess #145, migration 097). The read-only ERPNext query is recorded as a MushroomProcess snapshot so Appsmith never holds ERP credentials; empty, malformed or possibly truncated lists are refused. The commerce guide explains how never-linked mappings stuck in `disable_pending` are cleared through MushroomProcess's reviewed action while the `legacy_24` guard stays fail closed, and the worker is tested never to claim remote shutdowns.

- Separate staged and active Omnigent picker agent definitions, and make withdrawal reliable. The active directory supplies the seeded agents and the packaged-agent roster through an optional Compose `env_file`, so withdrawn agents stay hidden while their conversations keep them. The roster is never empty. Rollback restores a backup. `check-session` reads private host IDs through the routing loader (`--hosts-file`) and is documented as a supervised operator check, not a browser safeguard. The initial picker set is Claude Code plus free OpenCode agents with a recorded acceptance of their pinned model. Add a production rollout procedure in place of the separate test3 deployment.

- Add staged manual recovery for interrupted native tasks that orchestration never registered (`scripts/ai_manual_task_recovery.py`). It covers source-account inspection and checkpointing with reviewed untracked files and sanitized session artifacts, authorized fast-forward publication to an independent recovery branch, and resumable destination provisioning under an authorized different account. An integrity-checked receipt carries state between stages, and placeholder arguments are refused before anything is written.

- Add a credential-free catalog and idempotent OpenCode configuration manager for free inference providers (Gemini Developer API, Groq, OpenRouter, Cloudflare Workers AI, NVIDIA API catalog), disabled by default, with zero-cost model allowlists that fail closed, separately reported authentication, availability, quota, model qualification and privacy authorization, and API inference records in the worker inventory. Add a managed, sandboxed Antigravity settings tool that refuses bypass modes and reports per-session approval drift.

- Add a manually run catalog request worker (`scripts/commerce_catalog_requests.py`) for MushroomProcess `096` creation and link-verification requests. ERPNext comes first and WooCommerce drafts are created only once. Identities are read back and verified, interrupted or lost responses are reconciled by SKU and source key without duplicates, and failures are reported with explicit outcomes.

- Carry MushroomProcess catalog visibility into reviewed Woo draft creation, add a confirmed worker that applies and reads back only `catalog_visibility`, and report visibility observed by stock publication without affecting the stock receipt.

- Add a read-only native AI worker identity and quota inventory diagnostic with private runtime observations and explicit unknown quota handling.

- Add dry-run Omnigent worker recommendation: operator-attested inventory ingestion, shared quota pools, explainable eligibility and rejection reasons, provider entitlement, repository and privacy boundaries, configurable premium reserve, provisional ratings, approved bounded probes for unknown allowance, structured context-limit versus allowance failure classification and an Omnigent session/workspace routing contract, without dispatch. Sponsorship is retained as metadata; sponsor-based routing is deferred.

- Add durable Omnigent task orchestration: provider-independent task records and lifecycle in a transactional SQLite store, shared-quota reservations with expiry and conflict refusal, task (not conversation) handoff that requires verified preservation of unpublished work and resolved external effects, duplicate-dispatch prevention, restart reconciliation, an Omnigent v0.24.0 launch-request adapter with discovered harness capabilities and the #212 workspace and checkpoint receipt contract. Session dispatch remains disabled.

- Support an optional operator-issued key for private quota-domain identifiers in the native worker inventory, with labelled schemes so shared pools stay correlated during migration.

- Expose RootedOps workers in Omnigent's native browser picker (#216, #195): reviewed pinned agents (harness and exact model) rendered for `OMNIGENT_BUILTIN_AGENT_DIRS` only from fresh account-bound readiness evidence, with idempotent rendering, backup, verification and rollback, an inert Compose default, and a pre-prompt session check for host, account and model. OpenCode provider keys use account-local `{file:}` references with explicit activation and zero-cost default models; enablement now honors saved credentials and the Dell `local-only` placeholder is accepted. API provider inventory reports usage without inventing allowance, and an account-local guard refuses `--dangerously-skip-permissions` for Antigravity. Dispatch remains supervised.

- Integrate Omnigent orchestration Phase 3 (#216): a GET-only, allowlisted Omnigent discovery and reconciliation client using an operator-issued device-grant token; worker-side task workspace provisioning at the exact published SHA with automatic base clones, checkpoint resumption, identity and authorization checks, per-account locking and scratch workspaces; per-harness verification of the pinned model before a one-time task prompt release; deterministic submission classification; a shared Dell inference resource with a read-only availability probe (#286). Session dispatch remains disabled.

- Add interrupted-task recovery for Omnigent workers: read-only workspace inventory and dry-run planning, quiescence checks, non-destructive restricted and Git snapshots of committed, staged, unstaged and untracked work, fast-forward-only publication with a verified checkpoint receipt, uncertain-effect recording, idempotent single-flight recovery, routing-aware replacement preparation that prefers free resources, a structured continuation handoff and authorized replacement provisioning at the recovered commit. Dispatch remains disabled.

- Add Dell inference qualification tooling (#286): a read-only Windows hardware and offload diagnostic, a busy-aware performance benchmark comparing cold and warm native Ollama, OpenAI-compatible and harness execution across context sizes with truncation, reasoning and tool-call checks, and a synthetic coding qualification suite whose evidence proposes, but never applies, routing qualifications. The Dell stays ineligible for coding.

- Add deterministic, provider-independent AI workspace inventory, idempotent base-repository and worktree provisioning, legacy adoption, reviewed cleanup planning, guarded execution and receipts without enabling unattended deletion.

- Require fresh per-order Clover and acquirer clearance for reviewed Woo completion. Add read-only comparison of MushroomProcess shipment coverage and ERPNext Sales Order status.

- Validate quoted commerce database settings and authorized service state before upgrades. Drain admission and USPS workers and preserve paused schedules.

- Resolve the configured restricted postage accounting login from the private dotenv and pass it to the deployment grant SQL; reject administrative or owning grantees before applying grants.

- Require delivery or collection receipts for Woo completion, resolve preparation wording from assignments and provide opt-in completion with single-order recovery. Reconciliation checks the Woo receipt digest against the original local claim.

- Verify native Blocks pickup against the reviewed origin before payment, reload generated checkout catalog generations, and expose an actionable ERP financial review for checkouts above the approved automatic admission ceiling.
- Run Release B commerce services from their production Git checkouts under the dedicated service account. Document staged ordinary admission and verified local ERP HTTPS transport.
- Add guided operator admission decisions and automatic exception resumption for recognized recurring business exceptions (owner gifts, approved promotional distributions, and reviewed discretionary shipping exceptions): extend `inbox.sql` and `Inbox` with durable, concurrency-safe `commerce_operator_decisions` persistence and automatic stale-decision superseding; extend `operator_admission.py` with typed actionable blockers, redacted monetary summaries, five operational states, server-side delegated actor authorization (`POST /operator/admission/<order-id>/decision`), and optional separate `COMMERCE_ORDER_DECISION_TOKEN`; and integrate HMAC-signed guided decision verification in `production_order.py` and ERPNext `rootedops_commerce` while preserving historical `gift_only` workflows, zero fabricated Payment Entries, and hard-stop guards against payment/tax/refund/inventory overrides.
- Complete WooCommerce-native customer shipment notification readiness (`#255`), postage accounting production alignment, and USPS tracking service units:
  - Replace direct RootedOps SMTP delivery with authenticated server-side WooCommerce fulfillment event synchronization (`POST`/`GET /wp-json/rootedops/v1/orders/{id}/fulfillment-events`) in `integrations/commerce/shipment_notifications.py` and native WooCommerce `WC_Email` milestone classes (`WC_Email_RootedOps_Order_Preparing`, `WC_Email_RootedOps_Shipment_Ready`, `WC_Email_RootedOps_Carrier_Handover`, `WC_Email_RootedOps_Shipment_Delivered`) in `wordpress/dank-mu-plugins/rootedops-fulfillment.php`, reusing WooCommerce's existing templates, branding, customer identity, and WordPress mailer while keeping normal WooCommerce order emails intact. Enforce dual-side historical order-creation and event cutoffs, durable idempotency, ambiguous-response reconciliation, per-box contents, partial shipment notices, clickable official carrier tracking URLs, and opt-in delivery notifications; retire obsolete `COMMERCE_NOTIFICATIONS_SMTP_*` / `COMMERCE_NOTIFICATIONS_FROM` configuration from `config/commerce-notifications.example.json`, `scripts/commerce_order_worker_env.py`, and `.env.example`.
  - Correct production postage reconciliation database identity to `mushroomprocess_bridge` (`config/systemd/rootedops-postage-reconciliation.service`), extend `config/commerce-postage-grants.sql` with `last_error` and `created_at` on `mp_shipping_boxes`, classify ERP 4xx policy rejections as `accounting_review_required` with bounded retry caps (`integrations/commerce/postage_reconciliation.py`), and update `config/commerce-postage.example.json` for `Postage & Shipping Expense - DML` and `USPS Postage Clearing - DML`.
  - Add independent canonical-checkout `config/systemd/dank-usps-tracking@.{service,timer}` units fenced by `backup/commerce-timer-fence.sh`, complete `scripts/deploy_commerce_release_b.py` interruption/rollback coverage for postage and notifications, and document tracking/pickup/notification/postage env vars in `.env.example` and projection scripts.
- Harden and consolidate Commerce Release B for permanent production operation (`#256`, incorporating `#258`): extend the durable customer email and WooCommerce fulfillment milestone lifecycle across all six milestones (`order_received`, `preparing`, `packaged`, `ready_for_pickup`/`ready_for_shipment`, `carrier_handover`, `delivered`) with SMTP dispatch, strict historical shipment cutoffs, and Mailpit verification; add automated batch postage accounting reconciliation (`rootedops-postage-reconciliation.timer`) with explicit ordinary commercial vs. Equity `owner_distribution` treatment; fix reviewed merchandise discount line preservation for free-merchandise/paid-shipping orders (Case B); harden `commerce_restore.py` restore fencing for permanent production shipping policies; and add hardened volatile-authorized systemd units and consolidated operator deployment/acceptance runbook.
- Add repeatable Commerce Release B deployment, legacy config migration, readiness verification, gated activation/rollback, private participant TLS/recovery, and prior readiness revocation on failed observation.
- Stage reviewed catalog policies in four private runtime adapters, restrict Woo draft tax writes and check live observations before committing readiness.

- Add a fenced catalog reconciliation client with durable attempts and verified policy publication checks.

- Record immutable ERP Item tax and geographic eligibility reviews and compile approved tax classifications for reviewed Woo catalog mappings.

- Calculate native WooCommerce Colorado merchandise tax from current official GIS evidence and reviewed jurisdiction and liability mappings.

- Add an opt-in official Colorado GIS adapter and a private classification probe for reviewed checkout jurisdiction profiles.

- Add opt-in pre-payment tax proof verification for reviewed Woo checkout cohorts, including pickup, zero-consideration, and no-collection pathways.
- Accept independently reviewed economic-nexus ceilings where the full threshold can be ruled out without customer-level destinations.
- Retry transient routine financial failures from durable receipts with bounded backoff and sanitize commerce ERP RPC failure diagnostics.
- Add offline economic-nexus monitoring for reviewed, cross-channel snapshots and record Colorado and provider evidence gaps.
- Document standalone private admission status deployment and verification and Appsmith datasource recovery.
- Add an opt-in, gift-only routine admission scope for reviewed zero-balance owner distributions.
- Persist successful WooCommerce and ERP dispatch acknowledgments in PostgreSQL so acknowledged targets are skipped on retry.
- Require reviewed freight classification, verify versioned checkout tax allocations, and support signed full-address jurisdiction evidence from a configured Woo resolver.
- Verify the checked-out MushroomProcess dependency in native commerce CI and record the source revision on standalone ERPNext candidate images.
- Expose scoped admission stage and safe retry eligibility and verify additional Ecwid archive populations against protected count evidence.
- Report order admission prerequisites from durable receipts and provide reviewed, additive ERP Item tax class reconciliation.
- Preserve reviewed Woo merchandise prices and discounts in native ERP calculation. Check draft pricing before reserving stock and support recovery of a named ERP target after a verified MP receipt.
- Document channel ownership and add an offline ERPNext-to-WooCommerce editorial comparison for reviewed backfill and drift triage.
- Hold unverified delivered balances and rehearse invoice-linked historical credit drafts.
- Prepare historical order accounting reviews and isolated drafts, and exclude historical markers from live intake.
- Rehearse exact Clover deposit reversals as separate drafts on isolated ERP sites.
- Require the MushroomProcess ERP dispatch target before projecting a production shipment.
- Add recurring authoritative ERPNext-to-WooCommerce commercial catalog publication (`rootedops_commerce 0.3.12`, MushroomProcess #86): paginated ERP catalog export, digest-locked reviewed ERP backfill, explicit field-level `Commerce Channel Override` extensions (`seo_title`, `seo_description`, `price_override`), provider-neutral `catalog_publication.py` with WooCommerce batching, `context=edit` readback verification, durable SQLite receipt ledger with crash-restart recovery, protected-field guards (imagery, stock, status, tax), 25/100/500 capacity benchmark CLI, and a sanitized acceptance record.
- Add reviewed dynamic Inventory & Commerce Mapping lifecycle (`rootedops_commerce 0.3.11`, #222): ERPNext catalog search and idempotent canonical `Item`/`Commercial Product Content`/`Item Price`/`Commerce Channel Mapping` creation, read-only editorial drift detection, dynamic reviewed stock publication (`catalog_mode=dynamic_reviewed`) with 24-product cohort bootstrap and safe zero-stock disablement, and consistent order admission mappings.
- Add Google Shopping and Meta Commerce feed generation and Ecwid migration tooling (`#155`): `integrations/commerce/channel_feeds.py` and `scripts/commerce_channel_feeds.py` produce validated Google Merchant Center RSS 2.0 XML (`g:` namespace) and Meta Commerce Manager CSV feeds from ERPNext authoritative commercial data, MushroomProcess-derived availability, WordPress public media, and reviewed offer/retailer ID crosswalks with Pixel/CAPI `content_ids` alignment checks, legacy Ecwid feed parity diffing, and a consolidated operator asset inventory & anti-conflict cutover plan.
- Add an opt-in MushroomProcess USPS worker timer with volatile authorization and a restricted private dotenv projection.
- Add signed, idempotent draft-only ERPNext journals for actual postage and confirmed refunds reconciled with MushroomProcess migration 072 immutable carrier provenance (`production`/`manual_actual` only; TEM and unknown provenance rejected; automated submission disabled), plus a read-only USPS credential-presence inventory.
- Repair Plaid production synchronization (`rootedops_payroll 0.4.11`, #218 / #7): replace verification-only profile sync with a shared, protected, profile-aware importer for manual and scheduled sync across all connection profiles; stop ERPNext's unprotected native `automatic_synchronization` job on migration and guard background jobs via `before_job` without modifying upstream ERPNext files; validate Item health, membership, and canonical non-duplicate active Bank Accounts at execution time; reuse `plaid_history_matching.py` and `RootedOps Integration Event` for multiplicity-aware overlap protection, durable relink aliases, and review exceptions; handle pending/modified/removed transactions explicitly while preserving reconciled Bank Transactions; serialize concurrent imports with MariaDB locks and advance encrypted Item cursors only after atomic commit.
- Accept reviewed WooCommerce discount allocations and link separately verified zero-balance accounting evidence for ordinary fulfillment.
- Add reviewed Clover funding and processing fee reconciliation into draft ERPNext settlement journals. Live merchant evidence remains required.
- Add opt-in Omnigent v0.24.0 production Compose integration (`omnigent` profile) with Authentik OIDC, registry-verified immutable image digests, fail-closed configuration validation, NGINX WebSocket vhosts, pinned native host registration helper, platform-independent AI resource capability registry, and optional backup/TestN-isolated recovery hooks.

## [1.7.0] - 2026-12-03

- Replace mixed product/setup/history documentation with the approved product introduction, evaluation tutorial, administrator-led installation, current operations and maintained technical/developer references.
- Move the canonical changelog to the repository root, preserve full historical contents/Unreleased text in the source archive and update release tooling and consolidated historical lookup.
- Archive v1.4.1–v1.4.9 without changing their bytes, extending the indexed development-release archive to 44 directories; preserve detailed engineering context and published identities.

- Remove retired doc/ and ERPNext handoff placeholders, relocate machine inputs atomically and archive the unchanged 2026.12 preparation packet. Separate immutable historical coordination checks from future candidate validation.

## [1.6.0] - 2026-12-03

- Consolidate reproducible deployment and verified managed WordPress plugin configuration.
- Add complete recovery inventories, exact image/platform recovery and persistent isolated orchestration with independent data/application checks.
- Support global and dependency-group backups, inventory drift rejection, remote verification and commerce timer fencing.
- Preserve ERPNext integration, payroll/banking, identity and application ownership boundaries with their accepted functional scope.
- Establish deliberate milestone releases and indexed historical phase records. Coordinated compatibility: MushroomProcess 1.3.0, SignatureGate 1.3.0 and SignatureGate-Appsmith 1.3.0.

## [1.4.0] - 2026-09-24

- Provide employee-specific full-net-pay settlement drafts and traceable payment attempts while preserving payroll accrual, withholding reserves and tax-remittance boundaries.
- Block active duplicate payments, retain cancelled history and preserve historical consolidated-payment conflicts.

## [1.3.0] - 2026-09-24

- Resolve payroll payment lifecycle status from Salary Slip-linked accounting records and support reviewed replacement attempts after cancellation.

Earlier focused releases and exact historical changes remain in the preserved changelog and versioned release records. Historical phase entries describe their original scope; they do not imply later production/provider acceptance.

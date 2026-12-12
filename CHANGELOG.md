# Changelog

This changelog summarizes meaningful RootedOps milestones. Complete historical entries, including incremental development phases and their original wording, are preserved in the [indexed changelog source record](docs/engineering/archive/source/doc/CHANGELOG.md). [Release records](releases/README.md) retain exact versions and provenance.

## [Unreleased]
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

- Route local Ollama inference through a parent-held loopback gateway that verifies the exact local model and cloud-disabled state before dispatch.

- Add a read-only GitHub PR and CI monitor that gates on an explicit required-check policy and exact head revision.

- Harden Mac AI installation, scoped hosted execution, zero-price gateway budgets, private reports and continuation; add native security probes and Linux/macOS regression CI. Block subscription dispatch until identity/credential boundaries are qualified.

- Add a macOS OpenCode handoff for stdin-driven local Ollama inference, with fail-closed provider checks and private execution receipts.
- Add the provider-neutral `mac-ai-handoff` foundation (`scripts/mac_ai/`, `scripts/mac_ai_handoff.sh`) with versioned task, receipt, lifecycle, eligibility, and continuation contracts, explicit provider selection, read-only `status`/`doctor` interfaces, and Ollama adapter integration.
- Add the native Google Antigravity CLI (`agy` 1.5.24) execution adapter (`scripts/mac_ai/antigravity.py`) with `--sandbox`, `--effort`, `--model`, `stream-json` event/tool/usage parsing, `agy usage` quota and reset timestamp discovery, Rooted Psyche beneficiary enforcement, and continuation metadata; remove discontinued Jules from active provider selection and documentation.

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

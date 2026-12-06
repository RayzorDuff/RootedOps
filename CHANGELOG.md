# Changelog

This changelog summarizes meaningful RootedOps milestones. Complete historical entries, including incremental development phases and their original wording, are preserved in the [indexed changelog source record](docs/engineering/archive/source/doc/CHANGELOG.md). [Release records](releases/README.md) retain exact versions and provenance.

## [Unreleased]

- Route local Ollama inference through a parent-held loopback gateway that verifies the exact local model and cloud-disabled state before dispatch.

- Qualify ripgrep's exact Mach-O runtime dependencies before granting literal sandbox read access; add native nested glob, search, and read probes plus explicit tool-runtime doctor readiness.

- Route hosted read-only text analysis directly through the parent-held bounded inference gateway, avoiding OpenCode startup and tool schemas when no tools are authorized; preserve separate sandboxed qualification for shell and workspace-write execution.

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

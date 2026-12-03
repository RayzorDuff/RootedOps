# Documentation reconciliation record

This is engineering history, not an operating guide. Current tasks start at [docs/README.md](../../README.md).

## Scope and disposition

The RootedOps editorial pilot was approved before continuation. Its product-first README and task-oriented style now govern the completed RootedOps-only reconciliation. VERSION remains 1.6.0. No production configuration, runtime behavior, database migration, published tag or GitHub Release body was changed. Related documentation-only reference fixes are proposed separately in the owning repositories, linked below.

The baseline inventory covers 263 tracked documentation/reference files. Each prose source was read for section/command/reference content before disposition; complete originals are retained in the indexed source snapshot. The final map records retained machine contracts, consolidated current instructions, removed obsolete active paths, atomic machine-input relocations and release archival. Proposed destinations from the pilot are historical planning, not additional authoritative manuals.

Current human-facing entry points are README, GETTING_STARTED, INSTALL, CHANGELOG, CONTRIBUTING, AGENTS and the configuration/operations/upgrade/troubleshooting/architecture/specification/development pages under `docs/`. Six operating topics and maintained engineering contracts support those entry points without exposing a chronology as navigation.

## Preservation

- [Source index](../archive/source-index.json) preserves 121 complete pre-reconciliation Markdown sources plus the machine-readable ERP handoff, original paths, Git identities, section names and byte hashes. Old task paths are removed; the consolidated archive lookup routes readers to maintained guides and exact originals. Source records are explicitly non-authoritative.
- The full pre-reconciliation changelog, including Unreleased text, is retained byte-for-byte. Root CHANGELOG summarizes meaningful milestones and retains the Unreleased changes; preparer/validator/workflow consumers use its new path.
- Nine v1.4.1–v1.4.9 directories join the existing 35-directory 1.5.x archive. All **44** records retain bytes, hashes, original paths and source revisions. v1.4.0/earlier focused records and v1.5.45 rollback metadata remain in place.
- Published tags, assets, compatibility manifests and historical release-source notes remain unchanged. The final proposed v1.6.0 announcement is a separate body awaiting review.
- Five remaining machine inputs/illustrations moved byte-for-byte to deliberate locations: config/deployment, tests/fixtures/commerce, docs/engineering/examples and docs/images. All actual consumers were updated together; legitimate code-adjacent references remain.
- The six-file coordinated packet is preserved under releases/archive/coordinated/2026.12 with original paths, revisions, lengths and hashes. Its manifest matches the published compatibility receipt SHA256 `525a4b834b11d968a64047939d1a00d8d10d79e580f963752049224912e2f0b3`. The receipt itself was read, not regenerated or replaced.

## Operational dependency decisions

| Dependency | Reconciled handling |
| --- | --- |
| README version line | Preserved for release validation/preparation. |
| Retired changelog consumers | Release scripts and CI use root CHANGELOG; the old path is removed and indexed centrally. |
| `LINODE_SETUP.md` backup payload | File remains nonempty at the same source path; `linode-setup-md.tgz` archive name and recovery behavior are unchanged. Its content now routes to INSTALL and the preserved original. Old bundles retain their original bytes; new bundles bind to their own Git/inventory identity. No runtime backup format change is introduced. |
| Bootstrap messages/generated README | Help text points directly to the maintained backup/recovery guide; no operational behavior changes. |
| Deployment manifests and fixtures | Relocated byte-for-byte with consumers; deployment CI reads config/deployment/manifest.json, commerce helpers read tests/fixtures/commerce. |
| Historical relative links | Original source records retain original bytes; use the recorded original Git revision for historical link resolution rather than rewriting history. Current guides/pointers are validated separately. |

## Installation walkthrough findings

A fresh reader can choose empty isolated evaluation, new administrator-led production installation or recovery before encountering service details. INSTALL provides prerequisites, private configuration/override, image and certificate preparation, ordered ERP initialization, account setup, domains/TLS and operational handover. It is a documented procedure, not a new installer.

Source review identified unsafe public core port defaults, floating image/build defaults, the legacy Documenso toolchain, multiline shell-rendering differences and version-specific first-user behavior. INSTALL addresses these through reviewed private configuration and explicit setup boundaries. In particular, current n8n owner management is separate from legacy basic-auth fields; Documenso signup is not automatic administrator provisioning. No live install was executed to verify this review.

Remaining usability limits are in [Troubleshooting](../../TROUBLESHOOTING.md): no validated minimum host size/turnkey production installer; upstream/image-specific account setup; optional service/provider configuration; main-based ERP deployment assumptions; service-specific suppression/remapping/startup after restore. They are not reasons to invent runtime features in this documentation change.

## Validation scope

Documentation checking validates current relative links/anchors, shell syntax, preservation hashes, the nine new release records and retained rollback paths. The private installation override was parsed and checked against every unprofiled source service with publicly bound ports; all nine are covered. Docker Compose rendering was not executed because this executor has no Docker CLI. A disposable synthetic Git fixture exercised release preparation/validation using only the root changelog, without changing the real VERSION or creating a tag. Release checks validate root changelog/version consistency and immutable coordination references. Source examples were checked against existing service/CLI definitions. Existing CI can run its regressions; no completed Test3, backup or production acceptance exercise is repeated for this review.

Automated checks do not establish human readability. Final operator review covers the actual documents and final release body before merge or publication. RootedOps-first conventions are ready to guide later separately reviewed documentation work in the other repositories; their intended later versions are not changed here.

## Final structural acceptance

There is no root doc/ directory, active ERPNext CHATGPT_HANDOFF file or top-level releases/2026.12 packet. Root README_MINECRAFT.md and wordpress/BOOKWORKS_FUNDRAISING.md placeholders are removed after preserving their originals; service/plugin/app READMEs remain only as focused source references. ERPNext durable knowledge is covered by AGENTS.md, maintained ERPNext specifications, the accounting/payroll guide, source modules and the indexed original implementation references. No replacement AI handoff was created.

AGENTS, CONTRIBUTING and development conventions require one primary documentation directory, authoritative guide updates, deliberate machine contracts and archived completed working packets. Documentation integrity rejects retired directories and permanent AI handoffs. Historical validation checks exact published commits; explicit candidate validation checks new versions and current artifacts. Receipt generation requires a new candidate manifest and an unused output; archived receipt regeneration is refused. Five regression cases cover future version/artifact independence, candidate hash enforcement, archive tampering, new receipt hashes/exclusive output and archived receipt refusal.

### Cross-repository dependencies

Only textual references depended on the retired RootedOps paths; no cross-project runtime, fixture or manifest consumer was found. [MushroomProcess #134](https://github.com/RayzorDuff/MushroomProcess/pull/134) updates four documentation files and [SignatureGate #55](https://github.com/RayzorDuff/SignatureGate/pull/55) updates two. Merge these dependency fixes after RootedOps #183 so main-based current guide URLs exist. Historical operational procedures are pinned to RootedOps v1.6.0, preserving original paths instead of redirecting immutable contracts to changed procedures. SignatureGate-Appsmith has no affected reference. No dependency PR changes VERSION, runtime artifacts or tagged history.

### Final checks

Documentation links/anchors and Bash snippets, all 122 engineering originals, all 44 development-release directories, the six packet records, published manifest hash and component artifacts at all four tagged commits validate. The five relocated inputs retain their original Git bytes. Deployment manifest hashes and commerce CSV parsing validate at their new locations. make release-check and the five coordination regression tests pass locally; final-head GitHub CI is the remaining automated review step. Unrelated application/runtime files and LINODE_SETUP.md backup payload identity are preserved. No new backup or full restore exercise is required for this cleanup.

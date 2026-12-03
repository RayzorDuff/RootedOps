# Documentation reconciliation record

This is engineering history, not an operating guide. Current tasks start at [docs/README.md](../../README.md).

## Scope and disposition

The RootedOps editorial pilot was approved before continuation. Its product-first README and task-oriented style now govern the completed RootedOps-only reconciliation. VERSION remains 1.6.0. No other repository, production configuration, runtime behavior, database migration, published tag or GitHub Release body was changed.

The baseline inventory covers 263 tracked documentation/reference files. Each prose source was read for section/command/reference content before disposition; complete originals are retained in the indexed source snapshot. The final map records retained machine contracts, consolidated current instructions, compatibility paths and release archival. Proposed destinations from the pilot are historical planning, not additional authoritative manuals.

Current human-facing entry points are README, GETTING_STARTED, INSTALL, CHANGELOG, CONTRIBUTING, AGENTS and the configuration/operations/upgrade/troubleshooting/architecture/specification/development pages under `docs/`. Six operating topics and maintained engineering contracts support those entry points without exposing a chronology as navigation.

## Preservation

- [Source index](../archive/source-index.json) preserves 121 complete pre-reconciliation Markdown sources plus the machine-readable ERP handoff, original paths, Git identities, section names and byte hashes. Old task paths now route to maintained guides; source records are explicitly non-authoritative.
- The full pre-reconciliation changelog, including Unreleased text, is retained byte-for-byte. Root CHANGELOG summarizes meaningful milestones and retains the Unreleased changes; preparer/validator/workflow consumers use its new path.
- Nine v1.4.1–v1.4.9 directories join the existing 35-directory 1.5.x archive. All **44** records retain bytes, hashes, original paths and source revisions. v1.4.0/earlier focused records and v1.5.45 rollback metadata remain in place.
- Published tags, assets, compatibility manifests and historical release-source notes remain unchanged. The final proposed v1.6.0 announcement is a separate body awaiting review.
- Machine JSON/YAML, schema metadata, examples and commerce fixtures remain adjacent to their consumers. A path called `doc/fixtures` is not a reason to move runtime inputs.

## Operational dependency decisions

| Dependency | Reconciled handling |
| --- | --- |
| README version line | Preserved for release validation/preparation. |
| `doc/CHANGELOG.md` consumers | Release scripts and CI use root CHANGELOG; old path is a compatibility pointer to current/history records. |
| `LINODE_SETUP.md` backup payload | File remains nonempty at the same source path; `linode-setup-md.tgz` archive name and recovery behavior are unchanged. Its content now routes to INSTALL and the preserved original. Old bundles retain their original bytes; new bundles bind to their own Git/inventory identity. No runtime backup format change is introduced. |
| Bootstrap messages/generated README | Existing `doc/fresh-host-recovery.md` links remain valid compatibility routes; no runtime source edit is needed. |
| Deployment manifests and fixtures | Retained, including existing hashes and consumers. |
| Historical relative links | Original source records retain original bytes; use the recorded original Git revision for historical link resolution rather than rewriting history. Current guides/pointers are validated separately. |

## Installation walkthrough findings

A fresh reader can choose empty isolated evaluation, new administrator-led production installation or recovery before encountering service details. INSTALL provides prerequisites, private configuration/override, image and certificate preparation, ordered ERP initialization, account setup, domains/TLS and operational handover. It is a documented procedure, not a new installer.

Source review identified unsafe public core port defaults, floating image/build defaults, the legacy Documenso toolchain, multiline shell-rendering differences and version-specific first-user behavior. INSTALL addresses these through reviewed private configuration and explicit setup boundaries. In particular, current n8n owner management is separate from legacy basic-auth fields; Documenso signup is not automatic administrator provisioning. No live install was executed to verify this review.

Remaining usability limits are in [Troubleshooting](../../TROUBLESHOOTING.md): no validated minimum host size/turnkey production installer; upstream/image-specific account setup; optional service/provider configuration; main-based ERP deployment assumptions; service-specific suppression/remapping/startup after restore. They are not reasons to invent runtime features in this documentation change.

## Validation scope

Documentation checking validates current relative links/anchors, shell syntax, preservation hashes, the nine new release records and retained rollback paths. The private installation override was parsed and checked against every unprofiled source service with publicly bound ports; all nine are covered. Docker Compose rendering was not executed because this executor has no Docker CLI. A disposable synthetic Git fixture exercised release preparation/validation using only the root changelog, without changing the real VERSION or creating a tag. Release checks validate root changelog/version consistency and immutable coordination references. Source examples were checked against existing service/CLI definitions. Existing CI can run its regressions; no completed Test3, backup or production acceptance exercise is repeated for this review.

Automated checks do not establish human readability. Final operator review covers the actual documents and final release body before merge or publication. RootedOps-first conventions are ready to guide later separately reviewed documentation work in the other repositories; their intended later versions are not changed here.

# Documentation editorial review

This is the maintainer review record for the RootedOps-only editorial pilot. It is not an additional installation or operating guide.

## Scope and baseline

The accepted release is [v1.6.0](https://github.com/RayzorDuff/RootedOps/releases/tag/v1.6.0), commit `c07e954dade41dd22bf4939141fc5fb86d1a5f0b`. Current main matched that exact commit at the start of the pilot. No later runtime development was included. The coordinating release and compatibility receipt are published; their tag, commit, assets and original engineering records remain unchanged.

The pilot replaces the README on a review branch and prepares five companion drafts: Getting started, documentation navigation/structure, backup and recovery, AGENTS.md and a proposed release announcement. The inventory and this reconciliation record support review. There is no bulk migration, version bump, production operation or published-release edit.

The initial README benchmark from the earlier conversation was not supplied. The handoff's product-first writing requirements were used instead.

## Read the six deliverables

| Deliverable | Review copy |
| --- | --- |
| Product introduction | [README.md](../../../README.md) |
| Fresh-host evaluation tutorial | [GETTING_STARTED.md](../../../GETTING_STARTED.md) |
| Documentation structure and navigation | [docs/README.md](../../README.md) |
| Consolidated operating procedure | [Backup and recovery](../../operations/backup-and-recovery.md) |
| Agent instructions | [AGENTS.md](../../../AGENTS.md) |
| Replacement GitHub Release body | [RootedOps 1.6.0 announcement](release-announcement-v1.6.0.md) |

The release announcement is a **review draft only**. It must not replace the published release body until editorial approval. The checked-in historical release notes remain untouched.

## Inventory and reconciliation method

[documentation-inventory.json](documentation-inventory.json) indexes 263 baseline files: 186 prose/text/legal documents and 77 machine-readable references or runtime contracts. It includes tracked Markdown/text/license files, JSON/YAML/CSV, examples, VERSION and Makefile. Implementation files were also scanned for textual documentation consumers. The inventory identifies purpose, audience, state, implementation authority, source sections to preserve, overlaps, references, consumers, proposed destination and handling.

The inventory is a triage and preservation map, not a claim that every proposed destination is already authoritative. Its source section lists identify knowledge to retain, while the complete immutable baseline preserves the original text. Before moving or retiring a file, reconcile its entire content and dynamic/external consumers. No inventoried file was moved in this pilot.

Disposition totals: 142 retain, 98 consolidate, 2 rewrite, 17 relocate and 4 archive. Many configuration/schema/fixture files are retained beside their consumers rather than moved into a prose directory. No standalone indexing application or new documentation framework is introduced.

## Representative old-to-new mapping

These are proposed destinations after editorial approval. Current authoritative paths remain available during the pilot.

| Existing material | Disposition | Destination / preserved knowledge |
| --- | --- | --- |
| `README.md` product, setup and operating mixture | Rewrite | Product overview here; evaluation to `GETTING_STARTED.md`, backups to the operating guide; detailed original text preserved at the baseline commit. |
| `LINODE_SETUP.md` | Consolidate; retain path for now | Future `INSTALL.md`, configuration and operating guides; historical host-specific setup into engineering archive. Preserve bootstrap/source differences and mounted documentation payload. |
| `doc/CHANGELOG.md` | Relocate later | Root `CHANGELOG.md`, preserving all history and Unreleased entries; update preparer, validator, CI and links together. |
| `doc/fresh-host-recovery.md` | Consolidate | Getting started for empty installations; backup/recovery guide for restored data; detailed isolation, hostname, startup and image contracts to engineering specifications. |
| `doc/nightly-recovery-bundle.md` | Consolidate | Routine capture/verification to the backup guide; mount topology, exact images and archive invariants to recovery-bundle specification; defects and old rollout commands to archive. |
| `doc/production-backup-handoff.md`, `doc/backup-grouped-pr162-staging.md` | Archive after extraction | Preserve producer failures and staged drift evidence; their old merge/adoption instructions are superseded. |
| `doc/persistent-recovery-orchestration.md`, `doc/recovery-*.md` | Consolidate | Durable plan/transport/adapter/receipt contracts in engineering specifications; reusable operator execution guidance separately; original stage status retained as history. |
| `doc/test3-*` | Separate contracts and evidence | Scoped acceptance under engineering acceptance; cron/isolation invariants under specifications. Do not blindly archive every file with a date or issue number. |
| `doc/IDENTITY*.md`, board guides | Consolidate later | Identity/board operating guides plus provider/authorization contracts; retain revocation, independent sharing and unresolved acceptance boundaries. |
| `doc/commerce-*.md`, WordPress cutover guides | Consolidate later | Current commerce/website procedures and technical contracts; separate catalog/order/payment evidence and historical migration stages. |
| `erpnext/README.md`, `README_SCRIPTS.md`, app READMEs | Retain and reconcile | Keep code-adjacent API/script reference; route administrator tasks into operations after review. |
| `erpnext/CHATGPT_HANDOFF.md` and `.json` | Consolidate | Durable ERP context under engineering context; obsolete deployment state into archive; concise instructions in AGENTS.md. |
| `doc/deployment/README.md` and `CLOSEOUT.md` | Archive after extraction | Preserve migration/workflow discovery, source identities and rollback rationale without rerunning the accepted rollout. |
| `doc/deployment/manifest.json`, fixtures and Frappe metadata | Retain | Machine consumers keep existing paths; prose reference links to them. |
| `releases/2026.12/*`, historical notes and archive index | Retain | Immutable coordination, compatibility and audit provenance; do not treat their preparation-stage prose as present operating instructions. |
| `releases/v1.6.0/RELEASE_NOTES.md` | Retain | Historical release-source content; human-facing replacement body is the separate draft above. |

## Reconciled facts

- v1.6.0 and coordinated 2026.12 are published. Preparation-stage text in the source notes and coordination records describes earlier checkpoints, not current publication state.
- Grouped backups and integrated timer fencing are enabled in the deployed installation. Source defaults remain global mode and fencing disabled; documentation must distinguish those facts.
- The operator accepted closure of backup development. The first unattended integrated-fencing execution is unobserved routine monitoring, not another release gate. [Accepted disposition](https://github.com/RayzorDuff/RootedOps/issues/160#issuecomment-7391668261).
- Independent Test3 recovery acceptance is complete. Older "pending" sections remain historical unless they describe an explicitly unresolved application/provider requirement.
- The bootstrap is an Ubuntu 24.04 isolated evaluation/recovery preparation tool. A production-looking hostname suffix does not convert it into a production installer.

These facts use the handoff, published release and recorded acceptance. No production host, private backup or original acceptance log was accessed for this editorial work.

## Dependencies to reconcile before migration

| Dependency | Current source | Consequence |
| --- | --- | --- |
| README version line | `scripts/validate_release.py`, `scripts/prepare_release.py` | Keep `Current version: **1.6.0**.` in the pilot README. |
| Changelog and release-note paths | Same release scripts, `.github/workflows/release-integrity.yml` | Root CHANGELOG migration and path-trigger changes must be coordinated; published notes cannot disappear. |
| Archived host setup document | `backup/backup-stack.sh` captures `LINODE_SETUP.md` as `linode-setup-md.tgz` | Do not delete/rename the file until inventory and legacy recovery compatibility are decided. |
| Bootstrap help and generated README | `linode_bootstrap.sh`, `scripts/host_recovery.py` | Existing references to `doc/fresh-host-recovery.md` stay valid; change these messages only after the replacement procedure is accepted. |
| Deployment inventory | `.github/workflows/deployment-manifest.yml` and `doc/deployment/manifest.json` | Keep machine contracts/hashed files in place or update consumers atomically. |
| Commerce fixtures | `scripts/commerce_enable_local_stock.sh`, `scripts/commerce_finish_public_opening.sh` | `doc/fixtures/` is a runtime dependency despite its directory name. |
| Upstream Rallly and generated paths | `host_recovery.py`, scheduling Compose | The generator relies on a pinned upstream checkout and absolute generated paths. Moving a prepared checkout is not documented as supported. |
| Existing relative links and outside consumers | Inventory's inbound references | Literal searches are insufficient for dynamic paths, bookmarks or other repositories; inspect before redirecting/removing paths. |

## Installation and recovery usability gaps

These are documentation/implementation boundaries to investigate after review, not reasons to add a new installer now:

1. The evaluation bootstrap prepares the full supported environment; there is no documented small selectable installation or validated minimum host resource specification.
2. Hostnames follow project domain templates, while account setup, DNS, HTTPS and provider authorization remain separate. Some services need their configured hostname; a single localhost URL is not a universal access method.
3. Internal Docker networks can make host port mappings unusable on some systems. The tutorial uses the existing direct-container SSH tunnel method rather than disabling isolation.
4. Fresh-start initialization is explicit and destructive to the notion of a clean target; it must never be substituted for restored-application startup. Recovery still needs a reviewed service-specific suppression/remapping/startup plan. The consolidated guide stops at that safety boundary and points to the existing detailed reference, rather than inventing a universal startup command.
5. Optional profile coverage and first-run credentials need a concise reference built from actual service behavior. Enabling authentik or MailFlow is not part of this empty-evaluation tutorial.
6. Existing orchestration/reference documents mix supported technical contracts with obsolete PR order and acceptance status. Separate those sections before calling the entire reference current.

## Information handling

The existing documentation contains operational hostnames, addresses, email identities, filesystem paths and financial/payroll context. They are omitted from the new product introduction. The inventory records context-review flags without copying account details or secret values; storage/document URLs are indexed by host only and query strings/email recipients are omitted.

A limited scan found no credential-token or private-key-block pattern matches in the inventoried material. This is not certification that historical text contains no sensitive information. Before republishing old engineering material, privately review financial/account examples, person references, provider links and secret-like assignments. Any confirmed exposure needs a separate security disposition; deeper directories are not access controls. No private evidence or credential files were added to Git.

## Human review checkpoint

Review the six actual documents for clarity, coverage and reading order. In particular: can a new reader explain the product after the README, follow the evaluation tutorial without earlier conversations, and distinguish empty installation from recovery? Is the backup guide concise enough to operate from while retaining the necessary stop conditions?

Automated checks establish only path/metadata/command consistency. They cannot accept the editorial style. Stop here for review. After approval, complete RootedOps reconciliation, update CONTRIBUTING/AGENTS as appropriate and plan 1.7.0 with the later coordinated documentation release. MushroomProcess and the two SignatureGate repositories remain unchanged until the standard is accepted.

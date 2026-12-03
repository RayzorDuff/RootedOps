# Documentation

Start with the task you want to complete. These pages form the RootedOps editorial pilot; the proposed layout below is for review before broader migration. Existing `doc/` files remain at their original paths, with status and destinations recorded in the engineering inventory.

## Learn and evaluate

| I want to… | Read |
| --- | --- |
| Understand what RootedOps provides | [Project overview](../README.md) |
| Evaluate a fresh, empty installation | [Getting started](../GETTING_STARTED.md) |
| Understand what a release changed | [Changelog](../doc/CHANGELOG.md) and [published releases](https://github.com/RayzorDuff/RootedOps/releases) |

## Operate an installation

| I want to… | Read |
| --- | --- |
| Configure backups, monitor them or recover data | [Backup and recovery](operations/backup-and-recovery.md) |
| Find existing ERPNext setup and maintenance references | [ERPNext configuration](../erpnext/README.md) and [script reference](../erpnext/README_SCRIPTS.md) |
| Review website configuration and managed WordPress plugins | [WordPress deployment reference](../doc/dank-wordpress-production.md) |
| Review identity and account onboarding | [Identity reference](../doc/IDENTITY.md) and [onboarding](../doc/IDENTITY-ONBOARDING.md) |
| Review separately deployed scheduling services | [Scheduling reference](../doc/SCHEDULING.md) |
| Review an optional service | [MailFlow](../doc/MAILFLOW.md), [LibreChat Kids](../doc/LIBRECHAT_KIDS.md) or [Minecraft](../README_MINECRAFT.md) |

The linked service references have not yet undergone editorial consolidation. Some contain historical checkpoints alongside valid configuration contracts. Check their implementation and deployment context before executing old rollout commands. The new backup guide consolidates the selected operating topic; old backup and recovery records are supporting engineering context, not a second task sequence.

## Develop and investigate

[Contributing](../CONTRIBUTING.md) defines review expectations. [AGENTS.md](../AGENTS.md) gives development agents a concise route to implementation sources and detailed context. [Release policy](../doc/RELEASE_PROCESS.md) defines milestone versioning.

For design work, start with the actual service definitions in `docker/`, integration contracts in `integrations/commerce/`, and application code in `erpnext/apps/`. A consolidated architecture overview and specification index are proposed below; they have not been invented as empty documents.

Historical acceptance, migration and release information remains available through the [editorial review and reconciliation map](engineering/context/documentation-review.md). It explains how to locate the detailed inventory without putting development history in the main reading path.

## Proposed documentation structure

The four reading needs are evaluation tutorials, operating how-to guides, configuration/API reference and architectural explanation. Paths group these needs without requiring a documentation website.

| Proposed location | Purpose | Pilot status |
| --- | --- | --- |
| `README.md` | Product introduction and entry points | Rewritten for review |
| `GETTING_STARTED.md` | Supported empty-install evaluation tutorial | Prepared for review |
| `INSTALL.md` | Installation variants, prerequisites and production boundary | Proposed; defer until installation gaps are resolved |
| `CHANGELOG.md` | Single root-level change history | Proposed; retain `doc/CHANGELOG.md` until validators and links are updated |
| `CONTRIBUTING.md` | Human contribution/review rules | Retained; approved editorial policy can be integrated later |
| `AGENTS.md` | Agent development instructions and context navigation | Prepared for review |
| `LICENSE`, `VERSION` | License and release identity | Retained unchanged |
| `docs/README.md` | Task-based documentation navigation | This pilot index |
| `docs/CONFIGURATION.md` | Settings reference and links to service-specific configuration | Proposed |
| `docs/OPERATIONS.md` | Routine administration entry point | Proposed; task guides live under `operations/` |
| `docs/UPGRADING.md` | Version compatibility, migrations and rollback | Proposed |
| `docs/TROUBLESHOOTING.md` | Recognizable symptoms and diagnostic steps | Proposed |
| `docs/ARCHITECTURE.md` | System boundaries and service relationships | Proposed |
| `docs/SPEC.md` | Index of maintained technical contracts | Proposed; does not duplicate application schemas |
| `docs/DEVELOPMENT.md` | Development environment and focused validation | Proposed |
| `docs/operations/backup-and-recovery.md` | Consolidated backup/recovery procedure | Prepared for review |
| `docs/engineering/decisions/` | Durable architecture decisions and rationale | Proposed |
| `docs/engineering/specifications/` | Detailed contracts and invariants | Proposed |
| `docs/engineering/context/` | Maintainer reconciliation and development context | Pilot inventory and review plan |
| `docs/engineering/acceptance/` | Scoped acceptance evidence and limitations | Proposed; preserve existing records meanwhile |
| `docs/engineering/archive/` | Superseded historical procedures | Proposed; no bulk moves in this pilot |

No empty placeholder guides or directories are being added for proposed locations. Runtime examples, Frappe metadata, test fixtures and compatibility manifests should remain beside their consumers where moving them would add risk. Published release records keep their versioned identities.

## Editorial conventions

Use descriptive topic names for current procedures. Put the current instruction in one place and link to it; keep decisions, tests and dated evidence in engineering material. A history entry should explain a past state rather than tell an administrator to repeat a completed deployment.

This layout follows the distinctions in [Diátaxis](https://diataxis.fr/), uses [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) as the change-history model, and retains the project's milestone-based [semantic version policy](../doc/RELEASE_PROCESS.md). Adoption of the complete structure follows human editorial review, not just automated checks.

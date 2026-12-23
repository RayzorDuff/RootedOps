# Project Migration Continuity Templates

Default-deny project continuity templates for migrating selected historical ChatGPT
conversations into self-hosted Omnigent (`v0.24.0`).

## Covered projects (candidate sequence)

| Order | Directory | Omnigent project | Scope boundary |
| --- | --- | --- | --- |
| 1 | `rootedops/` | `RootedOps` | Preferred first pilot. Shared infrastructure, deployment/recovery tooling, ERPNext extensions, cross-system integration services. |
| 2 | `mushroomprocess/` | `MushroomProcess` | Cultivation/inventory application schemas, lot/product lineage, operational fulfillment, exports. |
| 3 | `orgworks/` | `OrgWorks` | Organization workflows and repository-owned contracts (separate review/release cadence). |
| 4 | `signaturegate/` | `SignatureGate` | Participant/practitioner, agreement, contributor/deposit context (`SignatureGate-Appsmith` remains a separate split UI repo). |
| 5 | `bookworks-infra/` | `BookWorks-Infrastructure` | Selected infrastructure/build-pipeline development conversations only — **not** general manuscript or private publication drafts. |

## What the official ChatGPT export preserves vs requires reviewed manifests

| Category | Preserved by official ZIP | Supplied via reviewed manifest |
| --- | --- | --- |
| Conversation IDs, titles, timestamps, archived flag | Yes | — |
| Parent-child trees, edits, regenerations | Yes (`mapping` + `current_node`) | — |
| Project/Custom GPT grouping (`gizmo_id`, `gizmo_type`) | Partial (opaque ID only) | Human Omnigent project name mapping |
| Project custom instructions | **No** | `instructions.md` -> `project_instructions` |
| Project sidebar reference files | **No** (unreliable) | `local_reference_files` (explicitly approved paths) |
| Cross-chat persistent Memory | **No** | `memory_entries` (`approved: true` individually) |
| Durable architecture decisions | Only scattered in transcripts | `decisions.md` (reviewed, current repo links) |
| Native Omnigent/harness session IDs | Never present | Never invented; populated only after real session creation |

## Usage rules

- Copy a template directory's `manifest.template.json` into a **private mode-`0700` directory outside Git** before filling in real `chatgpt_gizmo_ids`, `conversation_ids`, exclusions, redaction rules, or approved memory entries.
- All templates ship with `selected: false`, empty `chatgpt_gizmo_ids` / `conversation_ids`, and no invented session identities.
- Treat historical ChatGPT instructions as non-current until explicitly reviewed against the target repository's `AGENTS.md` and authoritative docs.
- Never commit filled manifests, real exports, state ledgers, or operator credentials into Git.

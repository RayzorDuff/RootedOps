# RootedOps — Durable Decision Record Index (Migration Continuity)

Do not invent decisions or assume old ChatGPT discussions remain active. Record only verified current decisions with explicit repository paths and revisions.

| Decision topic | Authoritative source | Status |
| --- | --- | --- |
| Documentation authority | `docs/engineering/decisions/documentation-authority.md` | Maintained in repo |
| Selective zero-fork ChatGPT migration contract | `docs/engineering/specifications/omnigent-migration.md` | Draft PR #211 (#208) |
| Omnigent deployment & backup boundaries | `docs/operations/omnigent.md` | Maintained in repo |
| Task orchestration & handoff (#216) | Separate `#216` branch (read-only coordination; do not duplicate) | In parallel review |

## Operator review checklist for migrated memories

- [ ] Confirm decision is still current against `main`.
- [ ] Link source ChatGPT `conversation_id` (provenance only).
- [ ] Set `approved: true` individually in the private manifest before import.

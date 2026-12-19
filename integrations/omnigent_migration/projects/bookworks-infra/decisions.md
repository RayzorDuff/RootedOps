# BookWorks (Infrastructure Only) — Durable Decision Record Index (Migration Continuity)

Do not invent decisions, native session IDs, or assume historical ChatGPT threads reflect current publication approvals.

| Decision topic | Authoritative source | Status |
| --- | --- | --- |
| Delivery/publication contract | RootedOps `docs/engineering/specifications/publication.md` | Maintained in RootedOps |
| Canonical document builds & content | Owning BookWorks repository | Operator to verify |

## Operator review checklist

- [ ] Select individual infrastructure `conversation_ids` explicitly (do NOT bulk-select an entire `gizmo_id`).
- [ ] Verify excluded drafts/manuscripts remain excluded in the dry-run plan.
- [ ] Approve durable `/projects/BookWorks-Infrastructure/...` memory entries individually (`approved: true`).

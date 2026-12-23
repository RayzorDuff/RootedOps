# MushroomProcess — Durable Decision Record Index (Migration Continuity)

Do not invent decisions, native session IDs, or assume historical ChatGPT threads reflect current schemas.

| Decision topic | Authoritative source | Status |
| --- | --- | --- |
| Repository ownership boundary | RootedOps `docs/ARCHITECTURE.md` | Maintained in RootedOps |
| Application schemas & exports | Owning MushroomProcess repository (confirm path before pilot) | Operator to verify |

## Operator review checklist

- [ ] Fill verified `repository` (`OWNER/NAME`) and `default_workspace` privately before pilot import.
- [ ] Review and redact any operational credentials, customer details, or lot exports.
- [ ] Approve durable `/projects/MushroomProcess/...` memory entries individually (`approved: true`).

# OrgWorks — Durable Decision Record Index (Migration Continuity)

Do not invent decisions, native session IDs, or assume historical ChatGPT threads reflect current OrgWorks contracts.

| Decision topic | Authoritative source | Status |
| --- | --- | --- |
| Cross-repo boundary | RootedOps `AGENTS.md` | Maintained in RootedOps |
| OrgWorks application contracts | Owning OrgWorks repository (confirm path before pilot) | Operator to verify |

## Operator review checklist

- [ ] Fill verified `repository` (`OWNER/NAME`) and `default_workspace` privately before pilot import.
- [ ] Review sensitive-content exclusions and regex redaction rules.
- [ ] Approve durable `/projects/OrgWorks/...` memory entries individually (`approved: true`).

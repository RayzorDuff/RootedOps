# SignatureGate — Durable Decision Record Index (Migration Continuity)

Do not invent decisions, native session IDs, or assume historical ChatGPT threads reflect current agreements or workflows.

| Decision topic | Authoritative source | Status |
| --- | --- | --- |
| Repository ownership boundary | RootedOps `docs/ARCHITECTURE.md` | Maintained in RootedOps |
| SignatureGate schema & workflows | Owning SignatureGate repository (confirm path before pilot) | Operator to verify |
| Split Appsmith UI source | SignatureGate-Appsmith (separate repository) | Operator to verify |

## Operator review checklist

- [ ] Fill verified `repository` (`OWNER/NAME`) and `default_workspace` privately before pilot import.
- [ ] Exclude or redact personal/participant records and agreement drafts.
- [ ] Approve durable `/projects/SignatureGate/...` memory entries individually (`approved: true`).

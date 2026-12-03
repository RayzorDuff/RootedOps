# Identity and protected-access contracts

Authentication establishes a person/provider connection; application authorization and mailbox entitlement remain separate grants. Bind approved identities using immutable issuer/subject and verified linking, not mutable email equality or domain suffix. One person can hold approved organizational and personal connections without creating duplicate local accounts.

Preserve an independent recovery administrator, original signing/encryption keys and explicit application access policies. Metadata persistence must not grant roles or overwrite unrelated principal attributes. MailFlow login does not itself authorize Gmail/IMAP/SMTP access; mailbox consent, encrypted credentials and organizational offboarding have independent lifecycles.

WordPress board roles, authenticated file delivery and external Drive sharing are distinct controls. Revocation must cover active-session renewal and direct document paths as well as future login. Anonymous/non-director access must not leak titles, bytes, API/search metadata or proxy caches. Read-only curated roots reject traversal/symlinks and fail closed when the expected mount is absent. A local fallback directory is not evidence of a working remote mount.

Sources: `docker/docker-compose.yml` identity/mail profiles, `scripts/authentik_*`, WordPress identity/board plugins and explicit provider configuration. Broader Appsmith private routing, cross-provider linking, entitlement provisioning and revocation acceptance remain scoped work; do not infer their completion from one login. Earlier policy examples and acceptance boundaries are preserved in [engineering source records](../archive/README.md).

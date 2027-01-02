# Architecture decisions

Durable decisions describe context, alternatives, the choice and consequences. They do not duplicate operator instructions or become a chronological task log.

- [AgentWorks session retirement](agentworks-session-retirement.md) ends execution and access on Archive, ends residual processes only on verified ownership, and restores nothing on unarchive.
- [AgentWorks conversation isolation](agentworks-conversation-isolation.md) (proposed) gives each worker account its own non-administrator Omnigent identity and keeps the operator's login off accounts that run tools.
- [Administrator orders and cash](cash-orders.md) keeps tax with ERPNext and accepts only an operator's receipt as evidence of a cash payment.
- [Catalog request execution](catalog-request-execution.md) runs operator-authorized catalog requests from n8n through socket-activated, token- and marker-gated host endpoints instead of terminal commands, daemons or shell access.
- [Commerce standing authorization](commerce-standing-authorization.md) lets an ordinary reboot resume what an operator authorized on one installation, and keeps rebuilt, restored and copied hosts off.
- [Commerce tax determination](commerce-tax-determination.md) compares provider options and identifies checkout verification and rollout gates.
- [Documentation authority and preservation](documentation-authority.md) defines the maintained documentation surface and indexed historical context.
- [Integration placement outside n8n](integration-placement.md) records which cross-application paths stay outside n8n, why, and what triggers a review.
- [Omnigent worker routing](omnigent-worker-routing.md) defines dry-run worker recommendation: attested observation provenance, shared quota pools, keyed quota-domain migration, hard authorization boundaries, deferred sponsorship routing and bounded probes for unknown allowance.
- [Omnigent task orchestration](omnigent-task-orchestration.md) defines durable task identity and lifecycle, shared-quota reservations, task (not conversation) handoff with verified checkpoint preservation, duplicate-dispatch prevention and the #212 workspace and checkpoint receipt contract.
- [Omnigent session workspaces](omnigent-session-workspaces.md) defines infrastructure-provisioned per-session workspaces (independent clones from pristine bare caches), verified launch, lifecycle, external recovery and archival, and the limits of workspace isolation.
- [Variable product families](variable-product-families.md) keeps presentation separate from availability: one mapping, Item and price per variation, a parent that is never a stock pool, and reviewed flask volume for culture syringes packaged after the order.
- [Omnigent shared context retrieval](omnigent-shared-context-retrieval.md) evaluates native Omnigent `v0.24.0` storage/search against PostgreSQL FTS, `pgvector`, Qdrant, Hindsight, and local Ollama embeddings, and defines the minimal disposable retrieval index, five-layer knowledge boundary, and provider privacy policy (#208).
- Runtime ownership and integration decisions are summarized in [Architecture](../../ARCHITECTURE.md), with detailed original rationale in [the source archive](../archive/README.md).
- [OrgWorks browser identity](orgworks-browser-identity.md) defines individual identity through the sibling-origin Appsmith panel.

Add a named decision when a real architectural choice needs durable rationale; do not create empty numbered ADRs merely to populate this directory.

# Architecture

RootedOps is a shared host/runtime and integration boundary. It combines independently owned applications; it does not turn their databases into a single shared business schema.

## Responsibilities

| Owner | Authoritative responsibility |
| --- | --- |
| RootedOps | Compose services, persistence, proxy templates, host operations, backups/recovery, ERPNext extensions and shared integration services. |
| ERPNext | Accounting documents, commercial Item/Item Price identity, financial reporting and HR/payroll records. |
| MushroomProcess | Cultivation meaning, physical inventory quantities, lot/product lineage and operational fulfillment. |
| SignatureGate | Participant/practitioner, agreement, contributor and contribution/deposit context. |
| SignatureGate-Appsmith | Split UI source; generated exports use the owning project's pinned pipeline. |
| BookWorks | Canonical document production and approved publication content. |

Commerce channel identity and payment processor identity are separate. A channel projection is not the authority for inventory or accounting. An accepted contribution/deposit or physical shipment does not become unconfirmed merely because downstream accounting synchronization fails.

## Subsystems

[AgentWorks](engineering/specifications/agentworks.md) deploys, orchestrates, secures and manages AI workers. It uses RootedOps' shared host, identity, backup and release services, and runs the upstream Omnigent software at a pinned version.

## Runtime organization

The core Compose project contains application services and their PostgreSQL/MariaDB/MongoDB/Redis dependencies. WordPress sites and scheduling are separate projects. Authentik and MailFlow are optional profiles with their own networks/databases; Minecraft is a sidecar, not a business dependency.

Host Nginx terminates public HTTP/TLS and forwards to reviewed local ports. Browser links, public webhook ingress and OAuth callbacks have different routing requirements from same-network server-to-server calls. Docker service DNS works only when caller and destination share the intended network. Saved application datasource configuration remains distinct from environment variables.

Application databases and document/credential volumes contain state not reconstructed by cloning Git. Infrastructure templates, workflow source and schema migrations have separate owners; deployment reconciles them without replacing private credentials or historical identity keys.

## Protection and recovery

A recovery bundle binds data/configuration payloads to the actual installed services, mount topology, exact image/platform identities and checksums. Registry digests substitute for image bytes only when verified; unpublished custom images need archived bytes. Missing payloads or inventory drift fail closed.

Grouped backups preserve a dependency group's consistency while other groups can run. They do not provide a globally atomic snapshot. External writers require explicit fencing/review. Isolated restoration retains original decryption material while preventing automatic contact with production integrations; data verification precedes application startup and functional acceptance.

See [SPEC](SPEC.md) for maintained invariants, [operations](OPERATIONS.md) for procedures and [decisions](engineering/decisions/README.md) for rationale. Historical engineering records describe earlier checkpoints, not the live installation.

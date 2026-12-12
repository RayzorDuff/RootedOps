# Technical specification index

These maintained specifications define boundaries and invariants. Operational commands live in the task guides; source schemas and executable configuration remain beside their consumers.

| Contract | Specification | Implementation authority |
| --- | --- | --- |
| Recovery bundle, image identity and isolated orchestration | [Recovery](engineering/specifications/recovery.md) | `backup/`, `scripts/recovery_bundle.py`, `scripts/full_restore.py`, recovery/orchestration helpers |
| Provider-neutral commerce and accounting synchronization | [Commerce](engineering/specifications/commerce.md) | `integrations/commerce/`, `erpnext/apps/rootedops_commerce/`, owning application schemas |
| Payroll, settlement, bank profiles and operator utilities | [ERPNext](engineering/specifications/erpnext.md) | `erpnext/apps/rootedops_payroll/`, `erpnext/scripts/` |
| Identity, application authorization and protected documents | [Identity](engineering/specifications/identity.md) | Authentik/WordPress integration code, private provider configuration and explicit grants |
| Approved publication and WordPress delivery | [Publication](engineering/specifications/publication.md) | `wordpress/`, deployment/approval/promotion scripts; BookWorks owns content |

Examples, manifests, Frappe metadata and fixtures keep their source paths. The [engineering source index](engineering/archive/README.md) preserves complete historical sections for detailed rationale and earlier contract versions; current source and these maintained specifications take priority over old rollout instructions.

## Mac AI execution

The [development operator contract](DEVELOPMENT.md#mac-ai-development-operator) defines committed-source installation, explicit hosted disclosure, zero-price model checks, OS/gateway boundaries, conservative routing and private evidence. Schema objects live in `scripts/mac_ai/schema.py`; native security acceptance is separate from protocol fixtures and cloud regression.

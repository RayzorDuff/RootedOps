# Technical specification index

These maintained specifications define boundaries and invariants. Operational commands live in the task guides; source schemas and executable configuration remain beside their consumers.

| Contract | Specification | Implementation authority |
| --- | --- | --- |
| Cross-application orchestration, execution placement and portability | [Integration architecture](engineering/specifications/integration-architecture.md) | n8n workflows, owning domain services and approved worker exceptions |
| Where each integration runs, planned migrations and their acceptance | [Integration inventory](engineering/specifications/integration-inventory.md) | `docs/engineering/context/integration-inventory.json`, `scripts/check_integration_inventory.py` |
| Recovery bundle, image identity and isolated orchestration | [Recovery](engineering/specifications/recovery.md) | `backup/`, `scripts/recovery_bundle.py`, `scripts/full_restore.py`, recovery/orchestration helpers |
| Coordinated multi-mode deployment plan, component interface and C.6 handoff | [Deployment orchestration](engineering/specifications/deployment-orchestration.md) | `scripts/deployment_component.py`, `scripts/deployment_orchestrator.py`, `scripts/host_recovery.py`, `scripts/clean_install_apps.py` |
| Provider-neutral commerce and accounting synchronization | [Commerce](engineering/specifications/commerce.md) | `integrations/commerce/`, `erpnext/apps/rootedops_commerce/`, owning application schemas |
| Payroll, settlement, bank profiles and operator utilities | [ERPNext](engineering/specifications/erpnext.md) | `erpnext/apps/rootedops_payroll/`, `erpnext/scripts/` |
| Identity, application authorization and protected documents | [Identity](engineering/specifications/identity.md) | Authentik/WordPress integration code, private provider configuration and explicit grants |
| Dell inference performance and coding qualification evidence | [Dell inference qualification](engineering/specifications/dell-inference-qualification.md) | `scripts/ai_dell_inference_benchmark.py`, `scripts/ai_dell_coding_qualification.py`, `scripts/windows/dell-inference-diagnostics.ps1` |
| AI worker subsystem scope, boundaries, succession and release identity | [AgentWorks](engineering/specifications/agentworks.md) | `scripts/ai_*.py`, `scripts/omnigent_*`, `docs/ai/` |
| Omnigent pinned agents, pre-prompt model selection, provider credential references, readiness and launch guard | [Omnigent native web integration](engineering/specifications/omnigent-native-web-integration.md) | `scripts/ai_omnigent_agents.py`, `scripts/ai_free_providers.py`, `scripts/ai_worker_inventory.py`, `scripts/ai_antigravity_config.py`, `docs/ai/omnigent-agent-catalog.json` |
| Approved publication and WordPress delivery | [Publication](engineering/specifications/publication.md) | `wordpress/`, deployment/approval/promotion scripts; BookWorks owns content |
| Selective ChatGPT migration and cross-agent continuation | [Omnigent migration](engineering/specifications/omnigent-migration.md) | `integrations/omnigent_migration/`, `scripts/omnigent_chatgpt_migrate.py` |
| Email and authentication provisioning | [OrgWorks](engineering/specifications/orgworks.md) | OrgWorks migrations, gateway, broker and workflows |
| Workforce onboarding, attendance, reviews and calendars (synthetic only) | [OrgWorks workforce](engineering/specifications/orgworks-workforce.md) | OrgWorks workforce migrations and workflow |

Examples, manifests, Frappe metadata and fixtures keep their source paths. The [engineering source index](engineering/archive/README.md) preserves complete historical sections for detailed rationale and earlier contract versions; current source and these maintained specifications take priority over old rollout instructions.

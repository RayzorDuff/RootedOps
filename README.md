# RootedOps

Current version: **1.7.0**.

RootedOps is a self-hosted operations platform for organizations that run their business tools together. It brings databases, automation, internal applications, accounting and websites into a managed Docker environment, with shared deployment, backup and recovery procedures.

The project supports the operational systems used by Dank Mushrooms and Rooted Psyche. Its purpose is to keep that infrastructure reproducible and maintainable while allowing each business application to develop independently. It is intended for administrators comfortable with Linux, Docker and application configuration.

## What you can do with RootedOps

- **Host operational tools:** run Appsmith interfaces, n8n workflows and NocoDB administration alongside their databases.
- **Connect business processes:** use ERPNext and HRMS with RootedOps extensions for payroll, banking and commerce integration.
- **Operate websites and document services:** manage WordPress deployments, document signing and mailing-list infrastructure.
- **Protect a complete installation:** capture application data, configuration and required runtime image identities in a verified recovery bundle.
- **Recover into an isolated environment:** restore existing data without automatically reconnecting recovered applications to production integrations.

RootedOps supplies the infrastructure and integration boundary. Installing a service does not configure an organization's accounts, import its application definitions or authorize an external provider.

## Included infrastructure

The main Compose stack defines Appsmith, n8n, NocoDB, ERPNext/HRMS, Documenso, Listmonk and LibreChat, together with the PostgreSQL, MariaDB, Redis and MongoDB services they need. RootedOps also contains Nginx configuration templates, persistence configuration, ERPNext extensions and backup tooling.

Optional Compose profiles provide **authentik** for shared identity and **MailFlow** for webmail. A Minecraft Bedrock sidecar is available separately from business operations and is excluded from the isolated evaluation bootstrap.

WordPress websites and Tymeslot appointments use separate Compose configurations. Rallly meeting polls use a separate, pinned upstream deployment. These services are supported by the recovery tooling, but they are not all started by the main Compose file. The evaluation bootstrap prepares the supported projects together; optional profiles remain opt-in.

## AI workers (AgentWorks)

[AgentWorks](docs/engineering/specifications/agentworks.md) is the RootedOps subsystem that deploys, secures and manages AI workers. It runs on the upstream Omnigent software and is optional and off by default.

## Get started

Start with [Getting started](GETTING_STARTED.md) to evaluate RootedOps on a fresh **Ubuntu 24.04 LTS** host. The existing bootstrap installs host dependencies and generates private, isolated deployment configuration. You then validate the configuration and explicitly start an empty installation.

This is an evaluation path, not a turnkey production installer. RootedOps does not automatically provision DNS, configure external accounts or complete application onboarding. Full-stack image builds and databases require substantial resources; a validated minimum host specification has not yet been established.

If you are recovering an existing installation, start with [Backup and recovery](docs/operations/backup-and-recovery.md). Recovery follows a different sequence: restore and verify data before starting application writers. Do not use the empty-install startup command on restored data.

For a new production environment, follow [INSTALL](INSTALL.md). It covers the existing administrator-led procedure, including private configuration, domains, TLS, service initialization and initial accounts.

## Find the right documentation

The [documentation index](docs/README.md) separates evaluation, operating procedures, configuration references and engineering material.

- [Getting started](GETTING_STARTED.md): prepare and inspect an isolated evaluation installation.
- [Backup and recovery](docs/operations/backup-and-recovery.md): configure protection, monitor backups and recover safely.
- [Contributing](CONTRIBUTING.md): change review and validation expectations.
- [Changelog](CHANGELOG.md) and [releases](https://github.com/RayzorDuff/RootedOps/releases): changes and published milestones.

## Related projects

[MushroomProcess](https://github.com/RayzorDuff/MushroomProcess) owns cultivation, inventory lineage and fulfillment application logic. [SignatureGate](https://github.com/RayzorDuff/SignatureGate) owns participant, agreement and contribution workflows; [SignatureGate-Appsmith](https://github.com/RayzorDuff/SignatureGate-Appsmith) owns its split Appsmith source. BookWorks owns document production and approved publication content.

Those projects retain their own schemas, application artifacts and release histories. RootedOps provides shared hosting and integration services; their installation, permissions and external-provider acceptance remain separate responsibilities.

## License

RootedOps is licensed under [GNU GPL v3.0](LICENSE). Bundled third-party components retain their respective licenses.

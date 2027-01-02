# Documentation

Choose the task you want to complete. Current instructions live here; historical engineering records are supporting context, not a second set of deployment commands.

## Start here

| Task | Guide |
| --- | --- |
| Understand RootedOps and its related projects | [Project overview](../README.md) |
| Evaluate an empty installation | [Getting started](../GETTING_STARTED.md) |
| Rebuild a clean isolated Test3 host | [Test3 clean bare-metal reinstallation](operations/test3-clean-rebuild.md) |
| Install a new production environment | [Install](../INSTALL.md) |
| Understand settings and where they are stored | [Configuration](CONFIGURATION.md) |
| Find a routine operating procedure | [Operations](OPERATIONS.md) |
| Recover an existing system | [Backup and recovery](operations/backup-and-recovery.md) |
| Change versions or roll back | [Upgrading](UPGRADING.md) |
| Diagnose a problem | [Troubleshooting](TROUBLESHOOTING.md) |

## Operate a service

- [Accounting and payroll](operations/accounting-and-payroll.md)
- [Payroll tax rules and the new tax year](operations/payroll-tax-rules.md)
- [W-2 preparation](operations/w2-preparation.md)

- [Deploy a SignatureGate change](operations/signaturegate-deployment.md)
- [Commerce integrations](operations/commerce.md)
- [Retiring old culture listings](operations/lc-listing-retirement.md)
- [Websites and approved publication](operations/websites-and-publication.md)
- [Identity and access](operations/identity-and-access.md)
- [MailFlow custom images](operations/mailflow-images.md)

- [OrgWorks provisioning](operations/orgworks.md)

- [Hostname migration](operations/hostname-migration.md)
- [AgentWorks: AI worker infrastructure](engineering/specifications/agentworks.md)
- [AgentWorks 0.2.0 roadmap](engineering/context/agentworks-0.2.0-roadmap.md)
- [Omnigent shared agent workspace](operations/omnigent.md)
- [Issue-bound Omnigent work: request to cleanup](operations/omnigent-issue-lifecycle.md)
- [Worker GitHub authentication (GitHub App broker)](operations/omnigent-github-app.md)
- [Start a worker from the browser](operations/agentworks-worker-launch.md)
- [Host capacity, admission and reconciliation](operations/agentworks-capacity.md)
- [Session Stop, Archive, Delete and workspace reclamation](operations/agentworks-session-lifecycle.md)
- [Chat, history search and ChatGPT import](operations/agentworks-chat.md)
- [Keep conversations away from worker accounts](operations/agentworks-isolation.md)
- [Isolated AgentWorks worker containers](operations/agentworks-workers.md) (release candidate)
- [Worker isolation threat model](engineering/specifications/worker-isolation-threat-model.md)
- [Retiring legacy workspaces and Mac-AI](operations/agentworks-workspace-retirement.md)
- [Moving work to another worker, and finding earlier work](operations/agentworks-reassignment.md)
- [Exact-revision pull request check monitor](operations/agentworks-ci-monitor.md)
- [Check branch rules and required checks](operations/agentworks-ci-governance.md)
- [Retiring personal GitHub credentials from workers](operations/omnigent-github-credential-retirement.md)
- [Worker GitHub repository access (SSH deploy keys)](operations/omnigent-github-access.md)
- [Dell inference qualification](operations/dell-inference-qualification.md)
- [Optional and separately deployed services](operations/optional-services.md)
- [Installed application inventory](operations/installed-application-inventory.md)

## Develop and understand

[Architecture](ARCHITECTURE.md) explains ownership and system relationships. [SPEC](SPEC.md) indexes maintained contracts. [Development](DEVELOPMENT.md) covers the working/release/documentation conventions; [Contributing](../CONTRIBUTING.md) defines review expectations and [AGENTS.md](../AGENTS.md) gives agents concise instructions. Recovery work on worker GitHub access follows the [App broker recovery contract](engineering/specifications/github-app-broker-recovery.md).

[Decisions](engineering/decisions/README.md), [acceptance records](engineering/acceptance/README.md) and the [engineering archive](engineering/archive/README.md) preserve rationale and scoped evidence. They do not replace current task guides.

For version changes, read the root [Changelog](../CHANGELOG.md), [published releases](https://github.com/RayzorDuff/RootedOps/releases) and [release-directory index](../releases/README.md). Source schemas, examples, manifests and fixtures remain adjacent to their code consumers.

# AgentWorks architecture specification

AgentWorks is the RootedOps subsystem that deploys, orchestrates, secures and manages AI workers throughout their operational lifecycle. It lives in this repository and succeeds the `mac-ai` infrastructure.

This document defines what AgentWorks is and where its boundaries are. Procedures stay in the operating guides, and detailed contracts stay in the specifications and decisions linked below.

## Names

| Name | Meaning |
| --- | --- |
| AgentWorks | RootedOps' worker infrastructure: deployment, integration, policy, credentials, lifecycle and recovery |
| Omnigent | The upstream agent server, web interface, host daemon and runners that AgentWorks deploys and integrates with |
| Symphony | The issue-driven orchestration and lifecycle layer over Omnigent ([#318](https://github.com/RayzorDuff/RootedOps/issues/318)) |
| Harness | A native AI execution program such as Claude Code, Codex, OpenCode or Antigravity |
| `mac-ai` | The predecessor dispatcher and its tooling |

"Omnigent" in a file, service, variable or older issue name often means AgentWorks code that integrates with Omnigent. Those identifiers (`omnigent_*` and `ai_*` scripts, the Compose profile `omnigent`, `OMNIGENT_*` settings, `rootedops-*` services) are unchanged. Renaming any of them needs a separate, backward-compatible plan coordinated with installation, upgrade and recovery tooling.

No upstream Symphony software is installed, vendored or version-pinned by RootedOps. "Symphony" currently names a role that AgentWorks code performs.

## Responsibilities and status

**Implemented** means the code is on `main`; it does not mean it is deployed or accepted. **In review** is published but unmerged. **Planned** has no accepted implementation.

| Responsibility | Status | Where |
| --- | --- | --- |
| Omnigent server deployment, sign-in and pinned images | Implemented | [Omnigent operations](../../operations/omnigent.md) |
| Repeatable component rollout and rollback | In review | [#309](https://github.com/RayzorDuff/RootedOps/pull/309), [#299](https://github.com/RayzorDuff/RootedOps/issues/299) |
| Worker accounts and host installation | Implemented in part: host installer, Linode native Codex bootstrap. Account creation is manual | [Omnigent operations](../../operations/omnigent.md) |
| Native harness execution, pinned agents and model selection | Implemented | [Native web integration](omnigent-native-web-integration.md) |
| Providers, quotas and usage monitoring | Implemented: inventory and free providers. In review: billing guard, usage and performance evidence (#309). Planned: request pacing, Team allowance reporting ([#281](https://github.com/RayzorDuff/RootedOps/issues/281)) | [Worker routing](../decisions/omnigent-worker-routing.md) |
| Routing and scheduling | Implemented: dry-run recommendation, and priority and dependencies within a supervised wave. Planned: automatic selection and scheduling ([#216](https://github.com/RayzorDuff/RootedOps/issues/216)) | [Worker routing](../decisions/omnigent-worker-routing.md) |
| Shared-host capacity admission and reconciliation | Implemented: opt-in; activation not yet accepted on a host | [Host capacity](../../operations/agentworks-capacity.md), [0.1.5 evidence](../context/agentworks-0.1.5-evidence.md) |
| Session retirement on Archive and Delete, ownership-checked process cleanup and workspace reclamation | In review; opt-in, fabricated and test-owned processes only | [Session lifecycle](../../operations/agentworks-session-lifecycle.md) |
| Export of wave completion reports | Implemented (#446); reads only | [Export](../../operations/agentworks-worker-launch.md#export-wave-completion-reports) |
| Queue of supervised work across waves | In review; operator-run, not a scheduler | [Queued work](../../operations/agentworks-worker-launch.md#queued-work) |
| Task reservation, assignment and worker handoff | Implemented | [Task orchestration](../decisions/omnigent-task-orchestration.md) |
| Issue-driven onboarding, supervised launch, completion and archival (Symphony) | In review | [#327](https://github.com/RayzorDuff/RootedOps/pull/327) |
| Compatible host and harness admission, revocation on session deletion, abandoned-launch and revocation recovery | In review; real server with stand-in GitHub and model | [Start a worker](../../operations/agentworks-worker-launch.md#what-ends-access), [#368](https://github.com/RayzorDuff/RootedOps/issues/368) |
| Automation requests from operator templates | In review; requests wait for approval. No event trigger or unattended start | [Start a worker](../../operations/agentworks-worker-launch.md#automation-requests) |
| Restricted Claude web search chat | In review; executor probe only | [Chat guide](../../operations/agentworks-chat.md#web-search) |
| Conversational chat without execution tools | In review; real server and stand-in model only | [Chat guide](../../operations/agentworks-chat.md) |
| Scoped history search across harnesses and Omnigent | In review; synthetic history only | [Chat guide](../../operations/agentworks-chat.md#search) |
| Selective ChatGPT import | In review; synthetic exports only | [Migration specification](omnigent-migration.md) |
| Git workspace provisioning, inventory and guarded cleanup | Implemented. In review: per-session workspaces (#309) | [Omnigent operations](../../operations/omnigent.md) |
| Repository access: SSH deploy keys, time-limited `gh` lease | Implemented (interim) | [Deploy keys](../../operations/omnigent-github-access.md), [`gh` lease](../../operations/omnigent-gh-review-access.md) |
| GitHub App authentication and authorization for native `git` and `gh` | In review; not qualified live | [#328](https://github.com/RayzorDuff/RootedOps/pull/328), [#317](https://github.com/RayzorDuff/RootedOps/issues/317) |
| Supervised browser launch: signed approval, scoped assignment, exact-commit clones, session binding and readiness checks | In review; not deployed or qualified live | [Start a worker](../../operations/agentworks-worker-launch.md), [#368](https://github.com/RayzorDuff/RootedOps/issues/368) |
| Independent review and CI integration | In review: acceptance requires a merged pull request and reads its check runs (#327). Planned: a continuous exact-SHA CI monitor, now only on a `mac-ai` branch. Review and merge stay manual | [#327](https://github.com/RayzorDuff/RootedOps/pull/327), [#332](https://github.com/RayzorDuff/RootedOps/issues/332) |
| Completed-work publication handoff | Planned; an unmerged verifier is on branch `feature/omnigent-publication-handoff` | [#216](https://github.com/RayzorDuff/RootedOps/issues/216) |
| Interrupted-work recovery and continuation | Implemented, operator run | [Omnigent operations](../../operations/omnigent.md#recovering-an-interrupted-task) |
| Session archival | In review | #327 |
| Resource monitoring and management | Implemented: Dell availability probe. In review: watchdog and storage report (#309). Planned: shared retention contract | [#216](https://github.com/RayzorDuff/RootedOps/issues/216) |
| Coordinated maintenance | Planned | [#331](https://github.com/RayzorDuff/RootedOps/issues/331) |
| Control plane backup and isolated restore | Implemented in RootedOps recovery | [Backup and recovery](../../operations/backup-and-recovery.md#optional-omnigent-service) |
| Worker host and runner disaster recovery, bare metal | Planned | [#210](https://github.com/RayzorDuff/RootedOps/issues/210), [#286](https://github.com/RayzorDuff/RootedOps/issues/286) |

## Boundaries

| Party | Owns | Relationship to AgentWorks |
| --- | --- | --- |
| RootedOps | Host, Compose project, proxy, identity service, backup and recovery, release process | AgentWorks is one of its subsystems and uses these shared services. It adds no parallel deployment or backup mechanism |
| AgentWorks | Worker infrastructure, assignment policy, task and reservation state, workspaces, repository access, worker recovery | |
| [OrgWorks](https://github.com/RayzorDuff/RootedOps/pull/181) | Organizational email and authentication provisioning | A sibling subsystem. AgentWorks workers may develop it; neither owns the other's runtime, data or credentials |
| Omnigent | Sessions, conversations, web interface, host registration, runner processes | Deployed at a pinned version and configured through supported interfaces. Where none exists, a wrapper must be version-checked, documented and offered upstream |
| Symphony | Issue intake, assignment scope, completion and lifecycle rules | Part of AgentWorks today. It drives Omnigent and does not add a second scheduler or task store |
| Harnesses and AI providers | Models, native sign-in, subscription and quota terms | Each worker account signs in natively. AgentWorks never copies provider credentials between identities, and unknown quota is not treated as available |
| GitHub | Repositories, issues, pull requests, branch rules | Branch rules and review are the enforcement point for what a worker may publish |
| Application repositories | Their source, schemas and releases | Workers change them only through their own review process |

The [integration architecture](integration-architecture.md) applies. Host services such as runners, watchdogs and the credential broker are specialized infrastructure workers; a new standalone worker or timer still needs documented justification and operator approval.

## Invariants

- Selecting a worker, model or repository is explicit or policy checked; there is no silent fallback to another provider, identity or paid route.
- A prompt is not an authorization boundary. Sessions sharing a Linux account are not isolated from each other; work that needs isolation uses a separate account.
- Unpublished work is preserved before anything is stopped or removed. Cleanup removes only what is positively identified and reviewed.
- Publication, merge, deployment and credential changes need their own authorization.
- Restores never reactivate task credentials, assignments or native sign-ins.
- Signing in to Omnigent is not operator approval. A browser action that grants access needs an identity-provider approval of exactly what is granted, checked by the broker, and access that outlives an assignment is approved separately.

## Managed sessions

A session is managed only when all of these hold, and no tool may present it as managed otherwise: the current host launcher started it; account-synced connectors it can turn off are off; an active assignment is bound to it; its checkouts carry a commit identity; and Git and GitHub reads go through the broker. `rootedops-workspace check` reports this and keeps what it verified apart from what it could not: `READY`, `UNVERIFIED` or `DEGRADED`, never counting an unknown as passed. A browser launch sends no task while anything fails or is unknown, except the agent process itself, which may not exist yet and is checked afterwards. Work started or recovered by hand lacks an identity-provider approval, so it is at best `UNVERIFIED`. None of this is a security boundary between sessions of one Linux account.

## Provisioning and session lifecycle

One contract serves the page and automation: the broker's launcher operations, reached through the authenticated server route. The server supplies facts the caller must not (the agent's harness and the host's readiness); the broker supplies approval, assignment, quota and holds. Omnigent remains authoritative for hosts, harnesses, sessions and scheduling, and AgentWorks keeps no inventory of them.

A deletion Omnigent confirms ends that session's access. Absence, disconnection and restarts do not. Reports are recorded before the deletion and replayed until the broker acknowledges them; this runs inside the server, with no new service or timer. Fork, another host or account, and a new session never inherit access.

Omnigent 0.24.0 offers no hook before session creation and no deletion event, and its GitHub trigger is a polling agent session rather than a server event ([0.1.6](../../agentworks/releases/0.1.6.md#correction-omnigent-0240-has-a-github-trigger)), so admission and deletion reporting wrap two internal methods, version-pinned with the other shims. An upstream hook for each would replace them ([#318](https://github.com/RayzorDuff/RootedOps/issues/318)).

## Conversation and memory

- Omnigent is authoritative for conversations, and each harness for its own transcripts. AgentWorks keeps no second memory store: Dejavu indexes are derived and disposable.
- AgentWorks operates beneath Omnigent. Omnigent is the only interface: chat, projects, lifecycle and search are its own, and AgentWorks adds no competing interface or session management. Prefer native behaviour, then configuration and extension points, then small upstream-compatible integrations; report an upstream limitation before working around it with a new surface.
- A chat session is not managed execution. Its agent runs a harness that can be left without tools of its own (`openai-agents`, or `claude-sdk` on a named chat host), from a rendered list, in a named folder. Server and host rules and a deny-by-default policy enforce this in every enforcement mode, not the prompt.
- The boundary between memory scopes is the content of each index, built per Linux account from exactly named projects. Dejavu's own client policy is self-declared and is not relied on.
- Omnigent history reaches an index through the server API with the account's own login, because Dejavu's Omnigent reader supports only SQLite and the server uses PostgreSQL.
- A provider limited to public data gets no private memory; a hosted provider gets a private scope only with the operator's approval, and each search names who it is for. Recalled text is untrusted and authorizes nothing.
- Web search is a separate conversation agent with that one tool and no memory scope. A harness gets it only after it is shown to add nothing else.
- A conversation deleted or moved out of a scope is removed before that scope is searched again, or the search fails. Deleted imports are not imported again.

## Identities and conversation access

Omnigent authorizes by signed-in identity, and a runner acts as its host's owner. Each worker Linux account therefore uses its own non-administrator identity, and the operator's login is not placed on an account that runs tools. From 0.1.7 the server can enforce this and refuse the rest ([decision](../decisions/agentworks-conversation-isolation.md), [operating guide](../../operations/agentworks-isolation.md)). A project, a Dejavu scope and a prompt are not access boundaries. Any new AgentWorks or automation identity that runs tools is a worker identity; one that reads conversations is named explicitly and reviewed.

## Maintenance responsibility

AgentWorks is responsible for taking worker infrastructure out of service and returning it safely: holding new assignments, draining active workers, preserving unpublished work, stopping sessions programmatically, finding orphaned or stale processes, reporting resource use, restarting in dependency order, verifying readiness before releasing the hold, and rolling back or recovering from a partial window. Parts exist (launch hold, [session cleanup](../../operations/agentworks-session-lifecycle.md)); no tool does the whole window. [#331](https://github.com/RayzorDuff/RootedOps/issues/331) tracks it. Until then an operator does it by hand and confirms that no session is active before restarting a host service.

Recovery has two layers: RootedOps captures and restores the control plane; AgentWorks defines what worker state must be captured, reconstructed or never restored, and how interrupted work continues.

## Succession from mac-ai

The `mac-ai` dispatcher (`scripts/mac_ai*`, `scripts/ollama_*`) was never merged into `main`; it remains on `develop/mac-ai-*` branches. The owner accepted a retain, adapt and retire review for #216, and [#332](https://github.com/RayzorDuff/RootedOps/issues/332) tracks what is left.

| Class | Components |
| --- | --- |
| Retained AgentWorks implementation | Resource and capability evidence (`docs/ai/resource-capability-registry.yaml`) and the scheduling principles carried into #216. Provider registry ideas, now implemented in `scripts/ai_free_providers.py` |
| Retained as a source still to be ported or met | Exact-SHA CI monitor ([#199](https://github.com/RayzorDuff/RootedOps/pull/199)); AppArmor `bwrap` provisioning ([#200](https://github.com/RayzorDuff/RootedOps/pull/200)); credential-isolation negative test; inference-gateway requirement (decision pending); hosted request pacing (deferred) |
| Transitional compatibility | The `gpt-oss-mac-ai` Ollama model names used by routing policy, catalog and tests; any `mac-ai-handoff` installation still on the operator's Mac (not inspected) |
| Superseded implementation | Dispatcher and receipt foundation ([#189](https://github.com/RayzorDuff/RootedOps/pull/189)), SSH supervisor, Antigravity adapters ([#203](https://github.com/RayzorDuff/RootedOps/pull/203)), objective planner ([#201](https://github.com/RayzorDuff/RootedOps/pull/201)), context handling ([#202](https://github.com/RayzorDuff/RootedOps/pull/202)), Windows inference access (moved to #286) |
| Candidates for retirement | The `develop/mac-ai-*` branches and their remaining open issues and PRs, once the transfers are recorded |

This naming adoption removes nothing. The native Codex operator tooling in `linode_bootstrap.sh` did not come from `mac-ai` and is unaffected.

The [disposition register](../context/agentworks-disposition.md) records where each piece of branch and local work ended up.

## Release identity

Five identities are independent. Changing one does not change another.

| Identity | Form | Recorded in |
| --- | --- | --- |
| RootedOps | Git SHA; reviewed milestones use `VERSION` and `vX.Y.Z` tags | [Release maintenance](../../DEVELOPMENT.md#release-maintenance) |
| AgentWorks | Version plus the exact RootedOps commit | The release manifest, below |
| Upstream Omnigent | Upstream version, revision and image digests | [Omnigent operations](../../operations/omnigent.md#verified-image-digests) |
| Upstream Symphony | None adopted | The release record, if adopted |
| Harnesses | Each program's version, per worker account | The release record |

AgentWorks is versioned independently, as the operator approved for [#344](https://github.com/RayzorDuff/RootedOps/issues/344).

| Item | Where |
| --- | --- |
| Version (MAJOR.MINOR.PATCH) | `config/agentworks/VERSION` |
| Compatibility matrix: Omnigent, images, broker, schemas, harnesses | `config/agentworks/compatibility.json` |
| Changelog and per-release notes | [AgentWorks changelog](../../agentworks/CHANGELOG.md) |
| Manifest of an exact clean commit with artifact digests | `python3 scripts/agentworks_release.py manifest` |
| What is installed on a host | `agentworks-release.json` beside the installed programs; `agentworks_release.py installed DIR` |

- A version names a release; the commit in its manifest identifies the code.
- While the major number is 0, a minor number is a formal release that may change behaviour, configuration, stored formats or upgrade steps. A patch number is an independently deployable increment toward it: opt-in features and safe changes only, no stored data rewritten; see the [convention](../../agentworks/CHANGELOG.md).
- `make validate` and CI fail when the version, notes, pins and code disagree.
- An AgentWorks release does not bump RootedOps `VERSION`. A tag namespace (proposed `agentworks/vX.Y.Z`), and publishing a release, need operator approval after acceptance. No earlier commit is tagged retrospectively.
- The first release, **AgentWorks — Infrastructure Integration and Production Release** ([#333](https://github.com/RayzorDuff/RootedOps/issues/333)), stays unnumbered.

## Release qualification and production sequence

Development acceptance is `make validate`, `make recovery-test` and the suites in `.github/workflows/agentworks.yml`. All of it simulates GitHub, Omnigent hosts, systemd and providers. None of it qualifies a deployment.

Production work below is operator run, one step at a time, with no session active on the account being changed. Record the approved RootedOps commit first and use it everywhere.

| # | Action | How | Stop or roll back when |
| --- | --- | --- | --- |
| 1 | Consistent backup | Nightly backup procedure in [backup and recovery](../../operations/backup-and-recovery.md), plus `sqlite3 ORCHESTRATION_DB ".backup COPY"`. Note server receipt, installed revision and each host's Omnigent identity | The bundle does not verify |
| 2 | Server and enforcement | [Repeatable rollout](../../operations/omnigent.md#repeatable-rollout) and [enforcement order](../../operations/omnigent.md#deploying-this-release): off, then audit, then enforce after acceptance | `rollback --receipt ID`; set enforcement `off` |
| 3 | Broker and protected configuration | [Install](../../operations/omnigent-github-app.md#install); then `verify-installed` and `rootedops-github health` | `install_omnigent_github_broker.sh --uninstall`; nothing else has changed |
| 4 | Worker host launcher and restart | [Host launcher](../../operations/omnigent-github-app.md#omnigent-host-launcher), one idle account first; confirm the host keeps its ID and name | Remove the drop-in, `daemon-reload`, restart |
| 5 | Native `git` and `gh` qualification | [Live matrix](../../operations/omnigent-github-app.md#live-operator-authorized) on disposable repositories, plus one issue-driven task through billing, `provision`, `prompt`, `accept` and `cleanup` | Any row fails: assign no managed work to that account and harness |
| 6 | Renewal and revocation | Matrix rows 11, 12, 14 and 15; stop the broker and check `tokens.json` is empty | A token works after revocation |
| 7 | Retire personal worker credentials | [Retirement runbook](../../operations/omnigent-github-credential-retirement.md), per account, only after 5 and 6 pass | Irreversible: confirm no unfinished workspace depends on them |
| 8 | Resume retained workstreams | Resume from each checkpoint under a new attempt, authorization and billing record | A checkpoint does not match its recorded commit: keep it and investigate |

Rolling the RootedOps code back means checking out the previous commit and repeating 2 to 4 with it. Never restore broker state, tokens or assignments.

Also not qualified by development acceptance: the launch gate and host launcher drop-ins together on one live host, a real clean or bare-metal rebuild, and the Antigravity shell environment.

## Future repository independence

AgentWorks stays in RootedOps. Extraction would have to resolve this coupling; nothing moves or is repackaged for it now.

| Coupling | Ownership after extraction |
| --- | --- |
| Omnigent services in the shared Compose file, `.env.example`, Nginx templates and Authentik application | A deployment contract between AgentWorks and the host platform |
| `backup/backup-stack.sh`, recovery bundle, full restore and TestN isolation | RootedOps keeps the framework; AgentWorks supplies its capture and restore definitions |
| `linode_bootstrap.sh` and host installers | Host preparation stays; worker installation moves |
| Flat `scripts/` and `tests/` directories, `Makefile`, CI workflows | Identify AgentWorks files (mostly `ai_*` and `omnigent_*`) and give them their own checks |
| Shared documentation index, changelog, `AGENTS.md` and release tooling | AgentWorks gets its own, linked from RootedOps |
| Installed paths, unit names and state directories | Must stay compatible or be migrated with recovery support |

To keep extraction possible, new AgentWorks code should not import commerce or ERPNext modules, should reach other subsystems through configurable authenticated interfaces, and should keep its state and configuration in its own paths.

## Tracking

Work belonging mainly to AgentWorks carries the [`agentworks` label](https://github.com/RayzorDuff/RootedOps/issues?q=label%3Aagentworks). Cross-cutting RootedOps work, such as platform recovery or integration architecture, references AgentWorks without taking the label.

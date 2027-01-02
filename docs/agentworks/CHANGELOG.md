# AgentWorks changelog

AgentWorks has its own version, separate from RootedOps `VERSION` and `vX.Y.Z` tags. The number is in `config/agentworks/VERSION`; each release has notes in [releases](releases/). The first AgentWorks release ([#333](https://github.com/RayzorDuff/RootedOps/issues/333), 2026-12-26) was not numbered and stays that way.

While the major number is 0:

- A **minor** release (0.2.0) is a formal release. It may change behaviour, configuration, a stored format or the upgrade steps.
- A **patch** number is one independently deployable increment toward the next formal release (0.1.1, 0.1.2 toward 0.2.0). It may only add opt-in features and safe changes: no stored data is rewritten, and the previous increment can be restored with the deployment rollback. Its entry lists every change in behaviour that applies without opting in.
- An increment is a development milestone, not a formal release: it has no tag or published assets until the operator authorizes them. Its exact identity is the version **and** the commit, as recorded by the release manifest and the installed stamp.

Every entry that needs an operator action says so.

## [Unreleased]

## [0.1.7] - not yet released

Conversation isolation between operator and worker identities (#368, #335, #208). Not tagged or deployed. See [release notes](releases/0.1.7.md).

**Operator action:** installations where worker accounts sign in as the operator expose every conversation to every worker. Deploying alone does not change that; follow [the isolation guide](../operations/agentworks-isolation.md).

Changes that apply on deployment without opting in:

- With chat deployed, a chat agent on a host not prepared for it is refused before the session is created.

Added: server isolation gate (`ROOTEDOPS_ISOLATION`), `agentworks_isolation.py check`, `agentworks_chat.py render --provider-host`.

Opt-in: `docker-compose.omnigent-isolation.yml` with `off`, `audit` or `enforce`.

## [0.1.6] - not yet released

Reliable admission activation, session retirement, workspace reclamation and queued work (#368, #212, #216, #331). Not tagged or deployed. See [release notes](releases/0.1.6.md).

Changes that apply on deployment without opting in:

- The broker unit is `Type=notify`: a restart returns when the broker is ready, or fails.
- The orchestration store gains a `queue_jobs` table and the broker keeps retirement records; earlier versions ignore both.
- Deleted and expired sessions are listed by `rootedops-github lifecycle` with what remains. Nothing is ended.
- An invalid `admission` setting is reported by `health` as `invalid` and refuses launches.

Added: `check-config`, `admission status|enable|disable`, `ping`, `lifecycle`, `end-execution`, `agentworks_reclaim.py`, and the launcher's queue operations.

Opt-in: `lifecycle.archive` (Archive revokes) and `lifecycle.terminate_residual` (end leftover processes after Archive or Delete).

## [0.1.5] - not yet released

Resource-aware admission for a shared worker host (#216, #368). Not tagged or deployed. See [release notes](releases/0.1.5.md).

Changes that apply on deployment without opting in:

- A maintenance hold also refuses task approval and launch preparation.
- A cancelled task whose session may have launched counts as active until it is seen to stop or `confirm-stopped` is run.
- The broker database gains an `admissions` table, ignored by earlier versions.

Added: `rootedops-github capacity`, a read-only reconciliation report, routing that counts one physical host once and honours stated rate-limit resets, and Dell readiness states.

Opt-in: capacity admission for the launch page and supervised waves, with deferral and `--resume`; the Dell readiness configuration.
- AgentWorks: a read-only check that branch rules and required checks match a reviewed contract ([guide](../operations/agentworks-ci-governance.md), [#370](https://github.com/RayzorDuff/RootedOps/issues/370)). It changes no rule.
- AgentWorks: worker isolation threat model, with what must be shown before worker containers are used ([#335](https://github.com/RayzorDuff/RootedOps/issues/335)).
- AgentWorks: staged 0.2.0 roadmap with the state of each open issue ([#368](https://github.com/RayzorDuff/RootedOps/issues/368)).

- AgentWorks: allow an explicit native Claude Auto permission-mode selection for supervised manifest launches; retain Accept Edits by default and record the requested mode in the approved wave receipt. A live supervised batch launched with native Auto requested; effective mode remains an operator UI check.

- AgentWorks: add a supervised operator CLI launcher for read-only smoke tests and JSON wave manifests, including device-token renewal, scoped per-job grants, pinned checkouts, readiness checks, one batch approval and durable failure/duplicate-dispatch receipts. The single read-only smoke passed on the live 0.1.2 deployment; supervised multi-job, write-capable launches ran on AgentWorks 0.1.3 and workers published draft PRs.

## [0.1.4] - not yet released

Managed lifecycle and conversational continuity (#368). Not tagged or deployed. See [release notes](releases/0.1.4.md).

Changes that apply on deployment without opting in:

- With the launch page enabled: a managed workspace cannot start an agent its host does not report ready; deleting a session revokes its assignment; a launch with no session after 30 minutes is revoked; unconfirmed token revocations are retried and reported.
- With history search in use: only the account's own conversations are indexed, and an expired login is renewed from its refresh token.

Opt-in:

- Added: automation requests from operator templates, which grant nothing until approved.
- Added: the `chat-claude-web` agent.
- Added: `review` and `remove` for ChatGPT imports.
- Added: `rootedops-github end-session`, `requests` and `clear-request`.
- Added: time zone for conversational chat ([#402](https://github.com/RayzorDuff/RootedOps/pull/402)); history search names its client ([#401](https://github.com/RayzorDuff/RootedOps/pull/401)).

## [0.1.3] - not yet released

Conversational chat, scoped history search and ChatGPT import (#368, #208). Not tagged or deployed. Nothing applies without opting in. See [release notes](releases/0.1.3.md).

- Added, **opt-in**: `chat-…` agents with no shell, file or worker tools, locked to their harness.
- Added, **opt-in**: scoped, read-only history search through a pinned Dejavu release (`agentworks-memory`).
- Added, **opt-in**: Claude subscription chat on named chat hosts, with no built-in tools. Chat works with launch enforcement set to `enforce`.
- Changed, **opt-in feature**: searching needs `--for PROVIDER` and a matching `disclose_to`; deleted or moved conversations are removed before the next search; deleted imports are not imported again.
- Added: the ChatGPT import from #211. A conversation that changed in a newer export is added as a linked revision instead of being skipped.
- Added: the guide [chat, history search and ChatGPT import](../operations/agentworks-chat.md).

## [0.1.2] - not yet released

Corrects what the first production use of 0.1.1 found (#379, #380). Not tagged or deployed. See [release notes](releases/0.1.2.md). Operator action after deploying: restart each listed worker host when it is idle.

- Fixed: the approval code exchange sends a versioned user agent and reports why it failed; `rootedops-github check-approval` tests that the token endpoint refuses an invalid code (not a live authorization), and preflight and deployment run that test.
- Fixed: the public launch page check no longer uses the default user agent and no longer blames the Compose override for every failure.
- Fixed: the rollout makes tracked mounted source readable after a `umask 077` checkout and verifies it inside the container.
- Fixed: a code-only upgrade now lists the worker hosts that need a restart.
- Added: `rootedops-workspace check`, which separates verified, unknown and failed conditions (`READY`, `UNVERIFIED`, `DEGRADED`); the launch page sends no task while anything but the not-yet-started agent process is failed or unknown.
- Fixed: a worker host is not counted as current from a record left by a process that no longer runs, as after a rollback.
- Changed: sessions and prepared checkouts get a non-personal commit identity when none is configured.
- Fixed: a failed clone says which step failed and can be retried; the launch page keeps what you typed.

## [0.1.1] - deployed 2026-12-31, not formally released

Development increment toward 0.2.0 ([#368](https://github.com/RayzorDuff/RootedOps/issues/368)). Not tagged. Deployed at `9fb3ae8a`; no browser launch completed (see 0.1.2). See [release notes](releases/0.1.1.md).

- Added, **opt-in**: [start a worker from the browser](../operations/agentworks-worker-launch.md), with separate identity-provider approvals for repository authorization and for each launch, exact-commit clones, session binding, readiness checks including a dry-run push, maintenance holds and a navigation button. Operator action to enable: identity-provider application, `/etc/agentworks/launch.json`, the launch Compose override, deploy, worker host restart.
- Changed, **applies without opting in**: managed sessions no longer load claude.ai connectors or the MCP servers of account-synced plugins. It takes effect when a worker host restarts; plugin skills and other harnesses are not covered.
- Added: `agentworks_deploy.py preflight`; launch settings the broker would refuse stop a deployment before anything changes; rollback says when the server would keep the launch page.
- Fixed: launches stay held while the first enabling deployment is running.

## [0.1.0] - 2026-12-29

Deployed to production on 2026-12-28, with a repeat deployment that changed nothing. Container workers, automatic reassignment and real-host reboot and rollback are not qualified. See [release notes](releases/0.1.0.md).

- Added: multi-repository workspaces, maintenance hold, one-command deployment with rollback, nginx boot retry, worker containers with an egress gate, cross-account reassignment, session continuation, bounded history search, legacy workspace retirement, project-wide closure-readiness report with approved batch closure, check monitor, publication handoff verifier, release manifest and installed stamp, `rootedops-github grant`.
- Changed: the Dell watchdog stops sustained paging even while a run progresses; a failed or stalled session no longer counts against a model.
- Added: deployment fails when the GitHub App installation does not cover an authorized repository or scope.
- Added: deployment backs up Omnigent and proves the dump restores before changing anything.
- Added: `rootedops-github health` separates permissions registered on the App from those accepted on the installation, and names the remedy for each gap.
- Changed: each container worker needs its own host ID (`AI_*_HOST_ID`).
- Fixed: the rollout's `restore-check` could start restoring against PostgreSQL's temporary initialisation server and fail.
- Fixed: the one-command rollback now rolls back a completed Omnigent rollout; before, it was refused for want of a receipt.
- Fixed: workspace retirement reports a directory it cannot read instead of failing the whole run.
- Fixed: recovery and inventory no longer treat other processes' sockets as open files in a workspace.
- Changed: `authorize-repo` adds access instead of replacing it. Operator action: use `withdraw-repo` or `--replace` to narrow, and reinstall the broker.

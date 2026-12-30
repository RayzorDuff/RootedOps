# AgentWorks changelog

AgentWorks has its own version, separate from RootedOps `VERSION` and `vX.Y.Z` tags. The number is in `config/agentworks/VERSION`; each release has notes in [releases](releases/). The first AgentWorks release ([#333](https://github.com/RayzorDuff/RootedOps/issues/333), 2026-12-26) was not numbered and stays that way.

While the major number is 0: a **patch** fixes behaviour and needs no migration step; a **minor** release changes behaviour, configuration, a stored format or the upgrade steps. Every entry that needs an operator action says so.

## [Unreleased]

- Added: [start a worker from the browser](../operations/agentworks-worker-launch.md) with one signed approval, scoped assignment, exact-commit clones, session binding and readiness checks before the task is sent ([#368](https://github.com/RayzorDuff/RootedOps/issues/368)). Operator action to enable: identity-provider application, broker `launch` section, broker reinstall, worker host restart and the launch Compose override. Without them nothing changes.
- Changed: managed sessions no longer load claude.ai connectors. Operator action: reinstall the broker and restart worker hosts; plugin-provided MCP servers need separate review.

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

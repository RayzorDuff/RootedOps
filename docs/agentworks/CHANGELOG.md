# AgentWorks changelog

AgentWorks has its own version, separate from RootedOps `VERSION` and `vX.Y.Z` tags. The number is in `config/agentworks/VERSION`; each release has notes in [releases](releases/). The first AgentWorks release ([#333](https://github.com/RayzorDuff/RootedOps/issues/333), 2026-12-26) was not numbered and stays that way.

While the major number is 0: a **patch** fixes behaviour and needs no migration step; a **minor** release changes behaviour, configuration, a stored format or the upgrade steps. Every entry that needs an operator action says so.

## [0.1.0] - unreleased

Release candidate. Not tagged, not deployed and not live qualified. See [release notes](releases/0.1.0.md).

- Added: multi-repository workspaces, maintenance hold, deployment command, nginx boot retry, isolated worker containers, check monitor, publication handoff verifier, release manifest and installed stamp.
- Changed: `authorize-repo` adds access instead of replacing it. Operator action: use `withdraw-repo` or `--replace` to narrow, and reinstall the broker.

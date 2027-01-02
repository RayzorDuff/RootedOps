# AgentWorks session retirement

An [AgentWorks](../specifications/agentworks.md) decision. Approved by the operator on 2027-01-01 for supervised production acceptance ([#368](https://github.com/RayzorDuff/RootedOps/issues/368), [#212](https://github.com/RayzorDuff/RootedOps/issues/212), [#331](https://github.com/RayzorDuff/RootedOps/issues/331)).

## Context

Omnigent 0.24.0's Archive stops a session's runner on a best-effort basis. Detached processes survive it, and the AgentWorks assignment and GitHub leases stay usable until they expire. Worker accounts are shared between sessions, so a process cannot be attributed by account or name.

## Decision

- Archive ends session execution and revokes the assignment and its leases.
- The broker may end residual processes only when ownership is positively established and verified again immediately before each signal. Other sessions, assignments and shared infrastructure are not touched.
- Archive should ultimately reclaim the managed workspace while keeping unpublished work, recovery evidence and the conversation.
- Unarchive restores no authorization.
- Capacity admission is turned on after supervised production acceptance. The initial estimates are provisional.

## Consequences

- Both behaviours are broker settings that ship off, so that deploying changes nothing until acceptance.
- In 0.1.6 reclamation is an approved command; automatic reclamation is not built.
- Ownership by environment marker and workspace is cleanup, not isolation ([#335](https://github.com/RayzorDuff/RootedOps/issues/335)).
- The native Omnigent interface stays the only session interface.

# AgentWorks conversation isolation

An [AgentWorks](../specifications/agentworks.md) decision for 0.1.7 ([#368](https://github.com/RayzorDuff/RootedOps/issues/368), [#335](https://github.com/RayzorDuff/RootedOps/issues/335), [#208](https://github.com/RayzorDuff/RootedOps/issues/208)). **Proposed:** implemented and tested with synthetic identities; not activated on any installation. Activation needs operator approval and new worker identities.

## Finding

Production testing showed all three worker accounts listing the same Omnigent projects and reading items of the same imported conversation, whatever Dejavu disclosure said.

Omnigent 0.24.0 authorizes by signed-in identity, on the server, for every session route. A session is readable by its owner, by identities it was shared with and by administrators. The exposure follows from how hosts were signed in:

1. `omnigent host` and its runners authenticate with the login stored by `omnigent login`.
2. The installation procedure had each worker account sign in as the operator.
3. A host launches only its owner's sessions, and the runner it starts acts as that owner: its session tools (`sys_session_list`, `sys_session_get_history`, `sys_session_message`) and any process able to read the account's token have the operator's full access.

A runner also trades its tunnel binding token for a token of its session's owner. That needs no login and does not depend on the cookie secret, so a token saved from an earlier operator-owned session would keep yielding operator tokens after every login had been replaced. The acceptance test reproduces this too.

So each worker *was* the operator. The acceptance test reproduces this with an agent's own history tool. Dejavu settings limit what the search program indexes, not what the login can fetch.

## Threat model

Asset: conversation content, titles, projects, attachments and comments, including imported personal, family, nonprofit and business history.

Adversary: anything running in a worker account, including a model following instructions found in an issue, web page or repository. It is assumed to read every file of its account and to call the Omnigent API directly.

| Path | Control in `enforce` |
| --- | --- |
| Direct API, SDK, CLI or session tool as the worker | Upstream per-identity authorization |
| A worker host signed in as the operator | Sessions with tools launch and run only under a worker identity on a worker's host |
| A worker identity made an administrator | Refused everything |
| A `__public__` share, old or new | Gives nothing; new ones by the operator are refused |
| A worker sharing onward | Workers cannot change permissions |
| A copied operator token or refresh grant | Ended by rotating the server's cookie secret (activation step) |
| A saved runner binding token | Refused unless its session may execute and that session's host is connected |
| Provider-host mix-up for chat | Refused before the session exists |

Not covered: sessions **within one worker identity** can read each other; the server administrator, database and backups see everything; content already sent to a model provider or written to a worker account's files and search indexes stays there; a Linux account that can read another account's files can take its login; what a worker was legitimately shown it can repeat elsewhere.

## Decision

- One non-administrator Omnigent identity per worker Linux account. The operator's login is never placed on an account that runs development work.
- The server enforces it (`rootedops_isolation`): a session with tools needs a worker owner and a worker host. The operator's own hosts run only rendered chat agents, which have no shell or file tools.
- Operators get manage access to what worker identities own, through Omnigent's own sharing, so they can find, search and continue it.
- Assignment context is an explicit read share of one conversation to one worker identity, which the operator can revoke.

## Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Dejavu disclosure, client filtering, prompts, proxy rules | Not boundaries: the token still reaches the API |
| Keep operator-owned hosts and filter requests by session | 0.24.0 has no session-scoped credential; a runner's token is the owner's |
| Register worker hosts with managed-host launch tokens | The runner token still acts as the host's owner |
| Patch host ownership so the operator can launch on a worker's host | Widens upstream authorization in many places. Deferred until it can be reviewed on its own |
| Several identities in one Linux account | One account reads all of its own logins |

## Consequences

- After activation the operator's identity **cannot start or relaunch development sessions**. Sessions are created by the worker identity (a browser profile signed in as it, or a device-grant token it approved). Sessions the operator created on worker hosts before activation keep their history but no longer execute.
- Conversations with tools cannot be filed into the operator's projects by the operator's sharing grant alone; Omnigent files sessions only for their owner.
- The chat host needs its own Linux account with no development work.
- Per-assignment isolation inside one identity waits for upstream session-scoped credentials or one identity per assignment.

# Worker isolation threat model

What an AgentWorks worker could reach if its session went wrong, what stops it, and what has to be shown before the isolation in [#335](https://github.com/RayzorDuff/RootedOps/issues/335) is relied on. Setup is in the [isolated workers guide](../../operations/agentworks-workers.md); credentials are in the [GitHub App broker guide](../../operations/omnigent-github-app.md).

Nothing here authorizes a migration. Production workers run as ordinary Linux accounts on the production host. Worker containers exist, are off, and have been exercised only in CI.

## Who and what

A session is treated as able to run any command its account can. It need not be malicious: on 2026-12-25 a recovery test run by a worker fenced live commerce on the production host ([#334](https://github.com/RayzorDuff/RootedOps/pull/334)). Other causes are instructions hidden in an issue, web page or dependency, a harness defect, and an operator choosing too wide a scope.

Worth protecting, in this order:

1. Production services, databases and customer, employee and banking data.
2. The GitHub App key, provider sign-ins and identity provider access.
3. The default branch, CI and releases of every repository.
4. Other workers' sign-ins, unpublished work and conversations.
5. Capacity the production services need.

## Three arrangements

- **A. Host accounts** (today): one Linux account per worker, on the production host.
- **B. Containers**: one container per worker account, on the same host.
- **C. Separate machine**: B, on a VM or host that holds no production data.

| Threat | A | B | C |
| --- | --- | --- | --- |
| Privileged command on production services | Only the absence of `sudo` and of Docker group membership | No `sudo`, systemd or Docker socket in the container | Nothing of production is there |
| Read production files | File permissions, which must be right on every path | Only the account's own listed directories are mounted | As B |
| Reach host-local services (databases, inference tunnel, admin ports) | **Not prevented** for anything listening on loopback without its own authentication | Internal network; egress refuses private and loopback addresses | As B |
| Read another worker's files or sign-ins | File permissions and shared mounts. A permissive shared mount has already exposed unrelated data ([#212](https://github.com/RayzorDuff/RootedOps/issues/212)) | Not mounted | As B |
| See another worker's processes | Command lines are visible unless `/proc` is restricted | Own processes only | As B |
| Use another account's GitHub access | Broker identifies the caller by kernel user ID | Same | Needs a design: the broker socket is local |
| One session using another's access **in the same account** | **Not prevented** | **Not prevented** | **Not prevented** |
| A session reading its own account's provider sign-in | **Not prevented** | **Not prevented** | **Not prevented** |
| Send data out | **Not prevented** | Allowlisted destinations only; those can still receive data | As B |
| Exhaust memory, CPU or processes | No per-worker limit in this repository's host units | Limits set in Compose | Cannot affect production |
| Kernel escape | Full host | Full host | That machine only |
| Merge or change the default branch | Branch rules, if they apply to the App | Same | Same |

B removes accidents and most reach. Only C protects production from the kernel and from capacity. Nothing here separates two sessions of one account, so **work that must be kept apart needs its own account** in every arrangement.

## Rules

- Never give a container `privileged`, `SYS_ADMIN`, an unconfined seccomp or AppArmor profile, the host's process namespace or the Docker socket to make a harness work. Leave that harness on its host account instead.
- A prompt, a session title, a project grouping and an Omnigent sign-in are not boundaries.
- Shared storage is mounted only for the service that needs it. Workers get none by default.
- Destructive tests need a disposable host and must refuse to run anywhere else.
- Confidential data of different owners does not share a worker account.

## What is shown, and what is not

CI checks arrangement B on a disposable runner with synthetic homes and a real broker (`scripts/agentworks_worker_acceptance.py`): own account only, no capabilities or privilege escalation, no Docker socket, `sudo` or systemd, other homes and processes absent, no direct network, private addresses and unlisted hosts refused, broker state unreadable, and another worker refused an assignment that is not its own.

Still to be shown before B is used for real work:

| # | Show | Where |
| --- | --- | --- |
| 1 | The commerce fence that caused the incident, attempted from a worker, changes nothing | Disposable host with stand-in units |
| 2 | Reaching memory, CPU and process limits in one worker leaves another and the host responsive | Disposable host |
| 3 | A worker is rebuilt from its directories with unpublished work intact | Disposable host |
| 4 | Each harness signs in, asks for approval and is refused outside its workspace | Test host, one account at a time, operator present |
| 5 | Returning to the host account loses nothing and never runs both at once | Test host |

Also for A, which stays until then, an operator should confirm on the host: `/proc` visibility between accounts, permissions of home directories and shared mounts, which loopback services accept unauthenticated connections, and limits on the worker accounts' services.

## Recommendation

1. Keep A for supervised work on public or non-confidential repositories, and close the items above.
2. Show 1 to 3 in CI. They need no sign-in and no production access.
3. Qualify B on a test host, Claude Code first. Codex, Antigravity and Omnigent's own SDK agents depend on `bwrap`, which does not start there.
4. Decide on C before any unattended or confidential work. It needs an authenticated way to reach the broker from another machine; until that is designed and reviewed, C is not available.

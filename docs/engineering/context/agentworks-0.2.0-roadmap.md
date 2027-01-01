# AgentWorks 0.2.0 roadmap

Order of the remaining work for [#368](https://github.com/RayzorDuff/RootedOps/issues/368), as of 2027-01-01 at `e77dbc3c`. The issues hold the requirements and stay authoritative; the [specification](../specifications/agentworks.md) defines the subsystem.

"Built" means merged with synthetic tests. It does not mean deployed or accepted.

## Where it stands

| Version | State |
| --- | --- |
| 0.1.3 | Deployed, according to [#400](https://github.com/RayzorDuff/RootedOps/pull/400), which ran supervised launches on it. Not tagged; its changelog entry still says it is not released |
| 0.1.4 | Merged ([#430](https://github.com/RayzorDuff/RootedOps/pull/430)). No deployment recorded |
| 0.1.5 | Merged ([#444](https://github.com/RayzorDuff/RootedOps/pull/444)); deployed, as reported by the operator. Enabling admission and measuring its limits is not recorded as accepted |
| 0.1.6 | Draft [#445](https://github.com/RayzorDuff/RootedOps/pull/445), owned by a separate worker: admission activation, opt-in Archive revocation, reclamation and a queue that outlives one wave. Not merged or deployed; at `a19ed563` it merges cleanly with `main` and its checks pass |

Wave report export ([#446](https://github.com/RayzorDuff/RootedOps/pull/446)) is merged; a native action is tracked in [#447](https://github.com/RayzorDuff/RootedOps/issues/447). The 0.1.5 entries under "Still open" below now mean live acceptance.

| Issue | Built | Still open |
| --- | --- | --- |
| [#212](https://github.com/RayzorDuff/RootedOps/issues/212) workspaces | Exact-commit clones, managed checkouts, guarded cleanup | Start from Omnigent's own New session; multi-repository checkpoints; storage isolation |
| [#317](https://github.com/RayzorDuff/RootedOps/issues/317) GitHub access | Broker, scoped leases, renewal, revocation and its retry | Live write, denial, expiry and revocation on all three accounts |
| [#318](https://github.com/RayzorDuff/RootedOps/issues/318) issue work | Intake, acceptance, archive, automation requests that wait for approval | Lifecycle record for launched work; grouped workstreams; live run to completion |
| [#331](https://github.com/RayzorDuff/RootedOps/issues/331) maintenance | Hold, drain report, deployment that uses both | 0.1.5; drain after a task is completed while its session still runs; stopping sessions; one coordinated window |
| [#216](https://github.com/RayzorDuff/RootedOps/issues/216) routing | Dry-run recommendation, quota reservations, handoff without replay | 0.1.5; a durable queue beyond one wave; measured concurrency; sponsorship policy before closure |
| [#281](https://github.com/RayzorDuff/RootedOps/issues/281), [#286](https://github.com/RayzorDuff/RootedOps/issues/286), [#299](https://github.com/RayzorDuff/RootedOps/issues/299) providers | Usage collector, Dell probe and campaign, free-provider registry, repeatable rollout | 0.1.5; live provider canaries; Dell qualification and recovery. Team allowance has no supported query and stays unknown |
| [#210](https://github.com/RayzorDuff/RootedOps/issues/210) recovery | Control plane capture and isolated restore | What to capture of worker and launch configuration; worker restore; real bundle check |
| [#335](https://github.com/RayzorDuff/RootedOps/issues/335) isolation | Worker containers, off, tested in CI | The open list in the threat model ([#440](https://github.com/RayzorDuff/RootedOps/pull/440)); harness qualification; separate machine decision |
| [#370](https://github.com/RayzorDuff/RootedOps/issues/370) CI rules | Exact-commit monitor; contract check in [#436](https://github.com/RayzorDuff/RootedOps/pull/436) | Operator's choice of required checks; other repositories |
| [#362](https://github.com/RayzorDuff/RootedOps/issues/362) browser | Launch page run with a stand-in browser | Decision on worker browsers; real browser lifecycle run |
| [#332](https://github.com/RayzorDuff/RootedOps/issues/332) succession | CI monitor moved | AppArmor profile, credential isolation test, request pacing, retirement evidence |

## Stages

Each stage is its own reviewed increment. A later stage may be developed early, but is not accepted before the gate ahead of it.

| Stage | Work | Gate to pass |
| --- | --- | --- |
| 1. Accept what exists | Deploy 0.1.4; correct the released state of 0.1.3; live checks for #317, #379 and #380 | Operator: scoped write, denial, revocation after Delete, and expiry seen on each account |
| 2. Safe admission (0.1.5, then 0.1.6) | Host admission, hold and drain | CI passes; the operator turns admission on separately, runs its supervised acceptance and replaces the unmeasured limits with measured ones |
| 3. Supervised queue | Built in draft 0.1.6 (#445), operator-run. A durable, finite, approved list of jobs, across waves and manual starts, runs as capacity frees | Operator-approved synthetic jobs on isolated capacity, then real ones with a person present |
| 4. Recovery and isolation | #210 capture and restore, #335 items 1 to 3, #331 full window | Restore on a test host with no production runner, schedule or token becoming active |
| 5. Browser and mobility | #362 real browser run; move work between accounts and harnesses | Unpublished work survives every move; old access ends first |
| 6. Release | #370 required checks, #332 retirement, sponsorship policy, notes | Operator accepts and tags 0.2.0 |

Unattended starts are not in 0.2.0 unless the operator adds them. They would need stages 3 and 4 and, for confidential work, a separate machine. Omnigent 0.24.0 has no hook before a session starts. It does have an agent-run, polled GitHub trigger, which [#445](https://github.com/RayzorDuff/RootedOps/pull/445) assessed: it cannot yet drive a managed worker, and needs one server-side action per match that records an approval-gated request. [#444](https://github.com/RayzorDuff/RootedOps/pull/444) holds the notes on upgrading to 0.27.0.

Integration order: #445 first, once its owner releases it for review; then #436, #440 and #441, keeping every changelog and index entry.

## What the queue must never do

These hold for any implementation, and a change that breaks one is refused in review.

- Approval of a list fixes its jobs, order, scope and expiry. It grants no repository access: each launch still gets its own plan, approval and lease from the broker.
- A launch whose outcome is unknown stops that job until a person settles it from Omnigent's records. It is never sent again by a timer, restart or retry.
- Only accepted work satisfies a dependency. A worker's report, a pushed branch, an ended session, an expired lease or a closed issue does not.
- Room is released when the session and its processes are seen to have ended, not when the task is marked finished or cancelled.
- Missing, stale or unknown allowance and capacity readings defer the job.
- A hold stops every step that leads to a launch, including approval and preparation.
- One job per branch and per exclusive resource. A changed issue sends its job back for review.
- No paid fallback, no second scheduler or task store, and no merge, deployment or issue closure.

## Decisions needed from the operator

1. Which of the five proposed checks to require on `main` ([#436](https://github.com/RayzorDuff/RootedOps/pull/436)).
2. Whether workers get a browser (#362).
3. Which uncaptured worker and launch files are backed up, and which are rebuilt (#210).
4. Whether unattended or confidential work is wanted, which decides the separate machine (#335).
5. The sponsorship policy that closes #216.

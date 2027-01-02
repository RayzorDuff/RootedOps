# Host capacity, admission and reconciliation

Part of [AgentWorks](../engineering/specifications/agentworks.md). All worker accounts on one machine share its CPU, memory and disk. This guide shows how to see that capacity, how to make launches wait for it, and how to compare it with sessions and assignments.

The values in [`config/agentworks/capacity.json`](../../config/agentworks/capacity.json) are conservative starting estimates, not measurements. Admission is **off** until you turn it on.

## See what the host is doing

Run as an operator account:

```bash
rootedops-github capacity
```

This reads `/proc`, cgroup limits and filesystem statistics once. It changes nothing and loads nothing. The output shows:

| Field | Meaning |
| --- | --- |
| `observation` | vCPUs, CPU use, load, available memory, swap and current paging rate, CPU, memory and I/O pressure (PSI), disk and inodes, and worker processes grouped by session |
| `telemetry_problems` | What is stale, missing or could not be attributed. While this is not empty, nothing is admitted |
| `pressure` | Limits the host is over now |
| `admissions` | Capacity already reserved or in use |
| `admissible_now` | How many more of each workload class each account would get |
| `enforced` | Whether launches are gated |

High swap **occupancy** is only a note. Swap keeps pages after pressure ends. Active paging, pressure and low available memory defer a launch.

Process command lines and environments are never shown.

## Turn admission on

1. Copy the policy and adjust it: `sudo install -D -m 0644 config/agentworks/capacity.json /etc/agentworks/capacity.json`
2. Check the current configuration: `sudo rootedops-github check-config`
3. Preview with `sudo rootedops-github admission enable`, then, when no launch is in progress, apply with `sudo rootedops-github admission enable --apply`.
4. Check `rootedops-github health` reports `"admission": "enforced"`, and `rootedops-github capacity` has no `telemetry_problems`. While it has any, every launch is deferred.

The preview shows `on_disk` and `running`. If they differ, any restart applies the file.

`--apply` keeps the previous file as `config.json.previous`, restarts the broker and waits for it. If it does not become ready with the expected setting, the previous file is restored and the broker restarted. Assignments and credential enforcement are unaffected either way.

Once on, the [launch page](agentworks-worker-launch.md) and [supervised waves](#supervised-waves) reserve capacity before granting access. A launch that does not fit is refused with the reasons and nothing is granted. Manual `rootedops-github assign` and `grant`, and sessions started directly in Omnigent, are **not** gated. Their processes are still measured.

To turn it off: `sudo rootedops-github admission disable --apply`.

If a command says the broker socket is missing or refuses connections, see `sudo systemctl status rootedops-github-broker`, `sudo journalctl -u rootedops-github-broker -n 50` and `sudo rootedops-github check-config`.

### The policy

| Setting | Default | Meaning |
| --- | --- | --- |
| `reserve` | 1.5 vCPU, 3 GiB memory, 20 GiB disk, 10% inodes | Kept for production services and the operator |
| `limits` | CPU PSI 20, memory 5/1, I/O 5 (`avg60` %), paging 500 pages/s | Above any of these, new work defers |
| `workloads` | `light`, `development`, `heavy` | Estimated CPU, memory, disk, inodes and exclusive locks for one worker |
| `ceilings.unsettled_admissions` | 2 | Workers admitted but too new to show in measurements |
| `ceilings.host_sessions`, `account_sessions`, `harness_sessions` | unset | Optional hard limits |
| `admission.unstarted_ttl_seconds` | 1800 | A reservation with no session or process lapses |
| `admission.warmup_seconds` | 600 | After this, a running worker is measured instead of estimated |
| `admission.cooldown_seconds` | 120 | Pause after a refusal for pressure |

A maintenance hold (`rootedops-github hold-launches`) also defers every admission.

A reservation is released when it lapses unused, or when its assignment has ended and no process remains. Reservations survive a broker restart. State restored to another machine releases all of them.

## Supervised waves

The [operator CLI launcher](agentworks-worker-launch.md#operator-cli-wave-manifests) accepts three optional keys on each job:

| Key | Meaning |
| --- | --- |
| `workload` | `light`, `development` (default) or `heavy` |
| `priority` | `low`, `normal` (default), `high` or `urgent`. Higher goes first |
| `after` | IDs of jobs in the same wave that must be finished first |

```bash
python3 scripts/omnigent_cli_smoke.py --manifest wave.json            # preview; reserves nothing
python3 scripts/omnigent_cli_smoke.py --manifest wave.json --apply    # reserve, then launch what fits
python3 scripts/omnigent_cli_smoke.py --manifest wave.json --status   # what the receipt proves
python3 scripts/omnigent_cli_smoke.py --manifest wave.json --resume --done JOB --apply
```

Jobs that do not fit are recorded as `deferred`, and jobs with unfinished dependencies as `waiting_dependency`. `--resume` launches only those, after a new preview and approval. `--done` is your confirmation that a dispatched job is finished; nothing infers it. A job that reached provisioning and did not finish is never retried automatically.

If Claude has reported exhaustion or a rate limit, pass `--failures events.json` to hold the wave:

```json
[{"worker_id": "ai-rooted/claude-native/sonnet", "code": "usage_limit_reached", "reset_at": "2027-01-02T08:00:00Z"}]
```

## Reconcile sessions, processes and access

```bash
python3 scripts/agentworks_reconcile.py --token-file ~/.config/rootedops/omnigent-client.token
```

The report keeps apart the native session, running processes, assignment, live credential, admission and task record. An open assignment is not a running worker, and an empty task store does not prove that native work stopped. Each finding suggests an action for you to decide on. The report never revokes, stops or deletes. It does not check workspaces for unpublished work.

## Supervised acceptance

Do this once on the production host before relying on the limits. It uses ordinary supervised work, not a load test.

1. Record `rootedops-github capacity` while no worker runs. This is the baseline.
2. Turn admission on with the defaults.
3. Preview a wave of three small synthetic, read-only jobs. Confirm that the third is deferred and that `capacity` shows no reservation.
4. Apply it. Confirm two launches, one `deferred` job, and the two admissions `started`.
5. During the run, check production services respond, and record `capacity` every few minutes: pressure, paging and available memory.
6. Resume the deferred job. Confirm it launches once.
7. Finish and revoke the assignments. Confirm the next admission releases them.
8. Adjust estimates and ceilings from what you recorded, and note the values with the commit ID.

Stop if production responsiveness degrades. Do not add concurrency on the strength of one quiet run.

## Backup and rebuild

| State | Location | Recovery |
| --- | --- | --- |
| Admissions | Broker database | Temporary. Released if restored to another machine |
| Capacity and Dell policy | `/etc/agentworks/` | Operator settings without secrets. Recreate from the repository examples and your record of changes |
| Wave receipts | `~/.local/state/rootedops/omnigent-cli/` of the operator | Keep with the operator's files; without one a wave cannot be resumed |
| Observations | Not stored | Measured again |

Nothing is launched or replayed by a restore.

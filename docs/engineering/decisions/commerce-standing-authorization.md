# Commerce standing authorization

Status: implemented; production enrollment is an operator action.

## Context

Commerce units are static and wait for authorization files in `/run/rootedops`. That stops financial, inventory, email and carrier workers after a restore, but it treated every reboot like one: after routine provider maintenance the shop stayed without checkout tax, order admission and stock publication until an operator approved every component again.

## Decision

An operator enrolls an installation once. A private root-owned record in `/var/lib/rootedops-commerce` holds, per component, the digests of its policy, projected settings, private files and authorization, the databases it reaches and whether each unit should run. The existing deployment command owns this record; `activate`, `rollback`, the catalog cutover and in-place upgrades keep it current.

`rootedops-commerce-resume.service` is the only unit that starts commerce at boot. It rebuilds the runtime files from their sources, never from a copy of `/run`, passes them through the same activation checks as an operator, and compares the result with the recorded digests. It is a oneshot that ends when everything approved runs. `rootedops-commerce-observe.service` notes plain `systemctl` pauses at shutdown.

| State | Result after boot |
| --- | --- |
| No record | nothing starts |
| Other operating system installation (`/etc/machine-id`) or machine (hardware serial, else network hardware) | nothing starts |
| File `fenced` present | nothing starts and nothing can be activated until a reviewed `enroll` |
| Policy, setting, private file or database differs; database position is behind the recorded one | that component stays off |
| Docker, a database or WordPress is not ready, or a backup or deployment holds the lock | wait and retry, at most five minutes apart |
| Component held, or its upgrade was interrupted | that unit stays off |

This is host lifecycle for workers that already exist. It moves no business data between applications, so the n8n orchestration rule of the [integration architecture](../specifications/integration-architecture.md) does not apply, and it adds no recurring worker.

## Alternatives

- `WantedBy=` on each worker unit would also start restored and copied hosts, and would skip the comparison with the approved policy.
- A persistent copy of `/run/rootedops` would keep secrets twice and bring back stale approvals.
- An automatic enrollment during the upgrade would turn an installation into an approval.

## Consequences

- The record is not part of any backup, so a recovered host needs new approvals.
- Workers keep their own idempotency. The resume service adds none and relies on systemd to run one instance of each unit.
- An older image of the whole disk on the same machine looks like the original at boot, except where a database outside that image is ahead. The operator creates the `fenced` file first.
- A plain `systemctl stop` is lost if power fails before an orderly shutdown; `hold` is durable at once.
- A database that was restored in place without a fence and then wrote more than before the restore cannot be recognized. Restore procedures fence first.
- Changing machine hardware identity or replacing a database server requires a new enrollment.

# ERPNext image recovery and platform upgrade

Scope: what isolated CI shows for [#369](https://github.com/RayzorDuff/RootedOps/issues/369), and what still needs a real host or an operator. All data is synthetic. Nothing here is production acceptance. Procedure: [ERPNext application upgrades](../../operations/erpnext-deployment.md).

## Platforms tested

| Suite | Platform |
| --- | --- |
| Payroll acceptance, `recorded` | `frappe/erpnext:v16.13.0`, HRMS `be4178aa`, Employee Self Service `e1304175`: recorded on production |
| Payroll acceptance, `pinned` | The clean-installation pins in `scripts/host_recovery.py` |
| Image parity, through `393489c4` | The floating `version-16` tag. On 2027-01-01 that was Frappe 16.69.1, ERPNext 16.64.2, HRMS 16.62.1, **not production's platform** |
| Image parity, from the change that adds this record | The recorded production platform |

The versions production runs now must be read on the host with `scripts/erpnext_image_parity.py report`.

## Recovery

| Requirement | Evidence | Open |
| --- | --- | --- |
| Recreate all six services without repair | Image parity: forced recreation, a lost apps volume rebuilt from the image, backup restore, rollback and forward, compared by file hash | A real host with restored data |
| Imports and jobs | Same suite: app imports and a finished job on the `short` and `long` queues | A scheduled job observed to run; only the scheduler service is checked |
| Payroll | Payroll acceptance on the release image after recreation: lifecycle, worker and browser finalization | Restored historical payroll |
| Commerce | `rootedops_commerce` tests on the services with the rebuilt apps volume | Restored receipts and orders |
| Assets and websocket | Image parity requires Frappe and ERPNext files and a websocket handshake through the frontend, and reports the other four apps | **Gap, below.** A browser session |
| Every persistent volume and image captured | Capture refuses a mount it cannot place. `tests/test_host_recovery.py` checks every volume declared in `docker/docker-compose.yml` and the image identity of every ERPNext service | Volumes that exist only on the host; an independent restore |

### Gap: app assets on the recorded platform

On `frappe/erpnext:v16.13.0`, recreated services have no `sites/assets/hrms` ([run 53117825440](https://github.com/RayzorDuff/RootedOps/actions/runs/53117825440)). HRMS loads `hrms.bundle.js` and `hrms.bundle.css` on every desk page.

That image declares `sites/assets` as a volume, so each container gets its own. The links `erpnext-configurator` and the bootstrap create stay in their own containers' volumes, and they never covered HRMS or Employee Self Service. Newer images keep assets in the image instead, which is why runs on the floating tag did not show it. Production can differ: Compose keeps these volumes when it recreates a container, but not when the container is removed first. Check on the host, read-only, before removing any ERPNext container.

Choosing the remedy belongs to the platform work: assets built into the image for all six apps, or a shared volume, which [#239](https://github.com/RayzorDuff/RootedOps/issues/239) deliberately did not introduce over live mounts.

Minecraft is a bind-mounted snapshot outside full recovery, as the recovery manifest states.

## Platform upgrade

Not started; it needs separate approval. The deployment commands keep the platform as installed by design. CI does not establish:

- an upgrade of a populated site from the recorded to a newer platform, or its rollback. Older code on a migrated database is untested, and `rollback` never reverts the database;
- which tested versions to pin. The #239 candidate (Frappe 16.65.0, ERPNext 16.63.0, HRMS 16.60.3) matches none of the suites above, so it should be rebuilt on reviewed pins rather than reused. Keep its image, volume and the rollback tags until reviewed;
- balances, files, receipts and settings of all organizations after an upgrade;
- browser acceptance of Employee Self Service.

## Order of the remaining work

1. Operator: read the installed platform versions and compare them with the recorded ones.
2. Operator: approve a non-production host and its data for the restore. Persistent Test3 was not reset or used for this record.
3. Restore there, then run payroll, commerce, job and browser checks on the installed version.
4. Choose the upgrade pins, and rehearse upgrade and restore on that host. Write the runbook from that rehearsal.

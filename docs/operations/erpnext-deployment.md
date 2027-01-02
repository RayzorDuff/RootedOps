# ERPNext application upgrades

`erpnext/deploy.sh prepare|plan|apply|status|rollback` upgrades the RootedOps apps (`rootedops_payroll`, `rootedops_commerce`) as one reviewed, resumable deployment. It never upgrades Frappe, ERPNext, HRMS or Employee Self Service: the new image is an overlay on the current one. A platform upgrade is planned and authorized separately.

## App assets

The image holds the built browser files of HRMS, Employee Self Service and both RootedOps apps, including the `/hrms` and `/roster` applications (#369). Frappe's and ERPNext's files stay those of the base image. Each service copies the image's files into its `sites/assets` when it starts, so recreating containers, losing a volume or rolling back does not lose them.

`prepare` therefore needs network access to the package registry: one build stage installs the front-end dependencies locked by the installed apps and builds them. Nothing from that stage except the built files reaches the image. The build needs several gigabytes of free memory and disk.

Check what is served, at any time; this reads only:

```bash
sudo docker exec -i erpnext-frontend python3 - SITE < scripts/erpnext_assets_check.py
```

It fails on any missing or altered file. `apply` runs it as part of acceptance. An image built before this change has no list of required files, so the check fails on it and `plan` does not report it `current`. Compose carries a container's `sites/assets` over to its replacement; if you start an image by hand, run `bench --site SITE clear-cache` afterwards, because Frappe caches the list of asset file names.

Run it on the ERPNext host as the deployment user, from a clean checkout of the exact reviewed commit. It does not pull. Run `sudo -v` first.

```bash
export REV=$(git rev-parse HEAD)          # compare with the reviewed commit
sudo -v
./erpnext/deploy.sh prepare --revision "$REV"
./erpnext/deploy.sh plan
./erpnext/deploy.sh apply --confirm-plan-sha256 "PLAN_SHA256_FROM_THE_PLAN"
./erpnext/deploy.sh status
```

| Command | Changes | Does |
| --- | --- | --- |
| `prepare` | Builds two local images; uses the network for front-end packages | Finds the installed revision from the running files, checks the pinned build dependency's checksum, builds the rollback image (installed code) and the release image (target code) on the current image. |
| `plan` | Nothing | Binds the target and installed revisions, the image IDs, unexpected files and writer units into a digest. `current` means there is nothing to do; `blocked` says why. |
| `apply` | Production | Holds, drains, backs up, promotes, deploys, accepts, then releases what it held. |
| `rollback` | Production | Returns the application code to the installed revision. |

## What `apply` does

1. **hold**: records the site's maintenance and scheduler settings, then turns both holds on.
2. **fence_writers**: records which RootedOps writer timers and sockets are active, stops them and waits for running ones ([the backup fence](../../backup/commerce-timer-fence.sh)).
3. **drain**: waits until no background job is pending.
4. **backup**: takes a site backup with files, copies it out and reads it through. A backup that fails verification stops the deployment.
5. **preserve**: archives files in the running apps that are not in the installed revision.
6. **promote**, **deploy**: moves the image tag, fills the apps volume from it, recreates the services and migrates.
7. **accept**: compares file hashes in the image, volume and all six services, [checks every required asset](#app-assets), imports the apps, runs a job on the `short` and `long` queues, and runs the payroll worker check.
8. **release_hold**, **health**, **resume_writers**: restores the earlier settings, asks the site for a reply, and starts only the units that were active before. A unit disabled or masked meanwhile stays stopped.

The scheduler is checked for running its service, not for having run a scheduled job.

`n8n`, WordPress and other components are not touched. A writer you stopped yourself stays stopped; a writer this tool stopped and you only stopped again (without disabling it) is started by `resume_writers`.

## Failures and interruption

Any failed step leaves the site in maintenance mode and the writers stopped. Fix the cause and run `apply` with the same digest: completed steps are not repeated, and the holds that existed before the first attempt are the ones restored. A different plan is refused until the unfinished deployment is completed or rolled back. Repeating a completed `apply` changes nothing.

Receipts, backups and archived files are kept under `~/.local/state/rootedops/erpnext-deploy/` (set `ROOTEDOPS_ERPNEXT_STATE` or `--state-dir` to move them). They hold business data: keep them private. Nothing is pruned.

## Drift

If the running files match no reviewed commit, find out what production runs with `scripts/erpnext_image_parity.py report`, pass it as `--installed` to `prepare` and `plan`, and review the differences. `plan` stays blocked until you add `--allow-drift`; `apply` archives the changed and added files before replacing them. Uncommitted source is never deployed.

## Rollback

```bash
./erpnext/deploy.sh rollback --confirm-plan-sha256 "PLAN_SHA256_OF_THE_LATEST_DEPLOYMENT"
```

It holds again, tags the rollback image as current, fills the volume, recreates the services, clears Frappe's cache (it still holds the newer code's hooks), compares the services with the installed revision and releases the holds. **The database is not reverted.** Changes made by `bench migrate` remain; restoring the backup is a separate, reviewed [recovery](backup-and-recovery.md). If nothing was promoted, no file is replaced. Payroll email and the old Client Script remain operator decisions; see [payroll finalization](payroll-finalization.md).

## The shared deployment lifecycle

New RootedOps deployment tools follow the same contract: an exact revision, a read-only plan with a digest, an apply that needs that digest and resumes, a private receipt, holds that survive failure, and an explicit rollback that states what it cannot revert.

| Component | Entry point | Where it differs |
| --- | --- | --- |
| ERPNext apps | `erpnext/deploy.sh` (this page) | |
| Commerce release | `scripts/commerce_release.py plan, apply, verify` ([commerce](commerce.md#deploy)) | No rollback command. Run the ERPNext upgrade first; its `erpnext_app` step then reports current. |
| AgentWorks | `rootedops-agentworks` deploy, status, recover, rollback ([AgentWorks](agentworks-deployment.md)) | Approves a commit rather than a plan digest. |
| Host recovery and clean install | `scripts/deployment_orchestrator.py` ([rebuild](test3-clean-rebuild.md)) | Installs components; does not call this upgrade. |

## Public URL and PDF rendering

`ERPNEXT_PUBLIC_URL` in `.env` is the public origin, without a path. ERPNext's `host_name` is set from it with the published port always explicit (`https://erp.example.org:443`). Otherwise, with developer mode on, Frappe appends the internal webserver port 8000, and PDF rendering hangs trying to reach it through the public address. The internal `webserver_port` stays 8000.

Installation (`erpnext-bootstrap`), every `erpnext/deploy.sh` run and both restore paths set it. Recreating containers keeps the site configuration. `plan` shows the current and resulting URL. Do not set `host_name` by hand, and do not run the bootstrap of a release older than 1.8.0, which writes the value without a port.

```bash
python3 scripts/erpnext_public_url.py check    # read-only
python3 scripts/erpnext_public_url.py pdf      # backend and both workers, 60 seconds each
python3 scripts/erpnext_public_url.py pdf --salary-slip "SALARY_SLIP_NAME"   # also one real slip; sends nothing
python3 scripts/erpnext_public_url.py apply    # correct host_name
```

`pdf` passes only if a public image appears in the rendered PDF, because wkhtmltopdf can report success without it. It fails on a missing image, on exceeding the limit and on interruption. The containers must therefore be able to reach the public origin; a deployment stops, still held, where they cannot.

`rollback` returns application code only and keeps the corrected URL.

## Acceptance

The **ERPNext persistent image parity** check runs this lifecycle on disposable Docker services with synthetic data: a start from the previously installed commit with an added file, an injected acceptance failure, resume, repeat and rollback. `tests/test_erpnext_lifecycle.py` covers failed preflight, backup, promotion, migration, acceptance and health checks, interruption, drift, repeat and rollback. Neither is production acceptance. The writer fence has no timers to stop in CI, so it is exercised on a host only in production.

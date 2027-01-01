# Git-managed n8n workflow deployment

Applies to RootedOps, MushroomProcess and SignatureGate. Each repository owns its workflow exports; RootedOps owns shared deployment tooling. Git is the reviewed definition source, n8n the execution and inspection interface. See #303 for generalization work.

## Current supported procedure

The catalog installer was accepted in production on 2026-12-21 UTC. From the reviewed RootedOps checkout:

```sh
sudo python3 scripts/install_n8n_workflows.py --dry-run
sudo python3 scripts/install_n8n_workflows.py
```

Review IDs, problems, installed and previously_active before importing. Confirm imported=true and active_now=false afterward. Independently verify publication state in the editor. The default mode's catalog validation rejects credential bindings, active exports and certain node types. Application repositories whose exports carry credential references use project mode, below.

Publish dependencies before callers. Production n8n rejected publication of Catalog Item Groups until Catalog Run Outcomes was published. The required catalog sequence is Outcomes (RoCatOutcomes001), Item Groups (RoCatMetadata001), then Requests (RoCatRequests001) only after separate operator authorization and acceptance. Outcomes has a sub-workflow trigger, not an independent schedule. Publishing a workflow is not authorization to enable its downstream writer.

## Project workflows (SignatureGate)

```sh
python3 scripts/install_n8n_workflows.py plan --sudo-docker --project-workflows ../SignatureGate/n8n/workflows
python3 scripts/install_n8n_workflows.py install --sudo-docker --project-workflows ../SignatureGate/n8n/workflows --state-dir PRIVATE_DIR
```

Git owns the definition; the installation owns identity. Only installed workflows are updated: an absent one is skipped (the Airtable and PGSQL inventory families are alternatives) unless `--create REPOSITORY_ID` names it, and it is then left unpublished. Credential bindings and webhook IDs come from the installed node with the same name and type. A renamed or new node that needs a credential, or a workflow installed under another ID, stops the plan until the private `--mapping` file supplies it. The same name is never installed twice.

`plan` lists the nodes whose definition differs. **Read them before approving:** a change made only in the n8n editor appears there and will be replaced. `install` writes a private rollback export of each replaced workflow, records what was published, imports, and publishes exactly those again. After an interruption run the same command with the same `--state-dir`.

The coordinated deployment runs this as `signaturegate-n8n` when `deploy-plan` gets `--sg-n8n-container n8n` (and `--sg-n8n-mapping FILE` if needed).

## Installed n8n version and restarts

Production runs n8n **2.16.1** (`n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2`). The two qualified versions differ in one way that matters here:

| | 2.16.1 (installed) | 3.7.9 |
| --- | --- | --- |
| CLI publish | Written to the database only; a webhook the instance has not registered is not served until restarted (one still registered answers again at once) | Applied to the running instance |
| CLI unpublish | Webhook requests are refused at once, but **schedules keep firing until a restart** (measured: 4 runs of a 3-second schedule in 12 seconds) | Applied to the running instance, schedules included |
| Updating a published project workflow | Needs `--restart-n8n` (`--sg-n8n-restart` for `deploy-plan`) | No restart |

The restart is `docker restart -t 60` on the n8n container, once, after publication. It interrupts **every** workflow on that instance for the time n8n takes to start, so include it in the approved window. Without the option, an update of a published workflow is refused before anything changes; pass it on `plan` too, where it changes nothing. The catalog `publish` and `unpublish` commands have the same limitation on 2.16.1 and report `restart_required: true` unless the restart is allowed. Readiness does not prove webhooks are registered: smoke-check them afterwards.

The writer fence restarts n8n twice on 2.16.1: after unpublishing, to drop timers and triggers still held in memory, and after republishing, without which nothing is served. Draining happens before the first restart, and a failed drain leaves the record for a rerun.

`SignatureGate coordinated deployment` runs both versions, pinned by digest, and records the image identity and reported version in its job summary.

`docker/docker-compose.yml` still names `n8nio/n8n:latest`, so recreating the container could change version. Pinning it is a separate reviewed change.

### Operations that restart the shared instance (2.16.1)

| Operation | Restarts | Without the restart |
| --- | --- | --- |
| SignatureGate migration deployment (writer fence) | Two: stopping and resuming writers | Refused before anything changes |
| Update of published SignatureGate workflows, no migration | One | Refused before anything changes |
| Catalog `publish` or `unpublish` (`--restart-n8n`) | One per command | Reports `restart_required`; the change is only partly applied |
| `commerce_release.py` catalog workflow publication and fence | **Not handled** | It passes no restart option: republished workflows may not be served, and fenced schedule-triggered catalog workflows keep firing until n8n is restarted |

Each restart affects every application using this instance, not only the one being deployed: webhooks are refused and schedules do not run while n8n starts, and executions still running after the 60-second stop timeout are cut off. Only SignatureGate executions are drained first. List the installed active workflows and their triggers from the installed-application inventory, choose a quiet window, and check senders that do not redeliver.

## Required upgrade and recovery safeguards

Before replacing existing workflows, inventory IDs, ownership, credential references, dependencies, current draft and published versions and trigger state. Retain private rollback exports, drain executions and coordinate downtime. Never duplicate by name or commit secret values. Preserve stable IDs and reviewed credential associations. Verify installed version and dependency publication order. Restore only reviewed previously published workflows; new publication requires explicit approval. Keep production triggers and remote writes fenced during isolated recovery. Do not treat a successful idle execution as evidence that data refreshed.

These are requirements for the generalized installer under #303, not claims that the current helper implements them. Until implemented and tested, upgrades outside the catalog scope require an independently reviewed operator procedure. CI must validate canonical exports, stable IDs, dependency graph and secret exclusion. Recovery must distinguish restored workflow state from authorization to execute against production.

## Acceptance evidence

All three catalog exports imported inactive using canonical IDs. Metadata initially failed due to a missing sandbox mount and quoted upstream authorization; see #297 and PR #304. Both local corrections restored successful manual execution. Publication dependency ordering was verified in the editor. Scheduled refresh and persisted snapshot acceptance are separate checks.

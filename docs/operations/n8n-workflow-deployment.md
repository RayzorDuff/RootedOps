# Git-managed n8n workflow deployment

Applies to RootedOps, MushroomProcess and SignatureGate. Each repository owns its workflow exports; RootedOps owns shared deployment tooling. Git is the reviewed definition source, n8n the execution and inspection interface. See #303 for generalization work.

## Current supported procedure

The catalog installer was accepted in production on 2026-12-21 UTC. From the reviewed RootedOps checkout:

```sh
sudo python3 scripts/install_n8n_workflows.py --dry-run
sudo python3 scripts/install_n8n_workflows.py
```

Review IDs, problems, installed and previously_active before importing. Confirm imported=true and active_now=false afterward. Independently verify publication state in the editor. The current helper supports repeated --workflow PATH arguments, but its catalog-specific validation rejects credential bindings, active exports and certain node types; do not bulk import existing workflows with it. SignatureGate exports carry credential references and are recorded as active, so they cannot go through it yet; [SignatureGate deployment](signaturegate-deployment.md) lists the manual step.

Publish dependencies before callers. Production n8n rejected publication of Catalog Item Groups until Catalog Run Outcomes was published. The required catalog sequence is Outcomes (RoCatOutcomes001), Item Groups (RoCatMetadata001), then Requests (RoCatRequests001) only after separate operator authorization and acceptance. Outcomes has a sub-workflow trigger, not an independent schedule. Publishing a workflow is not authorization to enable its downstream writer.

## Required upgrade and recovery safeguards

Before replacing existing workflows, inventory IDs, ownership, credential references, dependencies, current draft and published versions and trigger state. Retain private rollback exports, drain executions and coordinate downtime. Never duplicate by name or commit secret values. Preserve stable IDs and reviewed credential associations. Verify installed version and dependency publication order. Restore only reviewed previously published workflows; new publication requires explicit approval. Keep production triggers and remote writes fenced during isolated recovery. Do not treat a successful idle execution as evidence that data refreshed.

These are requirements for the generalized installer under #303, not claims that the current helper implements them. Until implemented and tested, upgrades outside the catalog scope require an independently reviewed operator procedure. CI must validate canonical exports, stable IDs, dependency graph and secret exclusion. Recovery must distinguish restored workflow state from authorization to execute against production.

## Acceptance evidence

All three catalog exports imported inactive using canonical IDs. Metadata initially failed due to a missing sandbox mount and quoted upstream authorization; see #297 and PR #304. Both local corrections restored successful manual execution. Publication dependency ordering was verified in the editor. Scheduled refresh and persisted snapshot acceptance are separate checks.

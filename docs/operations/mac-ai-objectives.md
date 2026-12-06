# Coordinated Mac AI development objectives

Use the objective interface to prepare isolated assignments, record progress, recover interrupted work, review results, and integrate accepted patches in a separate development checkout. Scheduling and checkpointing are deterministic and make no model calls.

## Workspace roles and boundaries

Represent each machine by its role in the plan and operator inventory. The Mac is the coordinator and may also be an execution agent. The Dell is a private SSH-reached inference resource; it is not a development checkout or an SSH credential source. Dedicated Linode accounts are execution agents with separate account/workspace limits. An application build or browser-validation host is a target-environment resource, not an inference provider and not authorization to reach production. Keep credentials as parent-held references; never copy SSH keys/configuration into worker workspaces or give workers direct SSH access. Require explicit target-environment approval and an exclusive validation lease before native validation.

Resource eligibility, beneficiary authorization, disclosure, billing mode, verified/unknown allowance, quota domain, concurrency, capability, and qualification evidence belong in the structured plan. A model or host name alone does not qualify an execution path. Keep Dell concurrency at one unless measured evidence is reviewed. Separate independent resources may run together. Unknown allowance stays blocked unless a specific assignment has an explicit approval; this plan does not rotate accounts or select paid fallbacks.

## Prepare an objective

1. Select a clean immutable source revision. Keep the integration checkout separate from the assignment workspaces.
2. Write one JSON objective plan containing the original handoff, repository and full baseline SHA, beneficiary/disclosure authorization, global deadline and budgets, resource and quota declarations, acceptance criteria, assignments, dependency edges, read/write scopes, deliverables, validation requirements, and integration order. Use literal relative paths. Overlapping write scopes require an explicit dependency path.
3. Validate and preview without inference:

```sh
scripts/mac_ai_handoff.sh objective validate /private/owner-only/objective.json
scripts/mac_ai_handoff.sh objective preview /private/owner-only/objective.json
```

4. Create an owner-only parent directory, then prepare each assignment at the same exact baseline:

```sh
umask 077
mkdir -m 700 /private/owner-only/objective-work
scripts/mac_ai_handoff.sh objective prepare /private/owner-only/objective.json /private/owner-only/objective-work
```

Each workspace is an independent local Git repository with no remotes and contains only committed regular files matching that assignment's read/write scopes. New files must still fit a literal write scope. Failed and incomplete workspaces are retained for recovery. The coordinator must pass a worker only its assigned workspace and private evidence directory through a separately qualified native adapter. The deterministic mock scheduler in `mac_ai.objectives.execute_ready_assignments` tests admission and concurrency; it is not itself an OS security boundary or a native worker adapter.

## Checkpoint an interrupted source workspace

Checkpoint output must be outside the source checkout in a pre-created owner-only directory. The checkpoint contains a verified Git bundle, separate staged and unstaged binary patches, all non-ignored untracked regular files, and a SHA-256 manifest. Secret-like paths, symlinks, special files, oversized artifacts, concurrent source changes, and existing destinations fail closed. The capture does not change the source.

```sh
umask 077
mkdir -m 700 /private/owner-only/checkpoints
scripts/mac_ai_handoff.sh objective checkpoint-capture /path/to/source-repo /private/owner-only/checkpoints/capture-001
scripts/mac_ai_handoff.sh objective checkpoint-restore /private/owner-only/checkpoints/capture-001/checkpoint.json /private/owner-only/restored/assignment-001
```

Restore requires a new destination and produces a no-remote checkout at the exact captured HEAD, with index state, worktree changes, and untracked files restored separately. Verify the manifest digests, branch/HEAD, changed-file inventory, and expected report hashes before resuming. Capture from a stable source; if a process or operator is still editing it, stop and preserve the partial capture for manual review. Checkpoint data can contain project source: transfer only through an approved private channel and verify the manifest after transfer.

## Schedule and report progress

The deterministic scheduler orders ready work by the declared integration order, respects dependencies, resource concurrency, objective budgets and aggregate quota-domain reservations, and blocks unqualified resources. It does not consume inference for polling. `objective preview` is a planning snapshot, not a live reservation. Only dispatch an assignment after its required predecessors have independently validated.

```sh
scripts/mac_ai_handoff.sh objective progress /private/owner-only/objective-work/objective-manifest.json
scripts/mac_ai_handoff.sh objective record /private/owner-only/objective-work/objective-manifest.json assignment-a dispatched --evidence receipt-ref
scripts/mac_ai_handoff.sh objective record /private/owner-only/objective-work/objective-manifest.json assignment-a running --evidence receipt-ref
```

Do not automatically replay a failed or interrupted worker invocation. Preserve its evidence and workspace, inspect partial changes, and explicitly decide whether to recover, validate, or start a new bounded attempt. Record `validated` only after an independent check; the CLI stores this as an operator-supplied attestation and does not run validation commands itself.

## Recover and integrate results

Recover the exact assignment after worker completion or interruption. The command checks the immutable workspace base, rejects remotes/symlinks/special files and out-of-scope edits, and writes a private patch plus changed-file hashes:

```sh
scripts/mac_ai_handoff.sh objective recover /private/owner-only/objective.json \
  /private/owner-only/objective-work/objective-manifest.json assignment-a
```

Review the full inventory and patch, inspect interfaces shared with other assignments, run the declared independent validation, then record validation with a non-secret receipt reference. Prepare a second clean development clone at the exact objective baseline with no remotes and a non-primary branch. Apply only a reviewed recovered patch with the manifest hash and explicit authorization:

```sh
scripts/mac_ai_handoff.sh objective integrate /private/owner-only/objective.json \
  /private/owner-only/objective-work/objective-manifest.json assignment-a \
  /private/owner-only/integration-checkout --reviewed-patch-sha256 <sha256> --authorize-integration
```

Integration applies to the index only; it does not commit, push, publish, create a PR, merge, or deploy. Apply dependencies in declared order. Conflicts and interface mismatches require review or a separate corrective assignment. Run combined validation after the complete accepted patch set.

## Native validation, publication, and CI

The plan and mock tests do not establish worker qualification. Before native work, use an exact candidate revision, a separately qualified adapter, an isolated assignment workspace, a private execution receipt, a bounded deadline, and independent result validation. A target application/build/browser host requires explicit environment approval and an exclusive lease; it is not a source of credentials or implicit production permission. Preserve interrupted artifacts. Do not claim a real objective succeeded based on a zero exit code or empty output.

Authorized development publication remains a distinct operator action. After publication, use the read-only #193 monitor to bind required checks to the exact repository, PR, revision, identities, and policy. Corrective work is a new bounded assignment; CI polling stays deterministic. Operator review of final combined validation is the completion boundary. No automatic main merge, release, install, or production deployment is supported here.

## Current boundary

This increment supplies structured objective validation, deterministic batch admission, concurrent mock-worker scheduling, scoped workspace preparation, resumable manifests, source checkpoint capture/recovery, private result patch recovery, and reviewed development-checkout integration. It does not provide a qualified native multi-worker dispatcher, hard process-group cancellation, live quota reservation, an organizational resource registry, automatic independent validation, automatic GitHub publication, or CI corrective-work dispatch. Native acceptance of #192's Dell ripgrep/context remediation is separate and still required. Keep `VERSION` at `1.7.0`.

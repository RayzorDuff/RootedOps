# Mac AI development objectives

`mac-ai-handoff objective` validates and previews a multi-assignment development plan. It is a deterministic planning interface: it does not invoke a worker, reserve live provider quota, create branches, publish patches, or integrate changes.

## Operator flow

1. Start with a full immutable Git commit SHA and the local repository path.
2. Declare the objective's beneficiary, disclosure authorization, acceptance criteria, deadline, aggregate request/token budgets, and assignments.
3. Declare each execution resource, including the worker, inference provider/model, location, non-secret auth-profile label, concurrency, eligibility, capabilities, qualification state, and quota-domain ID.
4. Declare quota-domain allowance as `verified`, `unknown`, or `not-applicable`. Unknown allowance blocks admission unless that specific assignment explicitly opts in. `paid` resources are rejected. An included-subscription label is not evidence of remaining quota.
5. Give every assignment literal read/write paths, acceptance criteria, deliverables, validation commands, and request/token budgets. Overlapping write scopes require an explicit dependency path.
6. Validate and preview locally:

```sh
scripts/mac_ai_handoff.sh objective validate /private/path/to/objective.json
scripts/mac_ai_handoff.sh objective preview /private/path/to/objective.json
```

Validation verifies that the declared baseline resolves to exactly the full SHA in the selected Git checkout. Preview is deterministic and reports eligible work, resource concurrency, shared quota reservations, and dependency ordering. Dell worker concurrency above one is rejected until qualification evidence is supplied by a future reviewed contract.

## Scope and workspace contract

The `mac_ai.objectives` module exports only committed regular files at the declared baseline whose paths match an assignment's read scopes. It excludes Git metadata and sensitive/private path components. Each assignment receives a new private workspace without `.git`; the caller must place that workspace under an existing owned private parent. Existing parent permissions are never changed. Worker edits are checked against literal write scopes, and binary/special-file changes fail closed. Text patch generation includes added files and deletions for independent review.

Use one isolated workspace per assignment. Preserve every workspace and execution receipt until the assignment has been independently validated and its source changes have been recovered. Do not treat a successful process exit as acceptance. Review the full changed-file inventory, run the declared independent validation, and bind any future publication/integration decision to the reviewed exact revision.

## Explicit current boundary

This increment provides plan validation, scheduling preview, scoped source export, and patch inspection. It has no worker-dispatch adapter, durable objective/assignment receipt store, live quota reservation service, cross-provider continuation, PR creation, CI monitor invocation, or automatic integration. Those operations require independently qualified adapters and explicit authorization. The preview must not be described as a reservation or a worker launch.

Keep hosted inference at zero-spend unless a separate per-assignment authorization explicitly defines a permitted budget. Unknown allowance remains unknown; this interface does not probe accounts or circumvent quotas.

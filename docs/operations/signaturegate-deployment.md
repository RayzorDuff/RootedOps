# Deploy a SignatureGate change

Uses the coordinated deployment (`scripts/host_recovery.py deploy-plan`, `deploy-apply`, `deploy-verify`); there is no separate SignatureGate installer. A source change does not authorize any of these steps on a live host.

## Before planning

1. Check out the approved commits of RootedOps and SignatureGate, clean. `deploy-apply` refuses if either moves afterwards.
2. Record privately: the installed SignatureGate release, the Appsmith application URL, its Git branch and published commit, datasource aliases, and which n8n workflow family and IDs are active.
3. Take and verify the pre-upgrade backup and write its receipt ([Backup and recovery](backup-and-recovery.md)).

## Plan

```bash
python3 scripts/host_recovery.py deploy-plan --mode in-place-upgrade \
  --deployment DEPLOYMENT --environment-id ENVIRONMENT \
  --repo RootedOps=PATH --repo SignatureGate=PATH \
  --backup-receipt RECEIPT.json --only-component signaturegate-db
```

Without `--only-component` the plan covers every component, as before; add the other repositories and `--sg-appsmith-sha256` then. With it, the plan records what was requested, what its dependencies add and what was excluded. `signaturegate-db` needs only `core-compose`.

If SignatureGate has pending migrations the plan stops and names them. Stop SignatureGate use in Appsmith and unpublish or pause its n8n workflows, wait for executions to finish, then plan again with `--sg-writers-fenced REFERENCE`, a reference to that maintenance window. `--sg-from X.Y.Z` states the installed release when the live schema cannot identify it, for example after a partial upgrade.

The sealed plan holds the source and target release, database identity, each migration and check digest, and the fence reference. A blocked plan names the missing or changed schema objects: reconcile on a protected restored copy ([SignatureGate upgrading](https://github.com/RayzorDuff/SignatureGate/blob/main/docs/UPGRADING.md)). There is no override.

**A blocked component stops a full plan, and the report says what is unaffected.** No plan is sealed. `deployment-state/discovery-report.json` lists every component as `ready`, `blocked` (with the reason) or `blocked_by_dependency`, and the error prints the `--only-component` arguments for the ready ones. The report cannot be applied. Planning that selection is a deliberate second step and records what was excluded; selecting a blocked component, or anything that depends on one, still refuses. `appsmith-artifacts` depends on both databases, so it is blocked when either is.

## Apply and verify

```bash
python3 scripts/host_recovery.py deploy-apply DEPLOYMENT/deployment-state/deployment-plan.json
python3 scripts/host_recovery.py deploy-verify DEPLOYMENT/deployment-state/deployment-plan.json
```

Apply plans again and refuses a changed target, changed files or migrations that were not reviewed. It refuses while a transaction is open on the database, dumps the database to `deployment-state/signaturegate-backups/`, checks the dump is readable, runs the pinned SignatureGate runner and verifies the result against that release's schema contract.

The drain check sees transactions in flight at that moment. It does not stop writers: keeping them stopped until verification passes is the operator's responsibility.

## Then, in order

1. **n8n**: add `--sg-n8n-container n8n` to the plan and the `signaturegate-n8n` component updates changed installed workflows, preserving IDs, bindings and publication ([n8n workflow deployment](n8n-workflow-deployment.md#project-workflows-signaturegate)). With `--only-component`, select `signaturegate-n8n`.
2. **Appsmith** (only if the UI changed): in the existing application, Pull the approved SignatureGate-Appsmith commit, preview, Deploy. Confirm the published commit, URL, page IDs, permissions and datasource bindings. Never import the packaged JSON over the live application.
3. Smoke-check with read-only pages, then resume writers.

## Interruption and recovery

- **Apply stopped:** leave writers stopped and run the same `deploy-apply` again. Applied migrations are skipped; each attempt takes a new dump and earlier ones are kept.
- **Apply reports plan drift or a blocker:** make a new plan. Do not edit the plan or its receipts.
- **Schema rollback:** there is no down migration. Before writers resume, restoring the first pre-upgrade dump of this run into the stopped database is a separately authorized action. After writers resume, correct forward; a restore would discard enrollments, releases and financial records.
- **UI rollback:** Pull and Deploy the previous commit in the same application. It does not undo database changes.

## What is and is not automated

| Capability | MushroomProcess | SignatureGate |
| --- | --- | --- |
| Pending-migration discovery in `deploy-plan` | via `commerce-release` | `signaturegate-db` |
| Release-bounded archives, prepare and rotate | yes | yes (SignatureGate #64) |
| Installed state proof | release checks and per-file checks | per-release schema contract and per-file checks |
| Drift in functions, constraints, privileges | only where a check looks | every release-owned object |
| Role verification | restricted-role scripts | application login can use release objects |
| Pre-upgrade dump by the deployment | yes | yes |
| Writer fencing | commerce writers stopped and drained | **declared by the operator**, plus an open-transaction check |
| n8n | catalog installer | `signaturegate-n8n`, installed workflows only |
| Appsmith publication | manual import into the existing app | **manual** Git Pull and Deploy |
| Production use of this path | yes | **not yet** |

## Evidence

`.github/workflows/signaturegate-deployment.yml` runs the unit tests, then `tests/signaturegate_acceptance.py` against a disposable PostgreSQL container with a pinned SignatureGate revision: fresh installation, upgrade from v1.2.0, no-op, open-transaction refusal and resumption, edited plan, unknown schema, wrong database, the command-line sequence and preservation of an unrelated container. The fresh-install case stands in for the core stack's bootstrap; upgrades use the real `core-compose` component. It does not exercise Appsmith, n8n, a real host or production data. Browser acceptance of the UI is SignatureGate's own workflow.

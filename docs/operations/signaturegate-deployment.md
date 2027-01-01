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

If SignatureGate has pending migrations the plan stops and names them. After the operator approves a window, plan again with `--sg-maintenance-window REFERENCE --sg-n8n-container n8n` (`none` only for an installation without n8n). Production n8n 2.16.1 also needs `--sg-n8n-restart`: it applies publication changes fully only after a restart, so the deployment restarts the n8n container when stopping writers and again when resuming them. That interrupts **every** workflow on the instance while n8n starts; include it in the approved window. Without the option the plan stops with `n8n_restart_required` ([version differences](n8n-workflow-deployment.md#installed-n8n-version-and-restarts)). `--sg-from X.Y.Z` states the installed release when the live schema cannot identify it, for example after a partial upgrade.

### What apply does to writers

1. Records the published SignatureGate workflows and their versions in `deployment-state/signaturegate-fence.json`, unpublishes them and waits for their executions.
2. Rejects every network connection to the SignatureGate database with a marked `pg_hba.conf` rule, waits for open transactions and ends the remaining sessions. This stops Appsmith, n8n, NocoDB and any other client; the upgrade uses the local socket. It survives a restart.
3. Dumps, migrates and verifies.
4. Removes the rule and publishes exactly the recorded workflows (updated ones at their new version).

**If anything fails, writers stay stopped** and resuming the same plan continues. To keep them stopped for manual checks plan with `--sg-resume hold`. Inspect or resume by hand:

```sh
python3 scripts/signaturegate_fence.py status --state-dir deployment-state
python3 scripts/signaturegate_fence.py release --state-dir deployment-state
```

Before releasing after a failure, confirm the schema state: releasing lets applications write to it.

Each n8n CLI call takes several seconds, so allow several minutes for unpublishing and publishing on top of the migration.

**What is not covered:** SignatureGate screens in Appsmith show database errors during the window; announce it. Webhooks sent by Givebutter or Documenso while unpublished are rejected: reconcile those deliveries from the provider afterwards (redelivery behaviour has not been verified here). Manual `psql` sessions inside the database container are not blocked, only waited for.

The sealed plan holds the source and target release, database identity, each migration and check digest, and the fence reference. A blocked plan names the missing or changed schema objects: reconcile on a protected restored copy ([SignatureGate upgrading](https://github.com/RayzorDuff/SignatureGate/blob/main/docs/UPGRADING.md)). There is no override.

**A blocked component stops a full plan, and the report says what is unaffected.** No plan is sealed. `deployment-state/discovery-report.json` lists every component as `ready`, `blocked` (with the reason) or `blocked_by_dependency`, and the error prints the `--only-component` arguments for the ready ones. The report cannot be applied. Planning that selection is a deliberate second step and records what was excluded; selecting a blocked component, or anything that depends on one, still refuses. `appsmith-artifacts` depends on both databases, so it is blocked when either is.

## Rehearse on a protected copy

The rehearsal never contacts the live database. It is step 2 of the [first coordinated deployment](#first-coordinated-deployment). The dump holds member data: keep it on the deployment host or another approved protected host, mode 600, and delete it afterwards.

Read both reports: `blockers`, the migrations listed, `row_count_changes` (explain every entry) and `verify`. Stop if anything is unexplained. Add `--sg-from X.Y.Z` to both commands only if a report asks for the installed release. The copy does not reproduce role memberships, passwords, other databases, concurrent load or n8n and Appsmith behaviour.

## First coordinated deployment

Each step needs the one before. Steps 1 and 3 and the rehearsal change nothing in the installation; they write private files and start throwaway containers. The backup in step 2 briefly stops services, so run it in a planned service window.

Set these first. `ROOTEDOPS` and `SIGNATUREGATE` are clean checkouts of the approved commits. `PRIVATE_DIR` and `DEPLOYMENT` are mode 700 directories outside any checkout. `DEPLOYMENT` is the directory with the installation's `.env` and `receipt.json` if `host_recovery.py` prepared it; otherwise it is a new empty directory and the plan takes `--existing-installation`. Never write a `receipt.json` by hand: recovery tooling reads it and assumes a test host.

```sh
umask 077
cd "$ROOTEDOPS"
git rev-parse HEAD; git -C "$SIGNATUREGATE" rev-parse HEAD     # the approved commits
```

**1. Installed applications** (the read-only inventory script from RootedOps #398, which must be merged first):

```sh
python3 scripts/inventory_installed_applications.py --sudo-docker \
  --signaturegate "$SIGNATUREGATE" --out "$PRIVATE_DIR/inventory.json"
```

**2. Backup and rehearsal.** Take the pre-upgrade backup from the installation's operational checkout, not `$ROOTEDOPS`, as the [backup account](backup-and-recovery.md#run-and-monitor). Keep its log under `PRIVATE_DIR` as the receipt (`RECEIPT`), and continue only if it reports `Backup complete`:

```sh
( cd "$OPERATIONAL_CHECKOUT" && set -o pipefail && bash backup/backup-stack.sh 2>&1 | tee "$RECEIPT" ) &&
  grep 'Backup complete:' "$RECEIPT"
```

Then rehearse:

```sh
sudo docker exec signaturegate-postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d signaturegate' > "$PRIVATE_DIR/rehearsal.dump"
python3 scripts/signaturegate_rehearsal.py --sudo-docker --image postgres:16.13 \
  --dump "$PRIVATE_DIR/rehearsal.dump" --sg-repo "$SIGNATUREGATE" --report "$PRIVATE_DIR/rehearsal-plan.json"
python3 scripts/signaturegate_rehearsal.py --sudo-docker --image postgres:16.13 --apply \
  --dump "$PRIVATE_DIR/rehearsal.dump" --sg-repo "$SIGNATUREGATE" --report "$PRIVATE_DIR/rehearsal-apply.json"
rm "$PRIVATE_DIR/rehearsal.dump"
```

**3. Workflow comparison.** Nothing is changed or restarted; explain every `update` and its `changed_nodes`:

```sh
python3 scripts/install_n8n_workflows.py plan --sudo-docker --restart-n8n \
  --project-workflows "$SIGNATUREGATE/n8n/workflows"
```

**4. Component-selective plan.** This writes only `deployment-state` under `DEPLOYMENT`. Drop `--existing-installation` when the directory has a receipt.

```sh
sudo python3 scripts/host_recovery.py deploy-plan --mode in-place-upgrade \
  --deployment "$DEPLOYMENT" --environment-id production --hostname-suffix '' --existing-installation \
  --repo "RootedOps=$ROOTEDOPS" --repo "SignatureGate=$SIGNATUREGATE" \
  --backup-receipt "$RECEIPT" --only-component signaturegate-n8n \
  --sg-container signaturegate-postgres --sg-n8n-container n8n --sg-n8n-restart \
  --sg-maintenance-window "$WINDOW_REFERENCE"
sudo less "$DEPLOYMENT/deployment-state/deployment-plan.json"   # review, then obtain approval
```

`--hostname-suffix ''` matters: the default is `-test3`. `--only-component signaturegate-n8n` includes `core-compose` and `signaturegate-db`. Add `--sg-resume hold` to check by hand before writers resume.

**5. Window and writer fencing.** Announce the window: Appsmith SignatureGate screens fail, SignatureGate webhooks are rejected, and n8n restarts twice, interrupting [every workflow on the instance](n8n-workflow-deployment.md#installed-n8n-version-and-restarts). `deploy-apply` fences the writers itself; there is no separate fencing command.

**6. Apply and verify:**

```sh
sudo python3 scripts/host_recovery.py deploy-apply "$DEPLOYMENT/deployment-state/deployment-plan.json"
sudo python3 scripts/host_recovery.py deploy-verify "$DEPLOYMENT/deployment-state/deployment-plan.json"
```

**7. Appsmith**, only after verification: Pull the approved SignatureGate-Appsmith commit (**Pull publishes immediately**), then check the published commit, URL, page IDs, permissions and datasources.

**8. Webhook continuity and reconciliation.** Smoke-check the webhooks read-only. Compare Givebutter and Documenso deliveries made during the window with the database; redelivery by the providers has not been verified.

**9. Failure.** Writers stay stopped. Fix the cause and run the same `deploy-apply` again. To inspect or release by hand, after confirming the schema state:

```sh
sudo python3 scripts/signaturegate_fence.py status  --state-dir "$DEPLOYMENT/deployment-state"
sudo python3 scripts/signaturegate_fence.py release --state-dir "$DEPLOYMENT/deployment-state"
```

There is no down migration; see [Interruption and recovery](#interruption-and-recovery).

## Apply and verify

```bash
python3 scripts/host_recovery.py deploy-apply DEPLOYMENT/deployment-state/deployment-plan.json
python3 scripts/host_recovery.py deploy-verify DEPLOYMENT/deployment-state/deployment-plan.json
```

Apply plans again and refuses a changed target, changed files or migrations that were not reviewed. It fences the writers as above, then dumps the database to `deployment-state/signaturegate-backups/`, checks the dump is readable, runs the pinned SignatureGate runner and verifies the result against that release's schema contract.

## Then, in order

1. **n8n**: add `--sg-n8n-container n8n` to the plan and the `signaturegate-n8n` component updates changed installed workflows, preserving IDs, bindings and publication ([n8n workflow deployment](n8n-workflow-deployment.md#project-workflows-signaturegate)). With `--only-component`, select `signaturegate-n8n`.
2. **Appsmith** (only if the UI changed): in the existing application, Pull the approved SignatureGate-Appsmith commit. **Pull publishes immediately** (Appsmith CE 2.4.2), so review the change in an isolated instance beforehand. Confirm the published commit, URL, page IDs, permissions and datasource bindings. Never import the packaged JSON over the live application.
3. Smoke-check with read-only pages. Writers have already resumed unless the plan used `--sg-resume hold`.

## Interruption and recovery

- **Apply stopped:** writers stay fenced; run the same `deploy-apply` again. Applied migrations are skipped; each attempt takes a new dump and earlier ones are kept.
- **Apply reports plan drift or a blocker:** make a new plan. Do not edit the plan or its receipts.
- **Schema rollback:** there is no down migration. While writers are fenced, restoring the first pre-upgrade dump of this run into the stopped database is a separately authorized action. After writers resume, correct forward; a restore would discard enrollments, releases and financial records.
- **UI rollback:** Pull the previous commit in the same application. It does not undo database changes.

## What is and is not automated

| Capability | MushroomProcess | SignatureGate |
| --- | --- | --- |
| Pending-migration discovery in `deploy-plan` | via `commerce-release` | `signaturegate-db` |
| Release-bounded archives, prepare and rotate | yes | yes (SignatureGate #64) |
| Installed state proof | release checks and per-file checks | per-release schema contract and per-file checks |
| Drift in functions, constraints, privileges | only where a check looks | every release-owned object |
| Role verification | restricted-role scripts | application login can use release objects |
| Pre-upgrade dump by the deployment | yes | yes |
| Writer fencing | commerce writers stopped and drained | network access rejected, workflows unpublished, resumed after verification |
| n8n | catalog installer | `signaturegate-n8n`, installed workflows only |
| Appsmith publication | manual import into the existing app | **manual** Git Pull (which publishes) |
| Production use of this path | yes | **not yet** |

## Evidence

`.github/workflows/signaturegate-deployment.yml` runs the unit tests, then `tests/signaturegate_acceptance.py` against a disposable PostgreSQL container with a pinned SignatureGate revision: fresh installation, upgrade from v1.2.0, no-op, open-transaction refusal and resumption, edited plan, unknown schema, wrong database, the command-line sequence and preservation of an unrelated container. The fresh-install case stands in for the core stack's bootstrap; upgrades use the real `core-compose` component. It does not exercise Appsmith, n8n, a real host or production data. Browser acceptance of the UI is SignatureGate's own workflow.

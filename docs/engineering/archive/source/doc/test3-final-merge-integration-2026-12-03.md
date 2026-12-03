# Final development-branch integration — December 3, 2026

Repository-only reconciliation. No Test3/production access, native rerun, PR merge,
grouped-mode activation or OrgWorks #178 work. Operator baseline:
`8cef6136b42ec39c09fdd971709f66c2c62b4401` (main 1.5.39), containing merge
commits for #168, #172 and #169.

## Grouped backups #171

First parent: accepted #171 `a02a08e06a7a825681565be2b365b8ae7fd81e92`;
second parent: the main baseline above. Preserve 1.5.40 and add main's 1.5.38/39
changelog/release entries; do not tag or rewrite prior versions.

The only recovery implementation conflict is CLI dispatch. Preserve both the
existing `--offline-image-cache` option/guard and main's `--retain-erp-test-site`
option/guard and constructor argument. No database/volume restore logic changed
relative to main. A regression exercises both actual CLI dispatch paths with
stubbed backends and confirms retained constructor state/offline preparation.

`backup/backup-stack.sh`, `scripts/recovery_bundle.py` and its native image-CI
helper remain byte-identical to accepted #171. `host_recovery.py` is main's
already merged version, retaining cron, regeneration and optional-group fixes.
Both branches' Fresh host workflow checks are retained. The .env/default producer
path remains `BACKUP_QUIESCE_MODE=global`; grouped remains explicitly opt-in.

Local validation: 49 recovery-bundle tests, 54 host/Test3/routing/audit/binding/
grouped/SQL-comparison tests, commerce regression suite, release validation,
Python/shell syntax and whitespace checks. Linux native Docker/image/volume/ERP
fixture checks are verified by current-head Fresh host CI before handoff.

## Native evidence comparison

The final published checkpoint at
`5465919d5cb3fbbacbe076f83f33cde234880843` records accepted A/B/C recovery and
synthetic orchestration evidence. B independently verified 22 images/platforms,
41 archive trees, 610 PostgreSQL table counts and 1,008 MariaDB tables; C verified
22 images/platforms, 43 archive trees and the same table totals. Original keys,
source checksums, representative application assertions and graceful shutdown
were retained; failed volumes/disks remain preserved.

This integration does not alter the accepted grouped producer, image identity
logic, source archives or backup mode. Main's predecessor correction class is
retained intact; only CLI options are combined. No material change invalidates
B/C evidence, so no repeated full-stack restore is requested. This is source and
published-evidence comparison, not a fresh native execution claim. Any remaining
native-only ERP initialization/adoption work retains its existing separate gates;
this merge does not expand the restorer or claim those private patches were
published here.

#176 must take this reconciled #171 commit as an explicit merge parent before
operator merge. Its native trial comparison, exact final heads/current-head CI
and the read-only #167 conflict preview are recorded in its subsequent update to
this report and PR descriptions. Merge #171 before #176; keep #167's functional
work separate. Production grouped adoption still needs its own approved window.

## Persistent orchestration #176

Accepted source first parent: `4cb6d11bb03f877aefbc18cd0daa50a858e4d454`.
Reconciled #171 second parent: `9fe7a1627fd7f8a01167b57cbceb344c70325e5a`,
which already contains current main. Retain version 1.5.44 plus all existing
1.5.38/39/40/42/43/44 entries and release files. Both workflows' test steps remain.
The merged restorer/producer is byte-identical to reconciled #171.

The failing current check was the **push** run 47049863556, job 144058780880.
Its real-process interruption test observed `blocked` rather than
`controller_interrupted`; subsequent same-head PR runs 47049873259/47049873269
passed, explaining the mixed status. An acknowledged child can be scheduled
before its private process/receipt metadata is published. Immediate inspection
could misclassify this brief fresh-start gap as interruption.

A deterministic regression reproduced `interrupted_phase_requires_review` on
that fresh-start gap before the fix. The sole orchestration runtime change is a
30-second **read-only observation** window after an acknowledged fresh dispatch.
It never sends another run request. Expiry still blocks; resumed uncertain
attempts receive no new grace and never redispatch. A second regression verifies
expiry and resumed blocking. All 92 original focused tests plus these two pass;
the real-process interruption/receipt reconciliation case additionally passed
ten consecutive runs. No sleeps or assertions were weakened in that test.

The accepted native integration was `d40c9ede700cb3eaeb22be9b865e81b00206459c`,
sealed run `5779aedd2bc146c298c5c2a29362dc02`. Its published checkpoint records
26 phases, duplicate rejection, surviving worker, one restore per guest, safe
boundary, two readiness attempts per guest, verified sequential execution and
shutdown exit 0, without OOM. Accepted VM memory, TCG bound, cloud-init/Home/startup
behavior, fresh-plan guard, actual-exit asynchronous QGA shutdown handling,
worker locks, process identity, immutable receipts, phase actions and the native
trial driver are unchanged from current accepted #176 source.

The narrow fix changes only how briefly absent startup metadata is observed;
there is no changed mutation, restored data, accepted fixture or lifecycle
contract. Deterministic timeout/no-replay tests and repeated actual Linux-process
interruption tests cover it. Existing native evidence remains applicable: no new
full-stack restoration or two-guest native trial is required by this integration.
This does not claim a new native run. Future native operations still use a new
sealed plan and preserve the accepted historical source/receipt mapping.

## Subsequent #167 preview (no functional changes)

A three-way merge-tree preview of the reconciled #171/#176 tree against #167
`ae6ce388e3d58e948991090f2e63dadd0da9c79e` reports one conflict:
`.github/workflows/host-recovery.yml`. Retain both #167 WordPress parity/fixture
checks and the newly integrated recovery/routing/audit/grouped checks when that
PR is reconciled. `full_restore.py`, `host_recovery.py` and `.env.example`
auto-merge in the preview, but their combined behavior still needs its normal
WordPress/commerce/Fresh host checks before that later merge. #167 was neither
modified nor published by this task; no browser, provider or deployment scope
was added. Preview is source-only and not a native acceptance result.

## Operator order and boundaries

Merge #171 with a merge commit, then #176 with a merge commit, pinning each
reviewed head using `gh pr merge --merge --match-head-commit`. Verify current-head
checks before each and post-merge main workflows afterward. #167 follows its
separate workflow reconciliation/review. #174 remains independent optional
operator tooling. Do not activate grouped backup mode, alter existing restored
hosts, delete evidence, rerun accepted native workloads, or begin OrgWorks #178.
Exact published heads, mergeability and final CI links are in the PR descriptions
so writing result metadata does not create an untested implementation commit.

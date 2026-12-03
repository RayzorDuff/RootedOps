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

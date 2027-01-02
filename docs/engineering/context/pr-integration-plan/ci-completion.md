# CI completion register

Part of the [phase 2 record](phase2.md), observed 2027-01-01. "Not run" means no hosted workflow executes the test; a passing PR says nothing about it.

## Tests hosted CI does not execute

| Test | From | Needs | Patch or fix |
|---|---|---|---|
| Native WordPress access suite, `tests/wordpress_identity/` | RootedOps #438 | Workflow job. **Never run anywhere** | [patch](ci-patches/rootedops-438-native-wordpress-access.patch) |
| Native WordPress publication acceptance, `tests/bookworks_original_html_acceptance.py` | RootedOps #435 | New workflow. **Never run anywhere** | [patch](ci-patches/rootedops-435-bookworks-publication.patch) |
| `tests/test_mailflow_release.py` and MailFlow script syntax checks | RootedOps #180 | Two lines in `host-recovery.yml` | [patch](ci-patches/rootedops-180-mailflow-release-test.patch) |
| Payroll app unit tests | #414, #419, #422, #437 and earlier | No workflow edit: RootedOps #449 runs them in the image acceptance | Passed on [#449](https://github.com/RayzorDuff/RootedOps/pull/449): 177 tests |
| Concurrency suites for migrations 119, 122, 123, 125, 126 and `catalog_review.py` | MushroomProcess feature PRs | `commerce-postgres.yml` | [patch](ci-patches/mushroomprocess-239-commerce-postgres.patch) |
| Rotated migration paths and installer steps (the job fails without it) | MushroomProcess #238 | `shipping.yml`; can merge to `main` first | [patch](ci-patches/mushroomprocess-238-shipping-rotation.patch) |
| `scripts/test_appointment_event_workflow.mjs` | SignatureGate #70 | `canonical-sql-regressions.yml` | [patch](ci-patches/signaturegate-70-appointment-workflow-test.patch) |
| macOS attachment and renderer behaviour | BookWorks #13, #14 | A macOS run; CI is Linux only | Operator |
| MailFlow `.2` image build, scan, upgrade, restore, rollback | mailflow #4; RootedOps #180 | Not a CI job today; the fork has no check runs | Operator-run rehearsal |

Each patch was checked with `git apply --check` against its repository's `main`. The patches themselves have not run as hosted workflows. Apply them with `git apply` and push with workflow permission: `.github/workflows/` in RootedOps, MushroomProcess and SignatureGate. No worker was given that permission, and none is requested here.

The `.sql` regressions added by MushroomProcess #224–#235 do run in hosted CI through `shipping.yml`. This corrects the first version of this record.

## Cross-repository revision pins

| Pin in `commerce-integration.yml` | Now | Move when | Until then |
|---|---|---|---|
| `MUSHROOMPROCESS_REVISION` (two jobs) | `178a56ae` | MushroomProcess #223 is merged | The second-processor full path (#415) is only shown to refuse |
| SignatureGate checkout `ref` | `5cdd875a` | The SignatureGate candidate is merged | RootedOps bundle H is not tested against the release revision |

Pins are set to merged commits, so no patch can name them yet. SignatureGate-Appsmith's checks also run against an older backend revision (`f07f0de`).

## Earlier red checks

| PR | Failed job | Finding | Class | Next |
|---|---|---|---|---|
| #416 | `appsmith-publish (2)` | Docker Hub returned 502 while pulling the WordPress image | Infrastructure | Passed in [#451](https://github.com/RayzorDuff/RootedOps/pull/451) |
| #417 | `appsmith-publish (1)` | "Datasource was not saved: Appsmith returned no record", then a missing `e2e_publish` database | Intermittent, cause not established | Passed in #451, but seen again on #456: track the flake and make the script report Appsmith's response |
| #418 | `prepare-and-validate` | Concurrency test left its writer running | Pre-existing test defect, #420 | Fixed in #449 |
| #421 | `deployment` | First install of the Omnigent control plane ended `docker_failed`; the log truncates Docker's error | Not established. The change does not touch Omnigent services | Passed in [#450](https://github.com/RayzorDuff/RootedOps/pull/450) |

The other red aggregate checks on these PRs only report the jobs above. #391 fails its payroll lifecycle jobs and is not part of any candidate.

## Defects found only by combining changes

| Where | Defect | Fix |
|---|---|---|
| #411 with #427 | The new Catalog Lookup workflow was missing from the integration inventory | Commit on #451; carry to whichever of #411 or #427 merges second |
| #426 | The native test posted a return before its receipt whenever the site clock read before 09:30 | #456, stacked on #426 |
| #411 with #181 and #432 | Five OrgWorks workflows missing from the inventory | [patch](merge-fixups/orgworks-integration-inventory.patch), applied on #457; apply with whichever side merges second |
| SignatureGate-Appsmith #27 with #28 | #27's new alert fails #28's terminology test | Commit on SignatureGate-Appsmith #30; carry into #28 |

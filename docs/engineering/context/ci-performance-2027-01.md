# CI and release audit, January 2027

Scoped evidence for [#463](https://github.com/RayzorDuff/RootedOps/issues/463), coordinated with [#370](https://github.com/RayzorDuff/RootedOps/issues/370). Measured 2027-01-02 from GitHub Actions history of public repositories. It is not a maintained procedure: tiers are in [CI tiers](../../DEVELOPMENT.md#ci-tiers). Private repositories were not examined.

## Baseline

"Runs" is the number of runs whose jobs were read (newest first). Minutes are summed job execution; queue is job creation to start.

| Repository | Runs (window) | Runner-minutes | Queue p50 / p95 (min) | Largest consumers |
| --- | --- | --- | --- | --- |
| RootedOps | 600 (17 hours to 01-02 14:08) | 7,066 | 3.7 / 33.1 | commerce integration 26%, payroll 24%, AgentWorks 20% |
| MushroomProcess | 600 (12-28 to 01-01) | 1,711 | 2.0 / 26.9 | Appsmith 45%, shipping 24%, commerce PostgreSQL 16% |
| SignatureGate | 151 (since 09-28) | 192 | 0.1 / 8.8 | Appsmith browser 71% |
| SignatureGate-Appsmith | 80 (since 10-19) | 59 | 0.0 / 0.2 | development checks 87% |
| BookWorks | 21 (since 12-30) | 26 | 0.8 / 23.7 | engine |
| mailflow | 0 | 0 | none | Actions has never run on the fork |
| tymeslot | 7 (11-21 to 11-22) | 181 | 0.0 / 0.0 | nightly flake hunt 131 |

The RootedOps window is an unusually busy wave (it holds the newest 600 of about 7,700 runs), so its totals describe a burst, not a normal week.

RootedOps execution by job, median / p95 minutes: payroll per version 31–33 / 43 (two jobs); commerce inbox 10.7 / 11.5; Appsmith publish 9.5 / 10.6 (two jobs); image parity 13.8 / 21.3; AgentWorks unit 8.3 / 11.6; host recovery 10.5 / 12.3.

### Bottlenecks

- **Repeated work.** RootedOps merges ran every suite again: 640 minutes on `main`, and 1,579 minutes of all push runs were on trees that a green pull request run had tested. #450 is the example: `b60437a5` has the same tree (`5d887730`) as `94b70457`, and ran payroll, parity, commerce and AgentWorks a further time. `94b70457` itself was tested by both a push and a pull request.
- **Superseded runs** kept executing after a newer push: 1,342 minutes in RootedOps, 273 in MushroomProcess.
- **Payroll** built and ran the lifecycle twice per version: on the bench (about 10 minutes of 51 tests) and again in the release image (about 10 minutes).
- **One slow test file.** `tests/test_backup_recovery_health.py` takes about 6 minutes, and ran in up to five jobs of one change. Its time is process start-up in a fake Docker, not a sleep.
- **Artifacts.** Appsmith publish uploaded about 40 MB per runner on every run (7.8 GB in the newest 500 RootedOps artifacts, kept 90 days). MushroomProcess browser acceptance uploaded about 100 MB (6.7 GB in the newest 125).
- **Duplicate branch and pull request runs** in MushroomProcess commerce PostgreSQL and shipping.
- **No dependency or image layer caching** in any audited RootedOps or MushroomProcess workflow. Not changed here: see remaining work.

## Measured after

[#464](https://github.com/RayzorDuff/RootedOps/pull/464) changes the selection itself, so its run is a **full** run, not a typical pull request. All 47 checks passed on `32db4bf0`.

| Job | Before (median) | #464 | Note |
| --- | --- | --- | --- |
| Payroll, recorded, without release image stage | 31.3 | 13.7 | 23.7 with the stage; 10.0 was the stage |
| Payroll upgrade and regression proof | in the above | 6.1 | new parallel job |
| Payroll, pinned | 32.5 | 26.7 | with release image stage |
| Appsmith publish | 9.5 each | 10.1, 9.6 | second runner no longer on ordinary pull requests |
| Image parity | 13.8 | 16.8 | unchanged job; runner variance |
| Whole run, runner-minutes | about 217 (`94b70457`) | 173 | |

Queue in the #464 run was up to 11.8 minutes, so wall time depends on how busy the account is.

**Projection, not a measurement:** replaying the new selection over the files of 79 RootedOps pull requests opened since 12-28, with median job times, gives mean runner-minutes per pull request run 112 → 83, median longest job 32.5 → 15 minutes, and pull requests with longest job within 15 minutes 33 → 57 of 79. The 95th percentile stays about 32 minutes: packaging changes still run the pinned payroll versions and release image. The replay assumes a 15-minute bench job; the measured 13.7 is slightly better.

### Exceptions to the 10–15 minute target

| Job | Time | Why it stays |
| --- | --- | --- |
| Pinned payroll and release image, for packaging changes | about 27 | the only proof that the built image runs payroll |
| Image parity, for shared and packaging changes | 14–21 | promotion, recreation, restore and rollback on one disposable host |

## Workflow inventory

No audited public workflow uses a self-hosted runner. "Concurrency added" means superseded pull request runs are cancelled by the draft PRs.

### RootedOps ([#464](https://github.com/RayzorDuff/RootedOps/pull/464))

| Workflow | Pull request trigger | Other triggers after change | Artifacts |
| --- | --- | --- | --- |
| `erpnext-payroll-acceptance` | all; impact gate (**required check**) | main, release, daily, manual | logs, screenshots |
| `commerce-integration` | all; impact gate; checks out a pinned MushroomProcess and SignatureGate | main, release, daily, manual | screenshots, traces |
| `agentworks` | all; impact gate | main, release, daily, manual | none |
| `erpnext-image` | all; impact gate | main, release, daily, manual | evidence |
| `commerce-foundation` | all; impact gate | main, release, daily, manual | none |
| `host-recovery` | all; impact gate | main, release, daily, manual | none |
| `external-mounts` | paths | main, weekly | none |
| `commerce-reboot` | none | weekly, manual | none |
| `release-integrity` | paths | manual | none |
| `recovery-orchestration` | all | main | none |
| `documentation`, `workflow-lint`, `deployment-manifest`, `dank-wordpress-mu-preflight`, `wordpress-auth-pilot`, `native-codex-bootstrap`, `installed-inventory`, `commerce-woo-recurring` | paths | unchanged | none |
| `change-impact` | reusable; now needs `actions: read` | | |

### Other repositories

| Repository | Workflows | Change |
| --- | --- | --- |
| MushroomProcess ([#240](https://github.com/RayzorDuff/MushroomProcess/pull/240)) | `appsmith-generated`, `commerce-postgres`, `shipping`, `migration-registry`, `lint`, `documentation`, `release-integrity`, `deployment-manifest`, `test3-woo-export` | concurrency; no branch push duplicates; evidence on failure or release only; weekly runs. `test3-woo-export` unchanged. All 14 checks passed |
| SignatureGate ([#74](https://github.com/RayzorDuff/SignatureGate/pull/74)) | browser acceptance (two runners, pinned MushroomProcess harness), canonical SQL, paper upload, preproduction, documentation, release integrity, deployment manifest, export regeneration (`contents: write`, manual and one work branch) | concurrency; weekly browser run. All 9 passed |
| SignatureGate-Appsmith ([#31](https://github.com/RayzorDuff/SignatureGate-Appsmith/pull/31)) | development, production candidate, documentation | concurrency |
| BookWorks ([#20](https://github.com/RayzorDuff/BookWorks/pull/20)) | `ci` | concurrency |
| mailflow | `ci`, `publish` (GHCR images on `v*` tags), `publish-apps` (on published release), `sponsors` (weekly) | none: no runs to optimize |
| tymeslot (audit only) | verify (about 27 min), excluded suites (nightly), flake hunt (nightly, about 130 min), advisories, gitleaks, actionlint, licensing, PR image (manual), release and Docker publish (tags) | none. Suggested later: concurrency on `verify` and `gitleaks`; run the flake hunt weekly; review `licensing.yml`, which uses `pull_request_target` |

### Security boundaries

The changed workflows use `pull_request`, never `pull_request_target`, and add no secret or write permission; `actions: read` is the only new scope. No pull request workflow publishes an image. Evidence reuse accepts only runs from the same repository.

## Tiers and required checks

| Tier | RootedOps | Other repositories |
| --- | --- | --- |
| Pull request | affected suites, reduced | path-filtered suites, unchanged coverage |
| Daily | six gated suites in full | none: suites are short and unreduced |
| Weekly | mounts, reboot rehearsal | database, Appsmith and browser suites |
| Release | full runs of the exact candidate | the same suites on the candidate |

### Schedule (UTC)

| When | What |
| --- | --- |
| Daily 07:17, 08:57, 09:27, 10:37, 11:07, 11:47 | RootedOps payroll, commerce integration, image parity, AgentWorks, commerce foundation, host recovery |
| Tuesday 09:23, 10:29 | MushroomProcess Appsmith; SignatureGate browser |
| Wednesday 09:41, Thursday 09:53, Friday 09:19 | MushroomProcess commerce PostgreSQL, shipping, migrations |
| Saturday 12:23, Sunday 13:13 | RootedOps external mounts; reboot rehearsal |

GitHub may delay or drop scheduled runs, and disables schedules in public repositories after 60 days without activity.

### Branch rules today and recommended order

| Repository | Required now |
| --- | --- |
| RootedOps | pull request; `ERPNext Payroll Lifecycle Acceptance` |
| BookWorks | pull request; `engine` (strict) |
| MushroomProcess, SignatureGate | no deletion or force push only |
| SignatureGate-Appsmith, mailflow, tymeslot | no rules |

No draft PR renames a required check, so none needs a rule change. Afterwards, for the operator (#370 holds the contract):

1. Merge #464 and watch a week of pull request, `main` and daily runs.
2. Add the other five RootedOps gates (already approved in principle on #370). Each reports on every pull request.
3. Require pull requests in MushroomProcess and SignatureGate. Their suites are path-filtered, so add an always-reporting gate job before requiring any check.

## Validation

| Claim | Evidence |
| --- | --- |
| Documentation-only changes skip heavy suites | selection test; the pull request that adds this record |
| Code changes run real tests | selection and workflow closure tests; #464 full run |
| Failure, cancellation or an unexpected skip blocks | gate test runs every gate script over all outcome combinations |
| Stale, fork, skipped or failed evidence is not reused | `tests/test_ci_change_impact.py` |
| Scheduled runs find regressions | **not yet observed**; schedules start only after merge |
| Reuse on `main` works against the real API | **not yet observed**; unit tested only, and any error runs the suites |
| Cancellation of superseded runs | **not yet observed** live; configuration only |
| Release qualification checks the exact candidate | publisher tests ([#465](https://github.com/RayzorDuff/RootedOps/pull/465)) |

Coverage that moved later: from an ordinary pull request, a defect that appears only on the pinned ERPNext versions, in the release image or in image persistence is now found by the daily run, after merge.

## Release tooling

| Repository | Prepare / check | Publish before | Now |
| --- | --- | --- | --- |
| RootedOps | `prepare-release`, `release-check`; coordinated manifest and receipt scripts | manual CLI | `make release` (#465) |
| MushroomProcess | `prepare-release`, `release-check`, `rotate-migrations` | manual | `make release` ([#241](https://github.com/RayzorDuff/MushroomProcess/pull/241)) |
| SignatureGate | same, plus evidence packaging scripts | manual | `make release` ([#75](https://github.com/RayzorDuff/SignatureGate/pull/75)) |
| SignatureGate-Appsmith | `VERSION` and notes only | manual | RootedOps `make release REPO_DIR=` |
| BookWorks | `prepare-release`, `release-check`, `release-notes` | `make release PUBLISH=1 EXPECTED_SHA=`, preview first | unchanged; already meets the contract |
| AgentWorks | `agentworks_release.py` manifest and installed stamp | none approved | unchanged |
| mailflow | `scripts/release.sh` commits a version bump on `main` and makes a lightweight tag; tags publish images | `git push` | unchanged; recommend a pull request bump and annotated tag |
| tymeslot | `git-cliff` | tag-triggered workflows | unchanged; upstream's process |

No `release-build` was added: none of the four repositories builds a distribution artifact at release.

## Remaining work and decisions

Operator decisions:

- Accept the coverage moved to daily runs.
- Whether a failed scheduled run should open an issue (needs `issues: write`). Today it relies on GitHub's email.
- Approve an AgentWorks tag namespace, or leave it unpublished.
- The ruleset steps above.

Not done:

- Dependency and image layer caching, and one shared image build for the payroll jobs. The build takes 1–3 minutes, so the gain is small.
- Making the backup health tests cheaper, or running them in fewer jobs (AgentWorks, mounts and foundation still each run them).
- Splitting the release image stage to shorten packaging changes.
- Merge conflicts to resolve with #462, #457, #452, #385 (RootedOps) and #14, #19 (BookWorks).

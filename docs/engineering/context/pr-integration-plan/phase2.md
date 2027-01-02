# Phase 2: release candidates and integration sequence

Observed 2027-01-01. A point-in-time record that continues the [first plan](README.md); where they differ, this page is current. Nothing was merged, tagged, deployed or migrated, and no repository rule, credential or provider setting was changed. Re-read a head before acting on it.

- [Inventory](inventory.md): every open PR in the six repositories with head and base SHAs, checks, mergeability and the candidate holding it.
- [CI completion register](ci-completion.md): tests hosted CI does not run, proposed patches, failed jobs and revision pins.
- [First plan](README.md) and its per-PR detail files: dependencies, deployment, rollback and acceptance gaps. Its check results and merge-conflict analysis are superseded.

## How to read the classifications

- **Review**: a person can review it now.
- **Merge**: its own gates are met; merging is still the operator's act.
- **Deploy**: acceptance for production is complete.

No candidate is ready for deployment.

## Candidates

### RootedOps

| Candidate | Head | Holds | Review | Merge | Deploy |
|---|---|---|---|---|---|
| [#450](https://github.com/RayzorDuff/RootedOps/pull/450) 1.8.1 corrective release | `cdcaf6085f` | #433, #448, #438, #437, #397, #421, #422, #425, #439, #423, #424, #429, #431, #434, #414, #449 | Yes | No: review, and the operator's scope decision below | Blocked: native WordPress access suite never run; #425 reports missing app assets after recreation; supervised backup and retrieval (#397); accountant review of the W-2 report (#414) |
| [#451](https://github.com/RayzorDuff/RootedOps/pull/451) commerce and integration | `38caf7d114` | #410, #411, #413, #415–#418, #426–#428, #456 | Yes | No: after #450 | Blocked: no qualified second processor; MushroomProcess #223 unmerged and the CI pin not moved; installed n8n acceptance |
| [#452](https://github.com/RayzorDuff/RootedOps/pull/452) SignatureGate deployment and reversal | `9f23c38774` | #385, #387–#390, #419 | Yes | No: after #450 | Blocked: protected-copy rehearsal; SignatureGate pin not moved |
| [#453](https://github.com/RayzorDuff/RootedOps/pull/453) OrgWorks and MailFlow | `ce99a12cde` | #180, #181, #432 | Yes | No: after #450; needs the [inventory entry](merge-fixups/orgworks-integration-inventory.patch) if #451 merges first | Blocked: MailFlow `.2` images not built or rehearsed; providers are synthetic |
| [#454](https://github.com/RayzorDuff/RootedOps/pull/454) publication and hostnames | `450e97e718` | #435, #442 | Yes | No: #435's workflow patch first | Blocked: native publication acceptance never run; #442 changes no DNS, service or identity provider |
| [#455](https://github.com/RayzorDuff/RootedOps/pull/455) AgentWorks | `2c2bcd46d3` | #436, #440, #441 | Yes | No: #445 first | Not a deployment change; #436 must not change rules automatically |
| [#457](https://github.com/RayzorDuff/RootedOps/pull/457) combined rehearsal | `2c702bafc4` | #450–#455 | Evidence only | Never | Never |

#448 (Editor role no longer grants Board access) and #449 (payroll tests in image acceptance, and the #420 test fix) are inside #450 and can be reviewed on their own.

### Other repositories

| Candidate | Head | Review | Merge | Deploy |
|---|---|---|---|---|
| [MushroomProcess #236](https://github.com/RayzorDuff/MushroomProcess/pull/236) allocation survey | `0c22d29179` | Yes | **Yes, first** (19 of 19 checks) | Not assessed |
| [MushroomProcess #238](https://github.com/RayzorDuff/MushroomProcess/pull/238) rotation to 1.6.0 | `02d36e56e8` | Yes | Blocked: `shipping.yml` patch | Blocked |
| [MushroomProcess #239](https://github.com/RayzorDuff/MushroomProcess/pull/239) 1.6.0 combined | `d8f0a1f5d2` | Evidence only | No | Blocked: browser run with real Appsmith and n8n, printers, carriers, provider, installed-database upgrade, #230 and #232 gaps |
| [SignatureGate #73](https://github.com/RayzorDuff/SignatureGate/pull/73) | `d8299310ed` | Yes | No: combination for validation; merge the constituents | Blocked: appointment workflow test unrun; native n8n; protected-copy rehearsal; tray legal decision; Tymeslot review |
| [SignatureGate-Appsmith #30](https://github.com/RayzorDuff/SignatureGate-Appsmith/pull/30) | `3eca7cd321` | Yes | No: same reason | Blocked: native rendering; checks use an older backend |
| [BookWorks #19](https://github.com/RayzorDuff/BookWorks/pull/19) | `ca637f3cdb` | Yes | No: macOS checks for #13 and #14 | No release proposed until they pass |
| [mailflow #4](https://github.com/RayzorDuff/mailflow/pull/4) | `627631f0ad` | Yes | Blocked: image qualification. It must never merge into `main` | Blocked; `.1` must not be deployed |

## Merge sequence

Each step needs the one before it only where a reason is given.

1. **MushroomProcess #236**, then the two [workflow patches](ci-completion.md) on `main`, then retarget #238 to `main` and merge it. No other migration may merge earlier.
2. **RootedOps workflow patches** for #180, #435 and #438, each with the PR that adds the test. The #438 run is the first time that suite executes: treat failures as expected work.
3. **#450**, or its constituents in its listed order. #433 before #448. Then tag 1.8.1 only after the deploy gates above.
4. **SignatureGate-Appsmith #27** with a merge commit (SignatureGate #68 pins `d51e9073`), then **SignatureGate #62, #68**. Then #28 with the terminology fix from #30, then #69, #70 (after its workflow patch), #71, #72. Regenerate the pinned export if #28 ships in SignatureGate 1.5.0.
5. **RootedOps SignatureGate stack** #385 → #387 → #388 → #389 → #390, then #419; move the SignatureGate pin in CI.
6. **Commerce and integration**: #397 before installing any socket unit; #410 → #413 → #415; #411 → #417 → #418; #416; #427 with MushroomProcess #225; #426 with #456, before MushroomProcess #227.
7. **MushroomProcess 1.6.0**: #222, #237, #234, #226, then #223 (118), #224 (119), #228 (120), #231 (121), #227 (122), #229 (123), #230 (125), #233 (126), #235 (127), #225, #232 (renumber 122 to 128). Next free number: 129. Move the MushroomProcess pin after #223. #239 lists the conflict resolutions.
8. **Independent**, as their gates clear: BookWorks #13, #14, #16, #15, then #17 and #18; mailflow #4 → RootedOps #180 → #181 → #432; #445 → #436, #440, #441; #435; #442.

Not in any candidate: #391 (red payroll jobs), #412 (evaluation and decision record), #443 (this record). SignatureGate #60 and MailFlow #1–#3 are superseded; SignatureGate-Appsmith #29 stays on hold.

After candidates are squashed or merged, later bundles must be refreshed against `main`; the SHAs here then no longer apply.

## Migration rotation

#238 archives exactly the SQL in the published `v1.5.0` tag and opens 1.6.0. #239 applies every open migration on top with the IDs above. On disposable PostgreSQL 16, with both workflow patches applied locally, the database, contract, shipping and base-schema job scripts passed, as did upgrades 1.4.0→1.6.0 and 1.5.0→1.6.0 and a clean install; one root-only systemd probe was skipped and the browser job was not run. The [patch and order comment](https://github.com/RayzorDuff/MushroomProcess/pull/239#issuecomment-8291723133) has the details. No installed database was read or changed.

Two gaps against approved decisions remain in the feature PRs:

- #232: geographic suppression defaults to 1 (the decision needs at least 10), and raw identifiers can be kept up to 3650 days (the bound is 30).
- #230: one error message still says "lawful" beside "regulated".

## Evidence and missing gates

| Evidence | Result |
|---|---|
| #448, #449, #450–#454 hosted checks | Passed, including skipped-by-impact jobs; no failures |
| #449 payroll tests in the recreated ERPNext images | 177 tests passed |
| #455 | Passed, with skipped-by-impact jobs |
| #456 | One failure: the intermittent Appsmith publish error first seen on #417; the same fix passes in #451 |
| MushroomProcess #239 | 16 passed, 2 failed: both the shipping job, which needs the unapplied patch |
| Combined rehearsal #457 | One conflict (`docs/README.md`) and one cross-bundle defect (inventory entries), both fixed; 46 checks passed at `2c702bafc4`, covering every check name on #450. The failed runs on its first head were that inventory defect |
| SignatureGate #73, Appsmith #30, BookWorks #19 | 9/9, 2/2 and 1/1 passed |
| mailflow #4 | No checks exist |

Never executed anywhere: the native WordPress access and publication suites, the appointment workflow test, macOS behaviour, and the MailFlow `.2` upgrade and restore. An attempt to run the WordPress suites by adding a hook to an existing CI test was blocked by the worker's permission controls and was not pursued.

#450 carries #397's new `external-mounts.yml` workflow. The push was accepted although workers have no general workflow-write permission; review that file as part of #397.

## OrgWorks: what remains after #432

#432 is a synthetic foundation, not an integration. Each of these needs its own scoped work and approval:

| Area | Remaining |
|---|---|
| ERPNext | Real employee, attendance and payroll-lock reads and writes through a reviewed integration identity |
| Documenso | Real envelope creation, status and retention |
| Calendar | Tymeslot or other provider review and a live adapter |
| Gateway | Authenticated API boundary; native n8n credentials, with the broker only for mailbox authentication |
| Appsmith | Pages and permissions; private source repository decided before migration |

## Operator decisions

Already decided and applied, not reopened here: rotate to 1.6.0; ship 1.8.1 separately; Editor role does not grant confidential Board access; native n8n credentials with the mailbox exception; Tymeslot first; regulated/unregulated terminology; private source repository for MushroomProcess Appsmith.

### Blocking

| Decision | Recommendation | Blocks |
|---|---|---|
| Scope of 1.8.1 | Accept #450 as built. It is cut from `main`, so it also ships the AgentWorks and 2027 payroll changes merged since v1.8.0; a v1.8.0-based branch would be new work and delay the access fixes | #450 |
| Apply workflow patches | One maintainer commit per repository; no new worker permission | #238, #180, #435, #438, #70, CI coverage of migrations |
| Native WordPress and Appsmith acceptance | Run WordPress natively in hosted CI with disposable services. For Appsmith, require one recorded non-production import and render per release, because import publishes immediately | Board access, publication, Appsmith releases |
| Payroll lock and workforce privacy | Lock a date once a submitted Payroll Entry or salary slip covers it, not only when a cycle is "processed"; show attendance and review detail to the employee, their assigned reviewer and payroll only | Live OrgWorks work |
| ERPNext asset build and recovery | Versioned image with assets built in, as already approved for development; make missing assets fail acceptance; rehearse restore at the recorded production version before any recreation | 1.8.1 deployment |
| #232 and #230 gaps | Change the defaults to the approved values before merge | Those two migrations |
| macOS and MailFlow qualification | Assign a person and a non-production host | BookWorks release, MailFlow |

### Not blocking merge of the candidates

| Decision | Recommendation |
|---|---|
| Migration collision surveillance | Manual now: check the claim list before each MushroomProcess migration merge. Then a scheduled read-only daily workflow that reports duplicate or overtaken IDs across open PRs; it must not renumber or comment automatically |
| Branch protection and bypass | Progressively: first require a pull request and forbid force-push and deletion; then require the aggregate acceptance checks that always report; then require up-to-date branches where migrations are involved. Keep administrator bypass with a recorded reason |
| Worker browser access and isolation | No browser session with production credentials for workers; disposable browser in hosted CI only, until #440's host checks are confirmed |
| Provider and production acceptance | Keep processors disabled; request provider sandboxes one at a time, after the candidate that needs each merges |

## First operator actions

1. Review and merge MushroomProcess #236.
2. Apply the MushroomProcess workflow patches and merge #238.
3. Review #450, starting with #433 and #448 (access exposure) and #437 (wage exports); apply the #438 workflow patch and let the native suite run.
4. Merge SignatureGate-Appsmith #27 with a merge commit.
5. Before any ERPNext container recreation, resolve the #425 asset finding.

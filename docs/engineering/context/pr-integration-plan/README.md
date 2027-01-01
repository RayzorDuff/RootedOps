# Open PR integration and release plan

**Continued in [phase 2](phase2.md)**, which has the current candidates, sequence and gates. This page keeps the first capture. Two statements below have since changed: the MushroomProcess `.sql` tests do run in hosted CI, and #432–#442 have now been analysed.

A proposal for operator review, observed 2027-01-01 12:47–12:51 UTC. It is a point-in-time record, not an operating guide: work continues concurrently, so re-read a head before acting on it. Archive it once the bundles are resolved. Nothing here authorises a merge, version bump, tag, deployment or migration.

- [Inventory](inventory.md): refreshed for phase 2.
- Per-PR issues, acceptance gaps, dependencies, deployment and rollback: [RootedOps](detail-rootedops.md), [MushroomProcess](detail-mushroomprocess.md), [SignatureGate, Appsmith, BookWorks, MailFlow](detail-signaturegate-bookworks-mailflow.md).

All six repositories are public, and only their public PR data was used. No private repository evidence is included.

RootedOps #440–#442 were opened during the review. They are inventoried and #440/#441 placed with AgentWorks, #442 with infrastructure, but their descriptions were not analysed.

## Act on these first

1. **MushroomProcess 1.5.0 is published but its migration batch is still open.** `migrations.json` on `main` still has `published_release` 1.4.0 and `target_release` 1.5.0, and every open migration PR registers under 1.5.0. Merge [MushroomProcess #236](https://github.com/RayzorDuff/MushroomProcess/pull/236), then rotate to 1.6.0, before merging any migration. #236 reports that rotating with today's tooling archives unmerged migration 118 into v1.5.0.
2. **Migration number order fixes the merge order.** The registry refuses a new number lower than one already on `main`, so merging #233 (126) before #230 (125) forces a renumber. #227 and #232 both claim 122.
3. **Green checks do not cover several new tests.** Per their descriptions, MushroomProcess #224, #226–#233 and #235 add database tests that CI does not run until a maintainer edits `commerce-postgres.yml`. RootedOps #180, #435, #438 and SignatureGate #70 also need workflow edits.
4. **Dates.** [RootedOps #412](https://github.com/RayzorDuff/RootedOps/pull/412) records a response window to 2027-01-08. #414 notes 2026 W-2s are due 2027-02-01 and asks for accountant review. The 2027 payroll rules are on RootedOps `main` under Unreleased (latest tag v1.8.0): confirm whether production has them before the first 2027 pay date. Production was not inspected.
5. **Check before any ERPNext container recreation.** #425 reports that HRMS, Employee Self Service and both RootedOps apps' assets are not served after recreation, despite green checks.

## Bundle register

`>` means "merge before"; `+` means no order between them. "Eligible" means ready for a human to review now, not accepted and not cleared to deploy.

| Bundle | Sequence | Gate |
|---|---|---|
| F. Foundations | MP #236; CI workflow edits; RO #436 | #236 before any MP migration |
| A. Security and reliability (RO) | #433 > #438; #437; #421; #422; #439; #423 > #424; #428; #429; #431; #434; #425 | CI pending on #433–#439; #421 red; #438 never run |
| B. Backup and recovery | RO #397 | Supervised production backup and retrieval outstanding; new backup code is live once the operational checkout updates |
| C. Integration and n8n | RO #411 > #417 > #418; #416; RO #427 + MP #225; RO #426 > MP #227 | #416–#418 red; socket installation needs #397 |
| D. Card processor | RO #410 > #413 > #415 > MP #223 > RO pin update | Off by default; no live provider qualified |
| E. MP operations | See the MP order below | F, migration order, CI coverage |
| G. SignatureGate data | AS #27 > SG #62 > SG #68; then AS #28; SG #69 + RO #419; SG #70 > AS #29; SG #71, #72 | Legal decision for trays; native n8n/Appsmith acceptance |
| H. SignatureGate deployment | RO #385 > #387 > #388 > #389 > #390 | Rehearsal on a protected copy |
| I. BookWorks engine | BW #13 + #14 + #16; #15 > (#17 + #18) | macOS checks (#13, #14); no live provider call |
| J. Publication | RO #435 | Workflow missing; never run on real WordPress |
| K. Payroll | RO #414; #412; #391 | #391 red and 44 commits behind |
| L. MailFlow and OrgWorks | MailFlow #4 > RO #180 > #181 > #432 | `.2` images, scan and upgrade/restore/rollback not run |
| M. AgentWorks and infrastructure | RO #440 + #441; #442 | Opened during review |

```mermaid
graph LR
  subgraph Commerce
    R410[RO 410] --> R413[RO 413] --> R415[RO 415] --> M223[MP 223 mig 118] --> PIN[RO CI pin]
  end
  subgraph MP migrations
    M236[MP 236] --> ROT[rotate to 1.6.0] --> M223
    M223 --> M224[224] --> M228[228] --> M231[231] --> M227[227] --> M229[229] --> M230[230] --> M233[233] --> M235[235] --> M232[232 renumbered 128]
    R426[RO 426] --> M227
  end
  subgraph Integration
    R411[RO 411] --> R417[RO 417] --> R418[RO 418]
    R397[RO 397] -. before install .-> R417
    M225[MP 225] --- R427[RO 427]
  end
  subgraph SignatureGate
    A27[AS 27] --> S62[SG 62] --> S68[SG 68]
    A27 --> A28[AS 28]
    S70[SG 70] --> A29[AS 29]
    S69[SG 69] --- R419[RO 419]
    R385[RO 385] --> R387[387] --> R388[388] --> R389[389] --> R390[390]
  end
  subgraph MailFlow
    MF4[mailflow 4] --> R180[RO 180] --> R181[RO 181] --> R432[RO 432]
  end
  subgraph BookWorks
    B15[BW 15] --> B17[BW 17]
    B15 --> B18[BW 18]
  end
```

## Merge order

Recommended sequence across bundles, each PR staying a separate review:

1. F, then rotation (a new PR, not yet written).
2. A, as each PR's checks finish. #433 and #437 first: both close data or access exposure.
3. H and G (independent of commerce).
4. B, then C.
5. D, then E.
6. I, K, J, L, M as their gates clear.

**MushroomProcess order:** #236 > rotation > #222, #237, #234, #226 (no migration) > #223 (118) > #224 (119) > #228 (120) > #231 (121) > #227 (122) > #229 (123) > #230 (125) > #233 (126) > #235 (127) > #225 > #232 (renumber to 128).

If one migration PR is not ready, either hold those behind it or renumber it before it is overtaken. #223 waits for RootedOps bundle D; if that slips, renumber #223 instead of holding all of E.

## Compatibility conflicts and proposed resolutions

Method: `git merge-tree` on scratch mirrors, pairwise and in the orders above, with `CHANGELOG.md` union-merged. This finds textual conflicts only; no combined tree was built or tested. The registry rule was checked by running `compare_base` from MushroomProcess `main` on simulated manifests, without installing any SQL.

| Conflict | Proposed resolution |
|---|---|
| `CHANGELOG.md`, many PRs in every repository | Keep all entries at each merge |
| MP `migrations.json`, `base/*.sql`, `schema/pgsql/README.md`, `docs/UPGRADING.md` | Merge serially; append registry entries in number order; regenerate `base/` with the generator on a clean server, never by hand |
| MP `appsmith/MushroomProcess.json` (#224, #225, #229, #233) | Rerun the owning renderers after each merge; #228, #230, #232, #234 add UI after #224 |
| MP migration 122 (#227, #232) | #232 renumbers |
| MP #223 then #235, `003_constraints.sql` | Regenerate |
| SG `db/migrations/manifest.json`, `next.tsv` (#62, #69, #70) | Keep all entries, `identity_collision_detail` last, rerun `--write-contract` |
| SG #60 | Superseded by merged #65 and conflicting: propose closing |
| AS #27 is pinned by SG #68 (`d51e9073`) | Merge #27 with a merge commit; no rebase, squash or new commit, or regenerate #68 |
| BW #16 against #15, #17, #18 (`examples/coverage.yml`) | Keep all entries; merge #16 last |
| RO `deployment-orchestration.md` (#411/#417/#418 and #427); `Makefile` (#397, #435, #439); docs indexes (#385–#390 and #414; #180, #181, #425, #432) | Keep both sides |
| RO #411 inventory check | Whichever of #181, #427, #432 merges after it must add inventory entries |
| MailFlow #1–#3 against #4 | #4 replaces them; close after #4 is accepted. #4 must never merge into `main` |

Shared code that merges cleanly but needs combined testing: `inbox.py` (#415, #429), `rootedops-fulfillment.php` (#423, #424), `commerce_catalog_endpoint.py` (#417, #427), `docker-compose.yml` (#180, #417, #418, #421), `full_restore.py` (#180, #413).

## Eligibility at capture

**Eligible for review now**

- RootedOps stack #385, #387–#390 (ready, green).
- RootedOps #410, #411, #422, #423, #424, #426, #428, #429, #431 (draft, green, no unmet dependency to merge). #413 follows #410.
- RootedOps #412 and #425 as evidence and decisions; neither proves acceptance.
- RootedOps #414 and #419, after confirming the payroll runs their descriptions cite: current checks show the payroll jobs skipped.
- MushroomProcess #222 (ready), #226, #234, #236.
- SignatureGate-Appsmith #27, #28; SignatureGate #62, #68 (ready), #69, #70, #71, #72.
- BookWorks #13–#16, then #17, #18.
- MailFlow #4, review only.

MushroomProcess #224 and #227–#231 can be reviewed now but cannot merge before F and their turn in the order.

Drafts need to be marked ready by their owner before merge.

**Blocked**

| PR | Reason |
|---|---|
| RO #391 | Payroll lifecycle checks fail; behind `main` |
| RO #416, #417 | Failures attributed to infrastructure in PR comments; need rerun |
| RO #418 | Failure attributed to #420 on `main`; needs rerun or fix |
| RO #421 | AgentWorks and deployment failures unexplained |
| RO #415 | Needs MP #223 and a CI pin to do more than refuse |
| RO #432–#439, #440–#442 | Checks unfinished |
| RO #435, #438 | Need workflow edits; #438's suite has never run |
| RO #180, #181 | Release acceptance open; #180's release test is not in CI |
| MP #232 | Migration number collision |
| MP #233, #235 | Stacked on #229 |
| MP #237 | Awaiting its first real Appsmith run |
| SG #60 | Superseded |
| AS #29 | Expected CI failure until SG #70 is accepted; merging publishes on Git Pull |
| MailFlow #1–#3 | Superseded |

## Branches without a PR

Do not delete or take over: `feature/216-agentworks-0.1.5` (active work at capture), `ci/probe-sg61-revision`, `preserve/mac-ai-192-gateway-budgets`, `preserve/mac-ai-194-gemini` (RootedOps) and `rehearsal/209-329-combined-export` (MushroomProcess). Three other RootedOps branches seen at capture became #440–#442.

## Proposed release candidates

Versions are proposals; no file was changed. Component revisions are fixed only after merge, so the inventory SHAs are inputs, not candidates.

| Candidate | Components and proposed versions | Contents | Migration order | Rollback |
|---|---|---|---|---|
| RC1 correction | RootedOps 1.8.1, MushroomProcess 1.5.0 unchanged | Bundle A, plus what is already on `main` | none | Redeploy v1.8.0 code; note #422 needs cache clear; #433 is a mu-plugin redeploy |
| RC2 SignatureGate | SignatureGate 1.5.0, SignatureGate-Appsmith 1.5.0, RootedOps 1.9.0 | G and H | `release_single_issue`, then `appointment_history` and `cash_deposit_erp_reversal`, with `identity_collision_detail` last | Forward migrations; restore the pre-migration dump; see the agreements and appointments runbooks named in the PRs |
| RC3 commerce operations | MushroomProcess 1.6.0, RootedOps 1.10.0 | B, C, D, E | 118, 119, 120, 121, 122, 123, 125, 126, 127, 128 | Keep additive migrations and roll back application/export; #232 retention deletion and #230 ledger history cannot be undone by code rollback |
| BookWorks | 1.2.0 | I | none | Previous tag |
| MailFlow | 4.5.3-rootedops.2 | L | 0082, 0083 | Matched previous image pair; `.1` must not be deployed |

Notes:

- RC1 is separable only if Bundle A merges before the other bundles reach `main`, or is prepared on a release branch from v1.8.0. `main` already carries AgentWorks and 2027 payroll changes since v1.8.0, which RC1 would ship: decide whether that is intended.
- If RC2 slips past RC3, swap the RootedOps version numbers; keep one RootedOps line.
- Order within a coordinated release: Appsmith source, owning application, dependent applications, RootedOps ([release maintenance](../../../DEVELOPMENT.md#release-maintenance)).
- `scripts/validate_coordinated_release.py --manifest` compares each component's `VERSION` with the manifest, so it can run only at preparation time, after the version bumps. It was not run here. BookWorks and MailFlow were not in the v1.8.0 packet; include them only if a contract ties them to the candidate.

## Validation still needed

Reuse per-PR CI for unchanged code. Add only:

| Candidate | Additional check, in GitHub-hosted CI |
|---|---|
| RC1 | Combined-head run of affected suites: WordPress, commerce, payroll |
| RC2 | Combined SignatureGate upgrade from v1.4.0 with all four migrations, then the #385–#390 acceptance pinned to that SHA. #70's author reports a local three-way merge passing; CI evidence is still needed |
| RC3 | Upgrade from 1.5.0 through the merged chain; the CI-absent database tests; regenerated export import; RootedOps commerce acceptance pinned to the merged MushroomProcess SHA; timer/socket fencing with #397 and #417/#418 together |
| BookWorks | One combined run of all six changes |
| MailFlow | Matched `.2` image build, scan, upgrade, restore and rollback |

Provider, legal, accounting, browser and production checks named in the detail files stay open; CI cannot close them. Full reboot or bare-metal rehearsal is justified for RC3 only if #397 or new systemd units are in it.

## Operator decisions

1. When to rotate MushroomProcess 1.5.0 (recommended: immediately after #236).
2. Whether RC1 ships separately, and whether it includes the payroll and AgentWorks changes already on `main`.
3. Apply the CI workflow edits, preferably one consolidated MushroomProcess change; decide which checks are required (#436).
4. Merge #397 (counts as approval of its worker unit) and approve #181's broker-outside-n8n exception.
5. SignatureGate: tray eligibility, packaged-release behaviour changes, phone-collision policy, appointment retention and visibility.
6. MushroomProcess: #227 permissions and partial returns, #230 strain and use-by rules, #232 retention values, #233 merchant setup, #235 photo retention, #222 repository visibility.
7. Payroll: #412 direction and licensing; #414 accountant review; #437 download design.
8. MailFlow: accept #4 then close #1–#3; base-image findings.
9. Close SignatureGate #60.
10. Record the warning in #410: taking a card in the Woo app for a cash-on-delivery order is unsafe today.

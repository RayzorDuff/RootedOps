# Per-PR detail: SignatureGate, SignatureGate-Appsmith, BookWorks and MailFlow

Summarised from each PR's description and comments as captured 2027-01-01T12:47:10Z; claims were not independently re-run. "Not stated" means the sources did not say. See the [plan](README.md) and [inventory](inventory.md).

Snapshot observed 2027-01-01T12:47:10Z. "Mergeable" = GitHub flag against the PR's own base only, not pairwise. Tests are as reported in PR text/comments; none re-run. mailflow has no check runs on any PR.

## SignatureGate#60 | upgrade tool diagnostics
head 99da7058a390dd872a944130ad4a0ddabbe827c4 -> main, ready, checks 5 ok, CONFLICTING, 19 behind
- issues: RootedOps#361
- purpose: list missing objects when source-release proof is refused
- development: complete as written, but apparently redundant
- acceptance gaps: nothing run against production
- depends on: none
- contracts/migrations: none (db/README, upgrade_database.py + test)
- deploy: none; no rollback needed
- operator: decide whether to close unmerged
- flags: SUPERSEDED by merged #65 (PR comment); conflicts with main. Do not merge.

## SignatureGate#62 | sacrament release: whole-tray units
head 87e900cba519353aa33bbacb411234b9e484efd5 -> main, ready, checks 9 ok, mergeable, 0 behind
- issues: #61; #58 (no native acceptance of release page); RootedOps#385,#387-#390 (deploy automation), RootedOps#399 (closed probe)
- purpose: list/release a fresh or freezer tray as one `tray` unit, plus ship/unship/void safety fixes
- development: code complete; tray forms disabled; MushroomProcess Freeze Dryer does not refuse a `shipped` tray (patch in #61); practitioner webhook auth and pre-move agreement/storage-grant checks absent
- acceptance gaps: not run inside n8n; Appsmith rendering; production grants/data. RootedOps acceptance (at #68 head f2e73619) covers schema, rehearsal, workflow publication only, not business execution or rendering
- depends on: SignatureGate-Appsmith#27 (merge first, merge commit); #68 follows
- contracts/migrations: migration release_single_issue (new trigger, existing rows untouched); db/schema.sql, manifest.json, contracts/next.tsv; 3 n8n workflows + n8n/code SQL; adds tray test to canonical-sql-regressions.yml
- deploy: migration + n8n workflow publish; order/preflight/recovery/rollback in docs/operations/agreements.md. Behaviour change for PACKAGED products even with trays off (ship refuses already-shipped/consumed/expired/sample/unregulated/moved; second issued release refused; void may not restock)
- operator: legal eligibility decision; accept packaged behaviour changes; SIGNATUREGATE_TRAY_RELEASE_FORMS stays unset
- flags: not merged/deployed. Conflicts with #69/#70 in CHANGELOG, db/migrations/manifest.json (and contracts/next.tsv with #70)

## SignatureGate#68 | packaged Appsmith export
head f2e73619291e3f633b55e45cc546c4d57a42f678 -> feat/61-whole-tray-release (stacked on #62), ready, checks 5 ok, mergeable
- issues: #61
- purpose: regenerate packaged export from the #61 UI source
- development: complete
- acceptance gaps: runtimeVerified: false; never pulled/published/rendered
- depends on: Appsmith#27 (pin) then #62
- contracts/migrations: appsmith export + EXPORT_PROVENANCE.json, config/deployment/manifest.json. UI source d51e9073b6e29e12914ca844139ede26d246593e; production descriptor 8497c9aee48dcc640854db693b1954c05e457b1d unchanged; export SHA256 68a34221b24a1222e8b973f9e1f56256c83737bb526f1354b5ef50bf922cf73a
- deploy: import/pull publishes the UI; rollback not stated here (see #62 docs)
- operator: merge Appsmith#27 with MERGE COMMIT; retarget/merge after #62
- flags: PINS MATCH: d51e907 == current Appsmith#27 head. If #27 is squashed, rebased or gains commits, regenerate. Export does not contain Appsmith#28 or #29.

## SignatureGate#69 | identity collisions + deposit ERP reversal state
head 1a56e762607e42e47c632195319e2cb24cf82c1b -> main, DRAFT, checks 8 ok, mergeable
- issues: #14, #18, #19 (verification only); RootedOps branch feature/signaturegate-18-deposit-reversal (PR number not stated)
- purpose: explain identity collisions, allow reviewed release of former participant's email, add audited deposit reversal state/reconciliation
- development: partial (backend only; no screens)
- acceptance gaps: synthetic local PostgreSQL 16 only; not merged/deployed/run on real data; ERPNext side not shown here. Two Appsmith SQL tests need the path fix in Appsmith#27
- depends on: none hard; RootedOps branch for ERPNext reversal; screens need Appsmith#27 and #68
- contracts/migrations: cash_deposit_erp_reversal then identity_collision_detail (replaces released function bodies, MUST BE LAST); contracts/next.tsv; new key signaturegate:deposit_batch_reversal:<uuid>
- deploy: 2 migrations, no existing rows changed; Appsmith DB role needs access to cash_deposit_erp_reversals (--app-role reports). Rollback not stated
- operator: phone-collision policy (block vs warn)
- flags: draft; overlaps #62, #70 (CHANGELOG, migrations manifest, contract)

## SignatureGate#70 | appointment history (Tymeslot)
head 1950d48c3fa43048f739454083ef037a2d57fc5f -> main, DRAFT, checks 8 ok, mergeable
- issues: #50 (issue says immediate development out of scope; PR says built on later operator instruction)
- purpose: people/practitioners see appointments from signed scheduling events
- development: partial (no screens for linking bookings/mapping hosts; UI draft is Appsmith#29; workflow CI file .github/workflows/appointment-events.yml not committed, App cannot push it)
- acceptance gaps: not run in n8n; no real Tymeslot delivery; no production grants; workflow test not in CI
- depends on: none; Appsmith#29 depends on it
- contracts/migrations: migration appointment_history; schema, manifest, contracts/next.tsv; new n8n workflow "SignatureGate - Tymeslot - Appointment Events" (ships inactive) + n8n/code
- deploy: migration, workflow import/activation, webhook config; setup/rollback in docs/operations/appointments.md
- operator: retention period; practitioner visibility of unassigned bookings; participant sign-in route; accept ~11h missed-event limit; add CI file by hand
- flags: draft. Author merged #62+#69+#70 locally: 50 SQL checks x2, 16 upgrade tests, workflow test pass (identity_collision_detail last, --write-contract)

## SignatureGate#71 | docs: Documenso wording checklist
head c666f76c82bb91694e2230e04205d621a14b3030 -> main, DRAFT, checks 2 ok, mergeable
- issues: #20; Appsmith#28 (unformatted messages), Appsmith#27
- purpose: checklist of practitioner wording controlled by Documenso templates
- development: complete for checklist; #20 remains open
- acceptance gaps: installed Documenso templates/rows unchecked
- depends on: none
- contracts/migrations: none (docs + CHANGELOG)
- deploy: none
- operator: check installed templates; Spiritual Practitioner Agreement needs legal review and Board approval
- flags: independently mergeable apart from CHANGELOG

## SignatureGate#72 | upgrade report specification
head ae6f075eb0719f7dd4e6369a96f2ca14a32d985d -> main, DRAFT, checks 6 ok, mergeable
- issues: #64; RootedOps#385-#390 consume signaturegate-upgrade-report/1
- purpose: specify upgrade report and contract-test it against runner
- development: complete (docs + test)
- acceptance gaps: contract tests use scripted DB answers
- depends on: none
- contracts/migrations: documents report contract; runner/SQL/registry/workflows unchanged. Note pending_count is a minimum while deferred; revision not in plan_sha256
- deploy: none
- operator: review
- flags: PR says merges cleanly with #62, #68, #69, #70, #71 (but CHANGELOG touched by all)

## SignatureGate-Appsmith#27 | whole-tray UI
head d51e9073b6e29e12914ca844139ede26d246593e -> master, ready, checks 2 ok, mergeable
- issues: SignatureGate#61; backend SignatureGate#62
- purpose: show/record whole-tray units; safer void/restock; repair SQL test paths
- development: complete
- acceptance gaps: native rendering not verified; not pulled/published
- depends on: pairs with SignatureGate#62/#68; works with old or new n8n workflows for packaged products
- contracts/migrations: Appsmith source (Member Functions, Sacrament Release); qVoidRelease ignores voided rows; no migration
- deploy: publish before any tray form is enabled; Git Pull publishes immediately (stated in #29); rollback not stated
- operator: merge with merge commit (pin in #68)
- flags: FIRST in SignatureGate chain; do not add commits/rebase/squash without regenerating #68

## SignatureGate-Appsmith#28 | configured terminology
head d98ecd75724ce0fccc129a294be4519ca9cbdf09 -> master, DRAFT, checks 2 ok, mergeable
- issues: SignatureGate#20
- purpose: use configured Participant/Contributor words in 8 Intake/donation messages
- development: partial (6 messages in memberProfile.js wait for #27)
- acceptance gaps: not checked in running Appsmith; atomic-intake-sql and paper-agreements-sql fail locally vs current SignatureGate main (also on master; fixed by #27)
- depends on: #27 for follow-up; none hard
- contracts/migrations: Appsmith source only
- deploy: publish via Git Pull; not deployed
- operator: none beyond review/publish
- flags: CHANGELOG-only conflict with #27. Inference: merge after #27 so #27's head is not altered by conflict resolution; packaged export (#68) will not include it

## SignatureGate-Appsmith#29 | draft Appointments page
head c388c61a9baf7c807478830dcfaea76c5992f03b -> master (built on 32053d4), DRAFT, checks 1 ok / 1 FAILURE (source-and-controller-regression), mergeable
- issues: SignatureGate#50, Appsmith#4
- purpose: appointments page (own + staff view, attendance); not in menu
- development: partial (no link/host mapping screens)
- acceptance gaps: rendering, page load, keyboard, phone layout (fixed layout)
- depends on: SignatureGate#70 migration merged AND accepted; then CI pin `ref` in development-checks.yml must move; production-promotion.mjs native-ID baseline must be updated
- contracts/migrations: new Appsmith page (new native IDs), navigation registry, application.json; no migration
- deploy: Git Pull publishes immediately; do not merge/pull before #70 migration accepted
- operator: accept new page in promotion baseline
- flags: BLOCKED (expected CI failure)

## BookWorks#13 | renderer path policy
head 57017df4121f71a901c7353f94338c7d2c60f432 -> main, DRAFT, check 1 ok, mergeable
- issues: #8 (keep open)
- purpose: one path-containment check for every renderer input (closes file-escape via symlink, raw img, file://)
- development: complete, documented limitations (raw LaTeX, TOCTOU, http images)
- acceptance gaps: maintainer review; macOS; no local LibreOffice/TeX (relies on CI)
- depends on: none
- contracts/migrations: behaviour change: symlink/absolute path to unconfigured location now fails; file: URLs and SVG entity declarations refused
- deploy: none stated
- operator: review behaviour change against existing collections
- flags: 396 tests local. Shares CHANGELOG, examples/coverage.yml, docs with others

## BookWorks#14 | SVG transparency fallback
head 375ef2a4c6b7b78a56ddb53df5010d54f60bb0ab -> main, DRAFT, check 1 ok, mergeable
- issues: #12
- purpose: keep polygon transparency without rsvg-convert, or refuse
- development: complete
- acceptance gaps: macOS Quick Look untested; macOS without librsvg; maintainer review
- depends on: none
- contracts/migrations: CI workflow installs ImageMagick + CairoSVG 2.9.1, fails on skipped transparency tests; masks/filters etc. now require rsvg-convert
- deploy: none; no release proposed
- operator: macOS check
- flags: CI ran all 12 new + 388 tests, none skipped

## BookWorks#15 | bounded provider transport
head 54c7e4d2c1539f361359a867257749674e733993 -> main, DRAFT, check 1 ok, mergeable
- issues: #7 (part)
- purpose: enforce byte/time/redirect/host limits mid-transfer
- development: complete for this increment; no live mode
- acceptance gaps: no live server; `make smoke` NOT run (needs separate approval), and it now runs through the new transport
- depends on: none; BASE of #17 and #18
- contracts/migrations: new opener-compatible API; 8 reviewed providers only
- deploy: none
- operator: approval needed for any live smoke
- flags: merge before #17/#18; 396 tests local

## BookWorks#16 | historical archives assessment
head 76c3d231688a8d4468be9e2af465a4a1fad1f1dd -> main, DRAFT, check 1 ok, mergeable
- issues: #11 (part)
- purpose: assessment + evidence/OCR recording convention with synthetic example
- development: partial for #11 (no adapter; some matrix cells "not verified")
- acceptance gaps: unverified cells need a person; make validate does not compare quotes/OCR/image
- depends on: none
- contracts/migrations: none; docs/examples/test
- deploy: none
- operator: manual source checks; NARA terms need written clarification
- flags: independent; 385 tests

## BookWorks#17 | bounded reconstruction with approval
head 1c9411a821cc4b8a9181a81aa1f3c0ee404a2728 -> feat/bounded-provider-transport (stacked on #15), DRAFT, check 1 ok, mergeable
- issues: #7 (part)
- purpose: run reviewed adapters in reconstruct_stage under approval and one budget (offline); fixes 4 staging/receipt bugs
- development: complete for increment; live disabled, --execute refused
- acceptance gaps: offline HTTPS fixtures only; make smoke not run
- depends on: #15
- contracts/migrations: reconstruction-approval and reproducibility-receipt JSON schemas (bounded_fixture mode)
- deploy: none
- operator: review; approval records a decision, not identity
- flags: retarget after #15; 414 tests; overlaps #18 in CHANGELOG, coverage.yml, PROVIDERS doc

## BookWorks#18 | Library of Congress known-page adapter
head f05d5da8bc1f2ee6dc0672ac0655ed8f2e11e992 -> feat/bounded-provider-transport (stacked on #15), DRAFT, check 1 ok, mergeable
- issues: #11 (next increment)
- purpose: offline adapter for one known newspaper page; not registered
- development: partial (response-shape assumptions unverified; not registered; no example job)
- acceptance gaps: passing tests do NOT show parser fits a real response
- depends on: #15; independent of #17 and #16
- contracts/migrations: new provider module + invented fixtures
- deploy: none
- operator: approve one live request, fresh terms check, before registration
- flags: 412 tests

## mailflow#1 | multiple Google OAuth apps (historical)
head 5c5675c98e613bae1c9d0649f17381d9439ea081 -> main, DRAFT, no checks, mergeable
- issues: RootedOps#180 (infra), #181 (OrgWorks) referenced; RootedOps#178/#144
- purpose: named encrypted Google apps with per-mailbox client binding
- development: complete as a checkpoint
- acceptance gaps: evidence is local/operator runs (5,046 backend / 5,014 frontend at head); base-image CVEs, publication, fresh-host recovery, live Google acceptance open
- depends on: none
- contracts/migrations: no numbered migration in files
- deploy: none; do not deploy from this branch
- operator: close after #4 accepted (without upstream notifications)
- flags: SUPERSEDED by #4 (pending acceptance). Lacks #4 .2 dependency fix (inference: predates it; its "0 vulnerabilities" audit is stale)

## mailflow#2 | managed IMAP/SMTP mailboxes (historical)
head 153b6225110f5922cd09c69ea67d325522a5c86d -> review/managed-mailboxes-upstream-4.5.3, DRAFT, no checks, mergeable
- issues: upstream maathimself/mailflow#97, #390; RootedOps#178, #144
- purpose: admin-assigned individual mailboxes
- development: complete as a checkpoint
- acceptance gaps: 5,017/5,030 local; synthetic provider only; images/scans/publication, recovery, live provider open; CLA unchecked
- depends on: none; base of #3
- contracts/migrations: 0082_managed_mailboxes.sql
- deploy: none; restore needs original encryption key + offboarding review
- operator: CLA/upstream decision; close after #4 accepted
- flags: SUPERSEDED by #4 (pending); base is a review branch, never main

## mailflow#3 | machine credentials (historical)
head f306f2341924cb80600a358d92691bf8a26bbd8a -> feat/managed-mailbox-provisioning (stacked on #2), DRAFT, no checks, mergeable
- issues: upstream #851; RootedOps#178
- purpose: scoped admin machine credentials/API for mailbox provisioning
- development: complete as a checkpoint
- acceptance gaps: 5,056/5,067 local; native Test3 HTTP/proxy verification, images, external-restore credential cleanup, live provider open
- depends on: #2
- contracts/migrations: 0083_admin_machine_credentials.sql; /api/machine/v1/managed-mailboxes (5 endpoints)
- deploy: none; SQL-dump recovery must clear machine credentials before network activation
- operator: CLA; close after #4 accepted
- flags: SUPERSEDED by #4 (pending)

## mailflow#4 | consolidated downstream distribution 4.5.3-rootedops.2
head 627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9 -> main (NEVER MERGE into main), DRAFT, no checks, mergeable; >=100 files (list capped)
- issues: upstream drafts only; RootedOps CI run 53070805824 (PostgreSQL suites); OrgWorks broker
- purpose: single maintained downstream branch replacing #1-#3
- development: complete for .2; upstream rebase (4.8.2, 96 commits) is separate later work
- acceptance gaps on 627631f0: 4,711 passed/405 skipped without DB (local); RootedOps CI PG 391 passed/1 skipped; broker passed; audit 0/0; lint ok. Frontend not rerun (identical to .1). Matched images, scan, upgrade/restore/rollback NOT RUN for .2 (.1 results do not transfer to changed backend). Base-image CVEs, registry publication, fresh-host recovery, live provider open. No GitHub Actions ran in fork
- depends on: none to review; RootedOps (CI, deployment tooling #180, OrgWorks #181 as cited by #1)
- contracts/migrations: 0082 + 0083 (upstream reuses these numbers; runner keys on full file name, keep ours); machine API; /api/version downstream metadata
- deploy: do NOT deploy .1 (4 high + 4 moderate advisories); .2 needs image build/scan/upgrade-restore-rollback first
- operator: check whether Actions is enabled in fork; accept #4, then close #1-#3; base-image CVE disposition
- flags: supersedes #1-#3 once accepted (they stay open until then). #1-#3 closing comments still cite .1 (5556e824), stale.

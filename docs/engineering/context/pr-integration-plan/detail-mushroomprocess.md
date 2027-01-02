# Per-PR detail: MushroomProcess

Summarised from each PR's description and comments as captured 2027-01-01T12:47:10Z; claims were not independently re-run. "Not stated" means the sources did not say. See the [plan](README.md) and [inventory](inventory.md).

Shared by all migration PRs: schema/pgsql/base/*, migrations.json, schema/pgsql/README.md, CHANGELOG.md, docs/UPGRADING.md; each later merge keeps registry order and reruns generate_base_schema.py --write on a clean server (leftover roles pollute grants).
Numbers: 118=#223, 119=#224, 120=#228, 121=#231, 122=#227 AND #232 (collision), 123=#229, 124=historical backfill, 125=#230, 126=#233, 127=#235; next free 128.

## #222 | Appsmith Git source (e2e CI only) | head f6dfd153 | ready for review | checks 5 ok
- issues: #219
- purpose: qualify in-place Appsmith Git connection of the existing application in isolation
- development: partial (advances #219 plan stages 2-3 only)
- acceptance gaps: installed-application inventory and production connection not done; run lives in RootedOps CI (body says "linked below" but no link captured)
- depends on: RootedOps CI job pinned to this branch commit (no PR number stated)
- contracts/migrations: none; e2e/appsmith harness, optional E2E_AFTER hook in run.sh, spec appsmith-git-source.md
- deploy: none
- operator: decide repo owner/visibility, inventory installed app, do production connection
- flags: #237 also edits e2e/appsmith/run.sh; other PRs say #219 has not yet settled the export source location

## #223 | commerce / payments | head 61540e0e | draft | checks 20 ok
- issues: #85, RootedOps#375, RootedOps#374, RootedOps#330 (last two not included)
- purpose: accept verified card payments from a second processor; admitted order keeps its payment method
- development: complete for stated scope (migration 118); #85 not closed; ledger/card-at-door and market handover excluded
- acceptance gaps: not deployed; no processor enabled; local tests on PG 16.2 only plus CI; no live processor run stated
- depends on: RootedOps#410, #413, #415 first, then this; then set MUSHROOMPROCESS_REVISION in RootedOps commerce workflow to merged commit
- contracts/migrations: 118_capture_processors; new mp_commerce_capture_processors() (RootedOps order worker calls it); mp_commerce_match_payment changed; commerce_role_grants.sql; commerce_worker_grants test
- deploy: install 118; behavior change also applies to existing Clover and cash orders (run UPGRADING pre-install query); processor stays off until operator lists a reviewed account; rollback not stated
- operator: review behavior change; list processor account/environment; rotate 1.5.0 batch before next release (needs workflow edits)
- flags: 118 registered in still-open 1.5.0 batch though 1.5.0 is published (see #236)

## #224 | inventory / Appsmith admin | head d32bcb4f | draft | checks 20 ok
- issues: #210, #148, #82, #76 (also #223)
- purpose: guard inventory transitions, edit expected-lot-state-by-location policies, product retirement, casing source lot, treatment defaults
- development: partial (#148 real-run/override/historical correction acceptance; treatment defaults SQL-only; #76 quantity allocation not included)
- acceptance gaps: release_upgrade_acceptance.py and browser acceptance not run locally; operator acceptance of 3 Appsmith pages; 119 SQL/upgrade-state/concurrency tests NOT run in CI until workflow patch applied
- depends on: none (independent of #223)
- contracts/migrations: 119_inventory_transitions; appsmith/MushroomProcess.json + admin_settings.js, location_state_policies.js; render_admin_settings.py; 116_upgrade_recovery.py extended; uses migration 110 audited functions; settings.write enforced
- deploy: 119 BEFORE importing Appsmith export; rollback = restore previous export, keep migration
- operator: apply commerce-postgres.yml patch; accept pages
- flags: export conflicts with #225, #229, #233; shares 116_upgrade_recovery.py with #230; #228/#232/#234/#230 are deferring UI work until this finishes with the export

## #225 | commerce mapping / Appsmith + n8n | head 11edd5fa | draft | checks 18 ok
- issues: #217, #219
- purpose: "Refresh Lists" reads queued reference lists on demand via n8n webhook
- development: partial ("Part of #217"; needs RootedOps side)
- acceptance gaps: browser acceptance with the real workflow not done
- depends on: RootedOps branch feature/217-catalog-lookup (PR number not stated)
- contracts/migrations: no migration; appsmith export, datasources.json (new datasource mushroomprocess-catalog-lookup), catalog_mapping.js, render_catalog_mapping.py; parameterless webhook; PostgreSQL authorizes/queues first
- deploy: set up datasource before publishing export; n8n workflow from RootedOps; rollback = unpublish workflow
- operator: create datasource per UPGRADING; browser acceptance
- flags: export conflicts with #224 (and #229/#233): rerun renderers, do not hand-merge JSON

## #226 | commerce catalog review / upgrade tooling | head 3c1d6181 | draft | checks 20 ok
- issues: #179, #80 (mentions #223, #224)
- purpose: read-only listing report before/after upgrade; upgrade plan/--verify counts listings selling without lifecycle row
- development: partial (part of #179/#80; enrollment beyond original 24 products, UPC corrections, Woo/ERPNext evidence left out)
- acceptance gaps: synthetic only; new catalog_review.py test not in CI until workflow patch
- depends on: nothing stated; broader catalog enrollment would need reviewed RootedOps helper change
- contracts/migrations: no migration; operations/catalog_review.sql; scripts/deploy_latest_migrations.sh changed
- deploy: none beyond using the report around upgrades; nothing enrolled/activated
- operator: apply CI patch; decide on UPC/printed labels (#80); gather Woo/ERPNext evidence manually
- flags: changelog/UPGRADING overlap with #223/#224; #236 also touches migration tooling (different files)

## #227 | ingredient inventory / ERPNext receipts / n8n | head 0064835b | draft | checks 14 ok (incl. all 50 upgrade points)
- issues: #84 (#80, #85, #86 still open), #232, RootedOps#426, RootedOps#411
- purpose: project ERPNext Purchase Receipt lines into traceable ingredient inventory
- development: partial (no recipe consumption/remaining quantity, no Appsmith pages, not finding receipts in real ERPNext)
- acceptance gaps: no real n8n import; no end-to-end real ERPNext->n8n->PostgreSQL; concurrency test and --database workflow test not in CI
- depends on: RootedOps#426 read contract (its receipt test passes on disposable ERPNext in CI); if RootedOps#411 merges its inventory needs an entry for the new workflow
- contracts/migrations: 122_ingredient_receipts; new n8n workflow "Ingredient Receipts" (webhook, no timer); table mp_ingredient_receipt_runs; settings.write gate
- deploy: nothing deployed/activated; install 122, import n8n workflow (inferred from content; no ordering stated); rollback not stated
- operator: who may link/refresh/split; partial-return handling; whether to respect #84 deferral behind payment migration; add CI steps
- flags: keeps 122 (claimed first); #232 asked to move; registry check refuses both

## #228 | reporting / lineage graph | head 4fc6e2b1 | draft | checks 20 ok
- issues: #88, #87, #91
- purpose: read-only canonical lineage graph views and traversal function
- development: partial (phases 1-2; no Appsmith widget phases 3-6)
- acceptance gaps: synthetic only; browser and release_upgrade_acceptance not run; 120 test/state query not in CI; no operator acceptance on real history
- depends on: none; widget waits for #224 export
- contracts/migrations: 120_reporting_lineage_graph (additive); 3 settings reporting.lineage_graph_max_*; contract in reporting.md
- deploy: additive migration; nothing deployed; rollback not stated
- operator: apply CI patch; accept against real history
- flags: after #230 merges, graph will not show #230 merged fractions (follow-up needed)

## #229 | shipping / carton suggestion | head 4ac8e60b | draft | checks 20 ok | BASE OF STACK (#233, #235)
- issues: #196
- purpose: suggest smallest stocked carton in Shipment Preparation
- development: partial (part of #196; no weight/fragility, splitting, cubic pricing)
- acceptance gaps: browser acceptance not run locally; DB tests not in CI; real layout and real-packing comparison outstanding; PackOpt terms/limits not determined
- depends on: none
- contracts/migrations: 123_shipping_cartons; function mp_shipping_carton; 066_shipping_grants/provision/verify_roles changed; appsmith export + shipping_cartons.js; render_shipment_operations.py
- deploy: apply 123 then import export; page degrades to error only on these controls without migration; catalog starts empty; rollback not stated
- operator: add CI lines; enter real cartons, counts, packed sizes; verify
- flags: export conflicts with #224/#225 (check_appsmith_generated.py --write after resolving); first push had wrong base schema, regenerated

## #230 | production / material transformations | head d391b203 | draft | checks 20 ok
- issues: #98, #99, #100, #101, #219
- purpose: ledger for material transformations, residual lineage, powder packaging
- development: partial (#101 page, solvent lists, QR destination; #99/#100 operator workflow and labels)
- acceptance gaps: synthetic only; release_upgrade_acceptance/browser not run; concurrency suite and SQL test not in CI until patch; operator acceptance
- depends on: none; #228 follow-up to read v_material_lineage_edges
- contracts/migrations: 125_material_transformations; mp_material_transform, mp_material_reverse; 116_upgrade_recovery.py extended
- deploy: additive; keep migration on app rollback; after first recorded step its tables are inventory history
- operator: decide regulated-strain refusal (existing such batches cannot continue), use-by rules, strainless inputs; apply CI patch
- flags: shares 116_upgrade_recovery.py with #224

## #231 | reporting / forecasting | head ee2ea3d8 | draft | checks 20 ok
- issues: #90, #208
- purpose: deterministic read-only lifecycle forecasting (historical_cohort_v1)
- development: partial (no persistence/provenance at inoculation/Spawn to Bulk, vc_lots label fields, print-daemon, 4x2 label)
- acceptance gaps: weights not calibrated on real history; physical label regression; browser/release acceptance not run; 121 test not in CI
- depends on: none (#224 numbering only; uses migration 110/108 contracts already in main)
- contracts/migrations: 121_lifecycle_forecasting (additive); re-registers 5 forecasting.* settings as implemented; existing test 108_application_settings.sql modified
- deploy: additive migration; rollback not stated
- operator: apply CI patch; review against real cohorts before persistence
- flags: #229/#230 comments describe 121 as held for lineage work/#228, but #231 (forecasting) is the one using it; no actual file collision seen

## #232 | QR analytics / privacy | head 79d04861 | draft | checks 20 ok
- issues: #81
- purpose: minimized QR scan reporting functions and explicit retention
- development: partial (phase B DB; no "Reports - QR Usage" page)
- acceptance gaps: synthetic only; browser/release acceptance not run; 122 test not in CI
- depends on: none; page waits for #224 export
- contracts/migrations: 122_qr_scan_analytics; v_qr_scan_analytics, mp_qr_analytics_*, mp_qr_log_apply_retention; settings (geography minimum, retention days); no n8n change
- deploy: retention is manual, dry-run default, IRREVERSIBLE; Cloudflare location headers needed for geography
- operator: decide the two retention values and geography minimum before first retention run; apply CI patch
- flags: BLOCKED: duplicate migration 122 with #227; must renumber (128 suggested) before both can merge; comment unanswered at capture

## #233 | shipping/fulfillment / packing slips | head d6ea199a | draft | checks 31 ok | base feature/196-carton-suggestion (stacked on #229)
- issues: #181, (#196 via base)
- purpose: generate, auto-print once and reprint packing slips
- development: partial (part of #181; no auto deletion of old slips)
- acceptance gaps: no real n8n, real printer, or browser acceptance; DB tests not in CI
- depends on: #229 (stacked; review only last commit)
- contracts/migrations: 126_packing_slips; new n8n workflow; print-daemon change (own job queue, new PACKING_SLIP* env x3); appsmith export new section; 066_shipping_* grants; render_woo_admission_decisions.py and check_appsmith_generated.py changed
- deploy: after #229: apply 126, import export, import+activate workflow, update print daemon config, --check-config, mp_packing_slip_configure automatic:false, test print, then automatic; restored DB copies do not print but physical server copy does (keep workflow inactive); rollback not stated
- operator: owner setup with merchant details/logo; enable automatic; add CI lines after #229's
- flags: must merge after #229; conflicts to be resolved with #223-#232, regenerate base and export

## #234 | specs: packaging profiles, image attachments | head 1ce68e3d | draft | checks 3 ok
- issues: #89, #13, #219, #81
- purpose: two proposed design specs, docs only
- development: partial (design and test plans only; no implementation)
- acceptance gaps: nothing implemented or tested
- depends on: none; future Appsmith work waits on #224
- contracts/migrations: none
- deploy: none
- operator: LINEAGE prefix/scope and notice text (#89); storage provider, backup scope, retention, photo policy (#13)
- flags: CHANGELOG/docs index only; low risk to merge independently

## #235 | shipping / delivery photos | head c989a41c | draft | checks 31 ok | base feature/181-packing-slips (stack #229 -> #233 -> #235)
- issues: #182, RootedOps#26, RootedOps#131, #127, RootedOps#417
- purpose: DB storage of one private, metadata-stripped photo per local delivery
- development: partial (part 1: no upload workflow, camera UI, customer email attachment)
- acceptance gaps: mobile Safari/Chrome; one approved live delivery; DB test not in CI; no resize/pixel check
- depends on: #233 and #229 (stacked); later email attachment should follow RootedOps#417 (same shipment_notifications.py)
- contracts/migrations: 127_delivery_photos; function mp_delivery_photo; mp_delivery_photo_purge(days) owner-only manual; 066_shipping_* grants
- deploy: no page or email uses it (no operator-visible change); rollback not stated
- operator: decide photo retention; add CI lines after #233's
- flags: merge last in stack

## #236 | release/migration tooling | head 0c22d291 | draft | checks 18 ok, browser-acceptance IN_PROGRESS
- issues: #186 (mentions #223, #227, #232)
- purpose: survey migration numbers across open branches; rotate only release-tagged SQL
- development: complete for the two stated gaps (#186 closure not stated)
- acceptance gaps: browser-acceptance still running; survey not wired into CI
- depends on: none
- contracts/migrations: no SQL; scripts/migration_manifest.py (survey, next-id --refs, rotate requires tag), release_upgrade_acceptance.py, DEVELOPMENT.md
- deploy: none
- operator: when to rotate 1.5.0 (cleaner BEFORE merging migration PRs; each open one then changes release target; rotation needs workflow edits); whether to run survey in CI (would fail every migration PR while any collision exists)
- flags: reproduced bug: rotating on #223's branch would archive 118 into v1.5.0 which lacks it, so merge #236 before any rotation (ordering inference from body)

## #237 | Appsmith import rehearsal (CI) | head 17921f97 | draft | checks 3 ok, browser-acceptance IN_PROGRESS
- issues: #159, #219, #109
- purpose: rehearse repeated imports into an existing Appsmith application
- development: partial/unproven (waiting for first real Appsmith run; results to be added)
- acceptance gaps: no real Appsmith run result yet
- depends on: not stated
- contracts/migrations: none; Makefile, e2e/appsmith/*, scripts/appsmith_identities.py, test_check_appsmith_generated.py
- deploy: none
- operator: not stated
- flags: blocked pending run; shares e2e/appsmith/run.sh with #222

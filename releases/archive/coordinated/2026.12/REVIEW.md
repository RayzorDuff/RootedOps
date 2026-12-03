# Coordinated release 2026.12 — operator review checkpoint

Prepared December 3, 2026. No final releases/tags published. The accepted December 3 baseline is preserved; concurrent OrgWorks PR181, MailFlow PR180, USPS and commerce feature branches are excluded and untouched.

| Component | Version | Accepted production commit | Candidate commit | PR |
| --- | --- | --- | --- | --- |
| RootedOps | 1.6.0 | d917417c4cc2c79a88a79efe2ce55e62cfa12e93 | This PR head; final identity resolved by annotated tag/receipt | [182](https://github.com/RayzorDuff/RootedOps/pull/182) |
| MushroomProcess | 1.3.0 | 3971fd4fb98ff0b77425de46dbcf7a70bc6e4f93 | d8d81a5a1b1d36802eeba053c2cd7b98ca338915 | [133](https://github.com/RayzorDuff/MushroomProcess/pull/133) |
| SignatureGate | 1.3.0 | 715284604da5caab0045903a1be46b722623d58b | 3ac736d7f2809f1bbca41297fa1ce1ef8561c84e | [54](https://github.com/RayzorDuff/SignatureGate/pull/54) |
| SignatureGate-Appsmith | 1.3.0 | a4550b04b955b74a993334a8ccd0456d59a3be1f | e10943affd9070632a81a04eec53c721a72c6c9f | [24](https://github.com/RayzorDuff/SignatureGate-Appsmith/pull/24) |

MushroomProcess follows 1.2.9 development and published 1.2.0 with minor 1.3.0. SignatureGate's planned 1.2.1 is superseded; both components remain synchronized at 1.3.0. RootedOps consolidates 1.5.x into the proposed stable 1.6.0 milestone.

## Issue audit

Initial counts 31/21/8/3 become 29/21/7/2 (63 → 59). Closed RootedOps #2 (catalog milestone), Appsmith #18 (production suggestions specifically confirmed) and SignatureGate #46 (superseded patch plan). The operator separately closed RootedOps #6 during this audit after confirming production NACHA files import into High Plains. Full dispositions/evidence are in ISSUE_AUDIT.md. #160 remains open for recurring grouped acceptance. #166 retains historical effective-configuration/portable-image and applicable functional gates; these were not erased by this audit.

## Change classification and adoption

SignatureGate and Appsmith: metadata/documentation/CI only. The existing production export/provenance regenerate byte-for-byte from the accepted source/descriptor pins. Do not pull or publish the application solely to display 1.3.0.

MushroomProcess: metadata/CI plus a focused Products navigation repair. Only the published/unpublished navMainNavigation dynamic registration arrays differ semantically in the canonical export; existing expressions, IDs, actions, datasource descriptors and unrelated JSON values are preserved. Read-only navigation checking no longer rejects equivalent JSON numeric formatting; write-path preservation remains. Before adopting changed runtime, import into the existing isolated review workflow and check Products → each existing navigation destination without issuing inventory/commerce writes. This targeted UI check remains a runtime-adoption gate; the accepted production export remains the rollback source.

RootedOps: metadata/documentation/CI/archive plus opt-in commerce timer fencing in backup-stack and signal cleanup. BACKUP_FENCE_COMMERCE_TIMERS defaults false; global backup mode stays default. Timer fencing has synthetic failure/drain/restart coverage but no new host execution. Unit/scheduler review and first scheduled grouped run are required before recurring adoption, not another full restore. See GROUPED_BACKUP_ADOPTION.md.

No new migration/workflow changes, image rebuilds, credential replacements or container recreation are needed for metadata. Already-applied SG Givebutter and MP053/064 remain recorded; do not rerun them.

## Validation

- RootedOps make release-check; bash syntax; cross-component manifest/version/workflow/migration/artifact hashes; byte-preserved archive compared to accepted Git tree.
- Commerce timer fencing: six synthetic tests (active-state preservation, writer failure, timeout, test isolation, restart retry and natural drain).
- Existing recovery-bundle (49 passed) and generated-profile producer regressions (6 passed), covering backup failure cleanup and drift/identity boundaries. These are synthetic tests, not repeated Test3/native acceptance.
- Catalog closure: 17 current batch/pilot/projection regressions passed; prior installed acceptance reused.
- SignatureGate release validator; pinned export/provenance reproduction; preparer/exporter/rebinder regressions passed.
- Appsmith suggestions and anonymous donor state regressions passed; operator confirmed production suggestions.
- MushroomProcess make release-check, provider-neutral fulfillment boundary and repeated deterministic Woo render passed.

Live CI results are attached to each PR. Final publication requires green current-head checks and operator review. The component manifest pins candidate commits; final reviewed merge commits are resolved externally with write_coordinated_release_receipt.py to avoid self-referential commit SHAs.

## Release limitations

Full commerce/payment/settlement/refund/reconciliation, delivery/carrier/USPS, paper-upload functional beyond configuration, optional Drive, QR continuity, wider private routing, portable-image/external prerequisites and the dedicated MP browser harness remain scoped future work. Cross-group backups are not globally atomic. Their open issues are not blanket release blockers to documenting the accepted baseline.

Before merging, review the two narrow runtime differences and their adoption gates; no assertion of their production acceptance is made. Before publishing tags, confirm green CI and scope acceptance. Before activating recurring grouped mode, complete exact unit/scheduler review; close #160 only after the first scheduled verified capture. These are distinct gates.

## Archive and rollback

35 phase directories moved byte-for-byte to releases/archive/1.5.x. index.json preserves original paths, content commits and file hashes, checked against accepted tree d917417. No published tag, GitHub release asset, private backup or Git history was removed. 1.5.45 notes remain at releases/v1.5.45. Existing release scripts and installer refer to VERSION/current release paths, not archived phase directories; no static old path consumers were found. Recover historical paths using their original commit or the index.

Private evidence remains private and was not copied into release files. Handoff/published evidence supports production acceptance; the original raw timer attachments and production evidence directory were not accessed here. Branches were created from exact accepted default heads; no concurrent branch was modified.

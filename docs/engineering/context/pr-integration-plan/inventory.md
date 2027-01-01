# PR inventory

Point-in-time record; see the [phase 2 record](phase2.md) for order and gates. Refreshed 2027-01-01T22:55Z through paginated GraphQL queries of every open PR.

- Checks: counts of the head commit's check runs. "pass" includes skipped-by-impact jobs and is CI evidence, not acceptance. "none" means the repository ran nothing.
- Base state: GitHub's mergeability against the PR's own base, not against other open PRs.
- In: the draft candidate that contains this head (for MailFlow, the PR that replaces it).
- Merged list: PRs merged since 2026-12-29.

## RootedOps

Default branch `main` at `e77dbc3c79`. Open: 52. Recently merged: 446, 444, 430, 402, 401, 400, 398, 395, 393, 392, 383, 382, 381, 378, 372, 371, 367, 366, 363, 354, 326, 305, 211.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #180 | `dfb4fd3430a905cbbac8ece37a6dbd944422ffec` | `51e4a17810` | main | draft | clean | 34 pass | #453 | #144: Prepare matched MailFlow custom release, recovery and acceptance |
| #181 | `d0ef84b9a510a49179783a1484166aa8c7fc6504` | `51e4a17810` | main | draft | clean | 37 pass | #453 | OrgWorks architecture and synthetic provisioning foundation (#178) |
| #385 | `cc8f37f124f4db97683f47d22aea2a2629a4455c` | `51e4a17810` | main | ready | conflicts | 36 pass | #452 | Deploy SignatureGate forward migrations through the coordinated deployment (#384) |
| #387 | `d5910e6d63165969ec8327cfb6519666285c15e3` | `cc8f37f124` | feat/384-signaturegate-forward-deploy | ready | clean | 61 pass | #452 | Report blocked and independent components from a full deployment plan (#384) |
| #388 | `dd3d4a8fa2e1f3f8169d3c99807be32ef4e80587` | `d5910e6d63` | feat/384-blocked-discovery | ready | clean | 67 pass | #452 | Manage SignatureGate n8n workflows with the shared installer (#303) |
| #389 | `91ec6f8b30bc38bd66d1e3447bd24c405005e1c7` | `dd3d4a8fa2` | feat/303-signaturegate-workflows | ready | clean | 67 pass | #452 | Fence and resume SignatureGate writers automatically (#384) |
| #390 | `c24c20c9c0329e6186fb4c2642e253b2a04e4d2b` | `91ec6f8b30` | feat/384-signaturegate-writer-fence | ready | clean | 35 pass | #452 | Rehearse a SignatureGate upgrade on a protected copy (#384) |
| #391 | `d390b78ee7411c6896560832ff4a5eca25538872` | `b7b4e5197f` | main | ready | clean | 7 pass, 3 fail | — | Run the isolated Appsmith Git qualification (MushroomProcess #219) |
| #397 | `455cba50bb0b5e2e27dc389cda6bfd50786582fa` | `393489c4af` | main | draft | conflicts | 39 pass | #450 | Backup recovery verification and dedicated Board document mount (#394, #148) |
| #410 | `0d5f0c43038e625b3739ee87c69462d711ff1ee1` | `393489c4af` | main | draft | conflicts | 33 pass | #451 | Commerce: processor-neutral payment contract and plan (#375, #374, #330, #373) |
| #411 | `a217e4fffe2e5d67678f56bdeb4d9a2984bc44f2` | `393489c4af` | main | draft | conflicts | 35 pass | #451 | Integration inventory, migration plan and drift check (#293) |
| #412 | `56b0e0322bdfc452aec04719ebdaeafd38253ecf` | `393489c4af` | main | draft | clean | 32 pass | — | Payroll: evaluate Bizmap US Payroll and propose a shared tax and NACHA component (#386) |
| #413 | `0a9639e8299b2aea7f0240247432a0f45c69bc5e` | `0d5f0c4303` | feature/375-payment-processor-contract | draft | clean | 34 pass | #451 | Commerce: ERPNext capture posting for a configured second processor (#375) |
| #414 | `114501abf358d092ed6a67a1958805a05d57aa97` | `393489c4af` | main | draft | clean | 32 pass | #450 | Payroll: add a W-2 preparation report (#386) |
| #415 | `b744b304f3d3017e00aa19a1d2eac16d4d0eedc5` | `0a9639e829` | feature/375-erpnext-processor-capture | draft | clean | 63 pass | #451 | Commerce: route a second card processor through the order worker (#375) |
| #416 | `d3bea6284cec5897ee23f246c3f72ca914470f24` | `393489c4af` | main | draft | conflicts | 33 pass, 2 fail | #451 | Installed inventory: containers and inbound n8n authentication (#403) |
| #417 | `2cce483656aac97c7d419127900a8f388940a2ed` | `a217e4fffe` | feature/293-integration-inventory | draft | clean | 32 pass, 2 fail | #451 | Customer notifications: n8n endpoint and inactive workflow (#405) |
| #418 | `c8f2b50fbdc621fc306c64ba8f6082c7c3c473a2` | `2cce483656` | feature/405-notifications-endpoint | draft | clean | 32 pass, 2 fail | #451 | Customer sync: versioned units, n8n endpoint and inactive workflow (#406) |
| #419 | `5ac84f84355d6d59df6be9d17794bfe884f2269a` | `393489c4af` | main | draft | conflicts | 32 pass | #452 | ERPNext: reverse a posted SignatureGate deposit once (SignatureGate #18) |
| #421 | `288e93a066582a1dabad100ac0a36e5f6b75950a` | `3ce345656a` | main | draft | conflicts | 32 pass, 2 fail | #450 | ERPNext: wait for complete site configuration and replace it atomically (#377) |
| #422 | `5137e2b14fc7d7f4b56a9b700357ef22a9290947` | `3ce345656a` | main | draft | conflicts | 34 pass | #450 | ERPNext: keep errors whose title grows when sanitized; clear cache on rollback (#360, #369) |
| #423 | `2cadc47eb9fa5f5b92664abc6d245ed036e2a4c2` | `3ce345656a` | main | draft | conflicts | 34 pass | #450 | Checkout: say what helps when an order is refused, and inventory the gates (#364, #346) |
| #424 | `2d81e2ea3943751cac8c393b2700dd8248e6d5bd` | `3ce345656a` | main | draft | conflicts | 34 pass | #450 | Explain refused manual completion and complete older cash orders (#355) |
| #425 | `a1b8a42384c0629b3922f89d899c5f67e0d4a21e` | `3ce345656a` | main | draft | conflicts | 34 pass | #450 | ERPNext: qualify image recovery on the recorded platform (#369) |
| #426 | `dd06e6cdd0385cf8cfbeed01f45f050bf3977125` | `3ce345656a` | main | draft | conflicts | 34 pass | #451 | ERPNext: read-only purchase receipt contract for MushroomProcess (#1) |
| #427 | `659757f39551d965d702a1a42b1188426f459555` | `3ce345656a` | main | draft | clean | 34 pass | #451 | Catalog: run a queued list refresh on demand through n8n (MushroomProcess #217, #297) |
| #428 | `ba8222ee6fffe39f1db31e4785b9264513356a0d` | `3ce345656a` | main | draft | clean | 33 pass | #451 | Commerce SEO: support Rank Math and optional noindex for hidden products (MushroomProcess #200) |
| #429 | `7d6cf7426729345807eb481f0e7774eed05a5018` | `3ce345656a` | main | draft | conflicts | 33 pass | #450 | Explain every order admission stop in plain words (MushroomProcess #170) |
| #431 | `727686b7bdfb60f8b6940b240aa94e7bc7e151b7` | `3ce345656a` | main | draft | clean | 32 pass | #450 | Test when a customer notification must not be sent (#255) |
| #432 | `05ae8417246f415307756691bcb91702490a6573` | `d0ef84b9a5` | feature/178-orgworks | draft | clean | 35 pass | #453 | OrgWorks workforce: synthetic onboarding, attendance, reviews and calendars (#186, #185, #184, #164) |
| #433 | `57969b71624a5f91a6759824a5cd48067b5639f4` | `29ed731735` | main | draft | conflicts | 35 pass | #450 | Keep ended board sessions ended and hide board pages from listings (#150) |
| #434 | `e21e58fd698034cbb1ab4a72cc79a5fad651b744` | `29ed731735` | main | draft | conflicts | 33 pass | #450 | Check integration identities across a real backup and restore (#302) |
| #435 | `d6c1eccea7ca801bf08f32bc935d809433883797` | `29ed731735` | main | draft | conflicts | 34 pass | #454 | BookWorks: one original-HTML lifecycle with adoption, preview and rollback (#15, #16) |
| #436 | `2636b048bf35e52fe279806d30dd5bba7283e87d` | `29ed731735` | main | draft | conflicts | 31 pass | #455 | AgentWorks: check branch rules and required checks against a reviewed contract (#370) |
| #437 | `65202ff50f1d0162788cc268f6e38db714bb2cdc` | `29ed731735` | main | draft | conflicts | 32 pass | #450 | Refuse published folders for wage exports; evaluate exports and Plaid profiles (#19, #7) |
| #438 | `f8bcdc8841b4d2d75dfc4995a35b25c92bbbe2db` | `57969b7162` | fix/150-board-session-boundary | draft | clean | 33 pass | #450 | Native WordPress access tests, blocked on a workflow change (#150) |
| #439 | `565f6b0ca42fca507d599aebb7507dc00e881dd8` | `29ed731735` | main | draft | conflicts | 34 pass | #450 | WordPress: find and reconcile settings hidden by a preserved Compose override (#166) |
| #440 | `eee544cb6f36e3f21ca2c262b5244774a97f71a5` | `29ed731735` | main | draft | conflicts | 31 pass | #455 | AgentWorks: worker isolation threat model (#335) |
| #441 | `d8ed1e83825b54e232d85dd569cd1a9cd22a127d` | `29ed731735` | main | draft | conflicts | 31 pass | #455 | AgentWorks: staged 0.2.0 roadmap (#368) |
| #442 | `d3dc4fef3443cab66fcb37203a9fdf4696bf3bdd` | `29ed731735` | main | draft | conflicts | 34 pass | #454 | Inventory danks.store hostnames and describe moving one service at a time (#152) |
| #443 | `2055272ea8206e6313912bc29f24bc2544c4a619` | `29ed731735` | main | draft | clean | 30 pass | — | Open PR inventory, bundle plan and release candidates (proposal) |
| #445 | `a19ed563adafc88b08a4b7e6031e59f06b68e78e` | `e77dbc3c79` | main | ready | clean | 34 pass | — | AgentWorks 0.1.6: admission activation, session retirement, reclamation and queued work (#368) |
| #448 | `a7016002ef5359190d68c39db1244af51930fc32` | `57969b7162` | fix/150-board-session-boundary | draft | clean | 35 pass | #450 | Board access: the Editor role alone no longer shows or edits board pages (#150) |
| #449 | `9f6c134d505fb101832754dcf9326dd2d026a373` | `e77dbc3c79` | main | draft | clean | 34 pass | #450 | CI: run payroll app tests and fix the flaky tax metadata concurrency test (#420) |
| #450 | `cdcaf6085f4279eb8b7631d3f2ab753217473807` | `e77dbc3c79` | main | draft | clean | 73 pass | candidate | Release candidate: RootedOps 1.8.1 corrective release (proposed, not tagged) |
| #451 | `38caf7d11498cd564171c82b64f7bf6afb5a310b` | `cdcaf6085f` | release/1.8.1-candidate | draft | clean | 38 pass | candidate | Integration candidate: commerce processors and n8n integration (#410-#428) |
| #452 | `9f23c387743e3d89ccdfde24c866713650f584af` | `cdcaf6085f` | release/1.8.1-candidate | draft | clean | 38 pass | candidate | Integration candidate: SignatureGate deployment and ERP reversal (#385-#390, #419) |
| #453 | `ce99a12cdea1ef12c64ee6ebe6295fd79dbdb331` | `cdcaf6085f` | release/1.8.1-candidate | draft | clean | 38 pass | candidate | Integration candidate: MailFlow release tooling and OrgWorks (#180, #181, #432) |
| #454 | `450e97e718766d647a2b4c082657a6b79b363665` | `cdcaf6085f` | release/1.8.1-candidate | draft | clean | 36 pass | candidate | Integration candidate: BookWorks publication and hostname inventory (#435, #442) |
| #455 | `2c2bcd46d37180fc166d540e917a6726258c576c` | `cdcaf6085f` | release/1.8.1-candidate | draft | clean | 25 pass, 5 pending | candidate | Integration candidate: AgentWorks governance, isolation and roadmap (#436, #440, #441) |
| #456 | `9f2c1a17891bbaf104b89f5cde0f958e3131752b` | `dd06e6cdd0` | feature/1-purchase-receipt-read-contract | draft | clean | 29 pass, 2 fail | #451 | Test: post the synthetic purchase return after its receipt (#1) |
| #457 | `2c702bafc47e9ba63c4f16b6fa3a42d56eaf2afe` | `e77dbc3c79` | main | draft | clean | 20 pending | — | Rehearsal: combined 1.8.1 candidate and release bundles (do not merge) |

## MushroomProcess

Default branch `main` at `b8ec141455`. Open: 18. Recently merged: 221, 220, 218, 216, 215.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #222 | `f6dfd153dac1facf43629e9463f53d3f38ae6b73` | `b8ec141455` | main | ready | clean | 5 pass | #239 | Qualify in-place Appsmith Git connection in isolation (#219) |
| #223 | `61540e0e9207ff37d047c9bd094b265e0da05bc1` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Accept card payments of a second processor and keep admitted tenders (#85) |
| #224 | `d32bcb4f8a53007810535f58bb2497e0d411d022` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Guard inventory transitions and edit location state policies (#210, #148, #82, #76) |
| #225 | `11edd5fad0dbefff8d7d03e0fd04620e815fd262` | `b8ec141455` | main | draft | clean | 18 pass | #239 | Inventory & Commerce Mapping: refresh reference lists on demand (#217) |
| #226 | `3c1d6181b61f8deeea30a717d2b8ec91b54a0c9b` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Review existing listings read-only before and after an upgrade (#179, #80) |
| #227 | `0064835ba17b6ead51218782dfc952153e64bf1b` | `b8ec141455` | main | draft | clean | 14 pass | #239 | Project ERPNext purchase receipts into ingredient inventory (#84) |
| #228 | `4fc6e2b1fbdcfe5cfa9ed257ab6ca9456aa1e761` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Canonical production lineage graph interface (#88) |
| #229 | `4ac8e60ba21f0b8799e9ceb4a0eb71e1f8abcf15` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Suggest a stocked carton in Shipment Preparation (#196) |
| #230 | `d391b203fd25bb618be64f3ab8e6c9b2a0216cb4` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Record material transformations, residual lineage and powder packaging (#98, #99, #100, #101) |
| #231 | `ee2ea3d8694563b884ebe0159d058dc23d32ff7f` | `b8ec141455` | main | draft | clean | 20 pass | #239 | Deterministic historical lifecycle forecasting layer (#90) |
| #232 | `79d0486133f74fbaebbf216a1753ff0903aa3c6b` | `b8ec141455` | main | draft | clean | 20 pass | #239 | QR usage analytics with minimization and retention (#81) |
| #233 | `d6ea199a61089dad98d8e6ee001561b296b7b959` | `4ac8e60ba2` | feature/196-carton-suggestion | draft | clean | 31 pass | #239 | Generate, print and reprint packing slips (#181) |
| #234 | `1ce68e3d8898141dd2541d858564bd5ee41b4e08` | `b8ec141455` | main | draft | clean | 3 pass | #239 | Stage the packaging profile and image attachment designs (#89, #13) |
| #235 | `c989a41cbaa98e07f87a57aa27cf4b9e221b4d02` | `d6ea199a61` | feature/181-packing-slips | draft | clean | 31 pass | #239 | Store a private photo of each local delivery (#182, part 1) |
| #236 | `0c22d29179e224a38754af8da1fca984734f48fa` | `b8ec141455` | main | draft | clean | 19 pass | #239 | Survey migration numbers across open branches and rotate only tagged SQL (#186) |
| #237 | `8c7a8924aac1ccf2faee0cc7d746f085e9383013` | `b8ec141455` | main | draft | clean | 5 pass | #239 | Rehearse repeated imports into an existing Appsmith application (#159) |
| #238 | `02d36e56e8a287a4ba18d4d0d7cac3e7ef1c1a11` | `0c22d29179` | fix/186-allocation-survey | draft | clean | 16 pass, 2 fail | #239 | Rotate the published 1.5.0 migration batch into 1.6.0 (#186) |
| #239 | `d8f0a1f5d201bafde6868e396dac4d05c029fcc3` | `02d36e56e8` | chore/186-rotate-migrations-1.6.0 | draft | clean | 16 pass, 2 fail | candidate | Candidate (do not merge): MushroomProcess 1.6.0 ordered integration of #222–#237 |

## SignatureGate

Default branch `main` at `503a8cf4b4`. Open: 8. Recently merged: 67, 66, 65, 63, 59.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #60 | `99da7058a390dd872a944130ad4a0ddabbe827c4` | `8494a9f0ef` | main | ready | conflicts | 5 pass | — | Name the missing objects when the source release is not proven (RootedOps #361) |
| #62 | `87e900cba519353aa33bbacb411234b9e484efd5` | `503a8cf4b4` | main | ready | clean | 9 pass | #73 | Support whole fresh and freezer tray release units (#61) |
| #68 | `f2e73619291e3f633b55e45cc546c4d57a42f678` | `87e900cba5` | feat/61-whole-tray-release | ready | clean | 5 pass | #73 | Regenerate the packaged Appsmith export from the #61 UI source |
| #69 | `1a56e762607e42e47c632195319e2cb24cf82c1b` | `503a8cf4b4` | main | draft | clean | 8 pass | #73 | Explain identity collisions and add deposit ERP reversal state (#14, #18) |
| #70 | `1950d48c3fa43048f739454083ef037a2d57fc5f` | `503a8cf4b4` | main | draft | clean | 8 pass | #73 | Participant appointment history from signed scheduling events (#50) |
| #71 | `c666f76c82bb91694e2230e04205d621a14b3030` | `503a8cf4b4` | main | draft | clean | 2 pass | #73 | Documenso practitioner wording checklist (#20) |
| #72 | `ae6f075eb0719f7dd4e6369a96f2ca14a32d985d` | `503a8cf4b4` | main | draft | clean | 6 pass | #73 | Specify the upgrade report and test it against the runner (#64) |
| #73 | `d8299310ed69531b87dd0cff72dcc1941a67359a` | `503a8cf4b4` | main | draft | clean | 9 pass | candidate | Integration candidate: SignatureGate 1.5.0 (do not merge) |

## SignatureGate-Appsmith

Default branch `master` at `32053d4fbe`. Open: 4. Recently merged: none.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #27 | `d51e9073b6e29e12914ca844139ede26d246593e` | `32053d4fbe` | master | ready | clean | 2 pass | #30 | Show and record whole-tray release units (SignatureGate #61) |
| #28 | `d98ecd75724ce0fccc129a294be4519ca9cbdf09` | `32053d4fbe` | master | draft | clean | 2 pass | #30 | Use configured terminology in Intake and donation messages (SignatureGate #20) |
| #29 | `c388c61a9baf7c807478830dcfaea76c5992f03b` | `32053d4fbe` | master | draft | clean | 1 pass, 1 fail | — | Draft Appointments page (SignatureGate #50) |
| #30 | `3eca7cd3214b4f05184533363a2582f1b4dbd999` | `32053d4fbe` | master | draft | clean | 2 pass | candidate | Integration candidate: SignatureGate-Appsmith 1.5.0 (do not merge or Git Pull) |

## BookWorks

Default branch `main` at `2d0c907ebd`. Open: 7. Recently merged: 10, 9, 6, 5.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #13 | `57017df4121f71a901c7353f94338c7d2c60f432` | `2d0c907ebd` | main | draft | clean | 1 pass | #19 | Enforce one path policy for every renderer input (#8) |
| #14 | `375ef2a4c6b7b78a56ddb53df5010d54f60bb0ab` | `2d0c907ebd` | main | draft | clean | 1 pass | #19 | Preserve polygon transparency in fallback map rendering (#12) |
| #15 | `54c7e4d2c1539f361359a867257749674e733993` | `2d0c907ebd` | main | draft | clean | 1 pass | #19 | Add a provider transport that enforces limits mid-transfer (#7) |
| #16 | `76c3d231688a8d4468be9e2af465a4a1fad1f1dd` | `2d0c907ebd` | main | draft | clean | 1 pass | #19 | Assess free historical archives and show how to record them (#11) |
| #17 | `1c9411a821cc4b8a9181a81aa1f3c0ee404a2728` | `54c7e4d2c1` | feat/bounded-provider-transport | draft | clean | 1 pass | #19 | Run reviewed adapters in reconstruction with approval and one budget (#7) |
| #18 | `f05d5da8bc1f2ee6dc0672ac0655ed8f2e11e992` | `54c7e4d2c1` | feat/bounded-provider-transport | draft | clean | 1 pass | #19 | Add an offline Library of Congress known-page adapter (#11) |
| #19 | `ca637f3cdbc4b0508080e1391cb0f3df504517a3` | `2d0c907ebd` | main | draft | clean | 1 pass | candidate | Integration candidate: BookWorks 1.2.0 engine changes (do not merge) |

## mailflow

Default branch `main` at `cb2dc40d72`. Open: 4. Recently merged: none.

| PR | Head SHA | Base SHA | Base | State | Base state | Checks | In | Title |
|---|---|---|---|---|---|---|---|---|
| #1 | `5c5675c98e613bae1c9d0649f17381d9439ea081` | `cb2dc40d72` | main | draft | clean | none | #4 | Custom release 1: multiple Google OAuth applications and bound mailbox renewal |
| #2 | `153b6225110f5922cd09c69ea67d325522a5c86d` | `cb2dc40d72` | review/managed-mailboxes-upstream-4.5.3 | draft | clean | none | #4 | Draft: administrator-managed individual IMAP/SMTP mailboxes |
| #3 | `f306f2341924cb80600a358d92691bf8a26bbd8a` | `153b622511` | feat/managed-mailbox-provisioning | draft | clean | none | #4 | Draft: scoped administrative machine credentials for mailbox provisioning |
| #4 | `627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9` | `cb2dc40d72` | main | draft | clean | none | candidate | Downstream maintenance: consolidated RootedOps MailFlow distribution (4.5.3-rootedops.2) |

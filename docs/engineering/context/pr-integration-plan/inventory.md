# PR inventory

Point-in-time record; see the [plan](README.md) for bundles and order. Captured 2027-01-01T12:47:10Z; states and checks re-read 12:51:06Z. No captured head had moved; RootedOps #440–#442 were opened in between.

Checks: ok = successful, skip = skipped by change-impact selection, fail/pending = failed or not finished. A successful check is CI evidence, not acceptance. "Conflicts" lists other open PRs (excluding stack ancestors) whose merge with this head conflicts outside `CHANGELOG.md`, tested with `git merge-tree`. Issues, dependencies, deployment, rollback and operator actions are in the per-PR detail files.

## RootedOps

Default branch at capture: `29ed731735d34cceb110a6baedd737da80296bd5`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #180 | `dfb4fd3430a905cbbac8ece37a6dbd944422ffec` | draft | main | 34 ok | #181, #425, #432 | #144: Prepare matched MailFlow custom release, recovery and acceptance |
| #181 | `d0ef84b9a510a49179783a1484166aa8c7fc6504` | draft | main | 37 ok | #180, #425 | OrgWorks architecture and synthetic provisioning foundation (#178) |
| #385 | `cc8f37f124f4db97683f47d22aea2a2629a4455c` | ready | main | 36 ok | #414 | Deploy SignatureGate forward migrations through the coordinated deployment (#384) |
| #387 | `d5910e6d63165969ec8327cfb6519666285c15e3` | ready | #385 | 46 ok, 15 skip | #414 | Report blocked and independent components from a full deployment plan (#384) |
| #388 | `dd3d4a8fa2e1f3f8169d3c99807be32ef4e80587` | ready | #387 | 52 ok, 15 skip | #414 | Manage SignatureGate n8n workflows with the shared installer (#303) |
| #389 | `91ec6f8b30bc38bd66d1e3447bd24c405005e1c7` | ready | #388 | 52 ok, 15 skip | #414 | Fence and resume SignatureGate writers automatically (#384) |
| #390 | `c24c20c9c0329e6186fb4c2642e253b2a04e4d2b` | ready | #389 | 27 ok, 8 skip | #414 | Rehearse a SignatureGate upgrade on a protected copy (#384) |
| #391 | `d390b78ee7411c6896560832ff4a5eca25538872` | ready | main | 3 fail, 7 ok | — | Run the isolated Appsmith Git qualification (MushroomProcess #219) |
| #397 | `455cba50bb0b5e2e27dc389cda6bfd50786582fa` | draft | main | 39 ok | #435, #439 | Backup recovery verification and dedicated Board document mount (#394, #148) |
| #410 | `0d5f0c43038e625b3739ee87c69462d711ff1ee1` | draft | main | 28 ok, 5 skip | — | Commerce: processor-neutral payment contract and plan (#375, #374, #330, #373) |
| #411 | `a217e4fffe2e5d67678f56bdeb4d9a2984bc44f2` | draft | main | 35 ok | #427 | Integration inventory, migration plan and drift check (#293) |
| #412 | `56b0e0322bdfc452aec04719ebdaeafd38253ecf` | draft | main | 18 ok, 14 skip | — | Payroll: evaluate Bizmap US Payroll and propose a shared tax and NACHA component (#386) |
| #413 | `0a9639e8299b2aea7f0240247432a0f45c69bc5e` | draft | #410 | 34 ok | — | Commerce: ERPNext capture posting for a configured second processor (#375) |
| #414 | `114501abf358d092ed6a67a1958805a05d57aa97` | draft | main | 18 ok, 14 skip | #385, #387, #388, #389, #390 | Payroll: add a W-2 preparation report (#386) |
| #415 | `b744b304f3d3017e00aa19a1d2eac16d4d0eedc5` | draft | #413 | 54 ok, 9 skip | — | Commerce: route a second card processor through the order worker (#375) |
| #416 | `d3bea6284cec5897ee23f246c3f72ca914470f24` | draft | main | 33 ok, 2 fail | — | Installed inventory: containers and inbound n8n authentication (#403) |
| #417 | `2cce483656aac97c7d419127900a8f388940a2ed` | draft | #411 | 32 ok, 2 fail | #427 | Customer notifications: n8n endpoint and inactive workflow (#405) |
| #418 | `c8f2b50fbdc621fc306c64ba8f6082c7c3c473a2` | draft | #417 | 32 ok, 2 fail | #427 | Customer sync: versioned units, n8n endpoint and inactive workflow (#406) |
| #419 | `5ac84f84355d6d59df6be9d17794bfe884f2269a` | draft | main | 18 ok, 14 skip | — | ERPNext: reverse a posted SignatureGate deposit once (SignatureGate #18) |
| #421 | `288e93a066582a1dabad100ac0a36e5f6b75950a` | draft | main | 32 ok, 2 fail | — | ERPNext: wait for complete site configuration and replace it atomically (#377) |
| #422 | `5137e2b14fc7d7f4b56a9b700357ef22a9290947` | draft | main | 34 ok | — | ERPNext: keep errors whose title grows when sanitized; clear cache on rollback (#360, #369) |
| #423 | `2cadc47eb9fa5f5b92664abc6d245ed036e2a4c2` | draft | main | 29 ok, 5 skip | — | Checkout: say what helps when an order is refused, and inventory the gates (#364, #346) |
| #424 | `2d81e2ea3943751cac8c393b2700dd8248e6d5bd` | draft | main | 29 ok, 5 skip | — | Explain refused manual completion and complete older cash orders (#355) |
| #425 | `a1b8a42384c0629b3922f89d899c5f67e0d4a21e` | draft | main | 34 ok | #180, #181, #432 | ERPNext: qualify image recovery on the recorded platform (#369) |
| #426 | `dd06e6cdd0385cf8cfbeed01f45f050bf3977125` | draft | main | 34 ok | — | ERPNext: read-only purchase receipt contract for MushroomProcess (#1) |
| #427 | `659757f39551d965d702a1a42b1188426f459555` | draft | main | 34 ok | #411, #417, #418 | Catalog: run a queued list refresh on demand through n8n (MushroomProcess #217, #297) |
| #428 | `ba8222ee6fffe39f1db31e4785b9264513356a0d` | draft | main | 28 ok, 5 skip | — | Commerce SEO: support Rank Math and optional noindex for hidden products (MushroomProcess #200) |
| #429 | `7d6cf7426729345807eb481f0e7774eed05a5018` | draft | main | 28 ok, 5 skip | — | Explain every order admission stop in plain words (MushroomProcess #170) |
| #431 | `727686b7bdfb60f8b6940b240aa94e7bc7e151b7` | draft | main | 27 ok, 5 skip | — | Test when a customer notification must not be sent (#255) |
| #432 | `05ae8417246f415307756691bcb91702490a6573` | draft | #181 | 22 ok, 10 pending | #180, #425 | OrgWorks workforce: synthetic onboarding, attendance, reviews and calendars (#186, #185, #184, #164) |
| #433 | `57969b71624a5f91a6759824a5cd48067b5639f4` | draft | main | 21 ok, 11 pending | — | Keep ended board sessions ended and hide board pages from listings (#150) |
| #434 | `e21e58fd698034cbb1ab4a72cc79a5fad651b744` | draft | main | 13 pending, 5 ok | — | Check integration identities across a real backup and restore (#302) |
| #435 | `d6c1eccea7ca801bf08f32bc935d809433883797` | draft | main | 7 pending, 5 ok | #397, #439 | BookWorks: one original-HTML lifecycle with adoption, preview and rollback (#15, #16) |
| #436 | `2636b048bf35e52fe279806d30dd5bba7283e87d` | draft | main | 7 pending, 3 ok, 1 skip | — | AgentWorks: check branch rules and required checks against a reviewed contract (#370) |
| #437 | `65202ff50f1d0162788cc268f6e38db714bb2cdc` | draft | main | 7 pending, 5 ok, 4 skip | — | Refuse published folders for wage exports; evaluate exports and Plaid profiles (#19, #7) |
| #438 | `f8bcdc8841b4d2d75dfc4995a35b25c92bbbe2db` | draft | #433 | 11 pending, 5 ok | — | Native WordPress access tests, blocked on a workflow change (#150) |
| #439 | `565f6b0ca42fca507d599aebb7507dc00e881dd8` | draft | main | 6 pending, 3 ok | #397, #435 | WordPress: find and reconcile settings hidden by a preserved Compose override (#166) |
| #440 | `eee544cb6f36e3f21ca2c262b5244774a97f71a5` | draft | main | 8 pending, 1 ok | opened after capture | AgentWorks: worker isolation threat model (#335) |
| #441 | `bbc1ac5b35f7d6d8f52d81dbaa8213f3c46cd7a5` | draft | main | 8 pending, 3 ok, 7 skip | opened after capture | AgentWorks: staged 0.2.0 roadmap (#368) |
| #442 | `d3dc4fef3443cab66fcb37203a9fdf4696bf3bdd` | draft | main | 9 pending | opened after capture | Inventory danks.store hostnames and describe moving one service at a time (#152) |

## MushroomProcess

Default branch at capture: `b8ec1414552e5a53bff75c610b4719d1f5432437`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #222 | `f6dfd153dac1facf43629e9463f53d3f38ae6b73` | ready | main | 5 ok | — | Qualify in-place Appsmith Git connection in isolation (#219) |
| #223 | `61540e0e9207ff37d047c9bd094b265e0da05bc1` | draft | main | 20 ok | #224, #227, #228, #229, #230, #231, #232, #233, #235 | Accept card payments of a second processor and keep admitted tenders (#85) |
| #224 | `d32bcb4f8a53007810535f58bb2497e0d411d022` | draft | main | 20 ok | #223, #225, #226, #227, #228, #229, #230, #231, #232, #233, #235 | Guard inventory transitions and edit location state policies (#210, #148, #82, #76) |
| #225 | `11edd5fad0dbefff8d7d03e0fd04620e815fd262` | draft | main | 18 ok | #224, #226, #227, #229, #230, #233, #235 | Inventory & Commerce Mapping: refresh reference lists on demand (#217) |
| #226 | `3c1d6181b61f8deeea30a717d2b8ec91b54a0c9b` | draft | main | 20 ok | #224, #225, #227, #229, #230, #233, #235 | Review existing listings read-only before and after an upgrade (#179, #80) |
| #227 | `0064835ba17b6ead51218782dfc952153e64bf1b` | draft | main | 14 ok | #223, #224, #225, #226, #228, #229, #230, #231, #232, #233, #235 | Project ERPNext purchase receipts into ingredient inventory (#84) |
| #228 | `4fc6e2b1fbdcfe5cfa9ed257ab6ca9456aa1e761` | draft | main | 20 ok | #223, #224, #227, #229, #230, #231, #232, #233, #235 | Canonical production lineage graph interface (#88) |
| #229 | `4ac8e60ba21f0b8799e9ceb4a0eb71e1f8abcf15` | draft | main | 20 ok | #223, #224, #225, #226, #227, #228, #230, #231, #232 | Suggest a stocked carton in Shipment Preparation (#196) |
| #230 | `d391b203fd25bb618be64f3ab8e6c9b2a0216cb4` | draft | main | 20 ok | #223, #224, #225, #226, #227, #228, #229, #231, #232, #233, #235 | Record material transformations, residual lineage and powder packaging (#98, #99, #100, #101) |
| #231 | `ee2ea3d8694563b884ebe0159d058dc23d32ff7f` | draft | main | 20 ok | #223, #224, #227, #228, #229, #230, #232, #233, #235 | Deterministic historical lifecycle forecasting layer (#90) |
| #232 | `79d0486133f74fbaebbf216a1753ff0903aa3c6b` | draft | main | 20 ok | #223, #224, #227, #228, #229, #230, #231, #233, #235 | QR usage analytics with minimization and retention (#81) |
| #233 | `d6ea199a61089dad98d8e6ee001561b296b7b959` | draft | #229 | 31 ok | #223, #224, #225, #226, #227, #228, #230, #231, #232 | Generate, print and reprint packing slips (#181) |
| #234 | `1ce68e3d8898141dd2541d858564bd5ee41b4e08` | draft | main | 3 ok | — | Stage the packaging profile and image attachment designs (#89, #13) |
| #235 | `c989a41cbaa98e07f87a57aa27cf4b9e221b4d02` | draft | #233 | 31 ok | #223, #224, #225, #226, #227, #228, #230, #231, #232 | Store a private photo of each local delivery (#182, part 1) |
| #236 | `0c22d29179e224a38754af8da1fca984734f48fa` | draft | main | 19 ok | — | Survey migration numbers across open branches and rotate only tagged SQL (#186) |
| #237 | `17921f971e52b4a22cb8f02723b404f730dd0dc5` | draft | main | 4 ok | — | Rehearse repeated imports into an existing Appsmith application (#159) |

## SignatureGate

Default branch at capture: `503a8cf4b4ff2224bf2bbfd38ac0de0e6c86931a`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #60 | `99da7058a390dd872a944130ad4a0ddabbe827c4` | ready | main | 5 ok | #62, #68, #69, #70, #71, #72 | Name the missing objects when the source release is not proven (RootedOps #361) |
| #62 | `87e900cba519353aa33bbacb411234b9e484efd5` | ready | main | 9 ok | #60, #69, #70 | Support whole fresh and freezer tray release units (#61) |
| #68 | `f2e73619291e3f633b55e45cc546c4d57a42f678` | ready | #62 | 5 ok | #60, #69, #70 | Regenerate the packaged Appsmith export from the #61 UI source |
| #69 | `1a56e762607e42e47c632195319e2cb24cf82c1b` | draft | main | 8 ok | #60, #62, #68, #70 | Explain identity collisions and add deposit ERP reversal state (#14, #18) |
| #70 | `1950d48c3fa43048f739454083ef037a2d57fc5f` | draft | main | 8 ok | #60, #62, #68, #69 | Participant appointment history from signed scheduling events (#50) |
| #71 | `c666f76c82bb91694e2230e04205d621a14b3030` | draft | main | 2 ok | #60 | Documenso practitioner wording checklist (#20) |
| #72 | `ae6f075eb0719f7dd4e6369a96f2ca14a32d985d` | draft | main | 6 ok | #60 | Specify the upgrade report and test it against the runner (#64) |

## SignatureGate-Appsmith

Default branch at capture: `32053d4fbe4f96bbe80383fec35b76c78e97af57`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #27 | `d51e9073b6e29e12914ca844139ede26d246593e` | ready | master | 2 ok | — | Show and record whole-tray release units (SignatureGate #61) |
| #28 | `d98ecd75724ce0fccc129a294be4519ca9cbdf09` | draft | master | 2 ok | — | Use configured terminology in Intake and donation messages (SignatureGate #20) |
| #29 | `c388c61a9baf7c807478830dcfaea76c5992f03b` | draft | master | 1 fail, 1 ok | — | Draft Appointments page (SignatureGate #50) |

## BookWorks

Default branch at capture: `2d0c907ebd5c203fe5e9f78cf90605e035cc7567`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #13 | `57017df4121f71a901c7353f94338c7d2c60f432` | draft | main | 1 ok | — | Enforce one path policy for every renderer input (#8) |
| #14 | `375ef2a4c6b7b78a56ddb53df5010d54f60bb0ab` | draft | main | 1 ok | — | Preserve polygon transparency in fallback map rendering (#12) |
| #15 | `54c7e4d2c1539f361359a867257749674e733993` | draft | main | 1 ok | #16 | Add a provider transport that enforces limits mid-transfer (#7) |
| #16 | `76c3d231688a8d4468be9e2af465a4a1fad1f1dd` | draft | main | 1 ok | #15, #17, #18 | Assess free historical archives and show how to record them (#11) |
| #17 | `1c9411a821cc4b8a9181a81aa1f3c0ee404a2728` | draft | #15 | 1 ok | #16 | Run reviewed adapters in reconstruction with approval and one budget (#7) |
| #18 | `f05d5da8bc1f2ee6dc0672ac0655ed8f2e11e992` | draft | #15 | 1 ok | #16 | Add an offline Library of Congress known-page adapter (#11) |

## mailflow

Default branch at capture: `cb2dc40d7295db570a0c895afe8bf06f86730085`

| PR | Head SHA | State | Base | Checks | Conflicts | Title |
|---|---|---|---|---|---|---|
| #1 | `5c5675c98e613bae1c9d0649f17381d9439ea081` | draft | main | none | #2, #3, #4 | Custom release 1: multiple Google OAuth applications and bound mailbox renewal |
| #2 | `153b6225110f5922cd09c69ea67d325522a5c86d` | draft | review/managed-mailboxes-upstream-4.5.3 | none | #1, #4 | Draft: administrator-managed individual IMAP/SMTP mailboxes |
| #3 | `f306f2341924cb80600a358d92691bf8a26bbd8a` | draft | #2 | none | #1, #4 | Draft: scoped administrative machine credentials for mailbox provisioning |
| #4 | `627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9` | draft | main | none | #1, #2, #3 | Downstream maintenance: consolidated RootedOps MailFlow distribution (4.5.3-rootedops.2) |

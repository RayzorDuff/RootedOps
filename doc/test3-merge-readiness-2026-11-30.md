# Test3 merge readiness and production adoption — November 30, 2026

This is an interim evidence-based readiness report. No listed PR is merged by this
work. Production is untouched. Candidate A and original recovery inputs are preserved.
An implementation can be reviewable while its operational acceptance remains open.

## RootedOps disposition

| PR | Exact reviewed head | Implementation / CI | Native acceptance and remaining gate | Predecessors / review disposition |
| --- | --- | --- | --- | --- |
| 168 | 36ca32b83322a485926c213a1f3223990685c055 | Recovery prerequisites implemented; Commerce integration, foundation and Fresh host CI pass | Existing restore, optional Authentik/MailFlow, keys, image and data audits pass; new independent C/B execution still pending | First recovery predecessor; draft pending clean-guest proof |
| 169 | 578da3d72574f35d68091f4a272ebf8627d3a9be | Private relay and HTTP preflight implemented; foundation/Fresh host CI pass | Loopback/recreation, four enabled systemd units/restarts, seven isolation checks, four post-restart application checks and five browser scope checks pass; controlled reboot remains | Contains latest 168 by explicit merge ancestry; draft pending controlled reboot |
| 172 | 997923ceee3207fc60d1acc0fcabd61f18bd91bf | Cron correction complete; Fresh host CI passes | Eight recreation checks and twelve-request targeted repeat pass; prior failed no-mutation preflight retained | Contains current 168; READY for operator review, merge only after 168 |
| 167 | ae6ce388e3d58e948991090f2e63dadd0da9c79e | WordPress runtime/parity/MU deployment implemented; WordPress, foundation and Fresh host CI pass | Native image/plugin/routes/WP-CLI/fulfillment/replay/rollback pass; actual cross-app/browser pickup/delivery/shipping, complete private comparison and repository-only recreation remain | Already open for review; operational completion still pending; coordinate 168/172 and 169 where private routing is required |
| 171 | 6315a542203690336f5d895d7f42708c51992739 | Grouped producer and offline exact image cache implemented; foundation/Fresh host CI pass | Accepted grouped/global/failure/timing/SQL classification and cron repeat preserved; independent C/B application restoration remains the principal gate | Single successor to closed, unmerged 162; keep draft until independent acceptance; do not enable production grouped mode |

The development integration branch `work/test3-clean-guest` at
9583d03f1c1139d214f11de505afc8768f329183 reconciles all five implementation heads,
the latest checkpoint and upstream main 0010d40eb99f82b0bf6da71fa3587540ee6d10ea.
Its full tree 51282a02b0086877105fd5b03546e61c2c17ee38 matches the reviewed local tree.
The final integration update changes documentation and MailFlow development tooling;
it does not alter the recovery source pinned inside the active guest at 879958b.
The earlier combined recovery tree passed 98 focused tests. Preserve these tests and
the separate phase/version entries when resolving eventual main integration.

## SignatureGate dependency and evidence

PR51 supplies the isolated browser harness. PR52 and PR53 are siblings stacked on
PR51, not substitutes for one another. PR52 contains the named export generator,
artifact provenance and legitimate historical-manifest CI correction. PR53 adds
capacity, practitioner, audit, administrative and release-query proof. Keep both
sets of tests when reconciling them; do not close issue 27 on source-only checks.

SignatureGate-Appsmith PR22 supplies the anonymous donation binding correction.
PR23 extends that source with optional UUID handling and actor-scoped agreement
lookup, and is stacked on PR22. PR52 now regenerates from exact reviewed PR23 source
9892be1b1b5615dde94efe011ce570ed73509618, with descriptor baseline
8497c9aee48dcc640854db693b1954c05e457b1d. Thus export adoption requires those source
fixes, rather than merging a generated artifact disconnected from its provenance.

The earlier named artifact passed capacity/practitioner twice, individual actor
audits, and eight administrative boundaries. Its location probe exposed a genuine
literal-null UUID error; that failure is preserved. Actual revised SQL contracts
now pass against the dedicated synthetic database. The new artifact at
e3c56533f0416ba99b50603b006960d8caf2a81c, SHA256
ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370,
was freshly imported as a third private synthetic clone: 17 pages, 250 native
queries and 225 JS actions, all 235 PostgreSQL queries bound to the existing exact
synthetic datasource. Repeated browser acceptance of this candidate PASSED: capacity 2x6, practitioner
2x11, administration eight, location/agreement five and individual actor three
checks. The read-only deliberate failure reporter at afdd36126d07eceae9a07921bc5e734fb06e6166
passed seven checks including screenshot/trace/HTML/JSON and owner-only modes. Its
earlier mode failure remains preserved. Original reset/full Playwright runs each
passed two tests with zero unexpected or flaky results.

Historical CI failure was caused by applying immutable v1.2.0 checksums to current
SQL after a legitimate forward migration. Historical provenance validation now
uses the exact historical schema/migrations with the unchanged validator; current
SQL mismatch and historical tamper still fail. No historical checksum or migration
was rewritten. Both regeneration and preparation checks pass at 8aed881e.

The functional issue 27 proof now satisfies its representative browser acceptance
gate, including reset reliability, unsafe-target refusal, isolated external traffic,
private failure artifacts and documented extension guidance. SignatureGate PR51,
PR52 and PR53 and Appsmith PR22/23 are now READY for operator review, unmerged.
Issue 27 stays open for consolidated review closeout; dependent MushroomProcess
readiness may proceed from the verified proof. A separate GitHub platform gate is
explicitly outstanding: bot-generated artifact head e3c56533 has run 46526172952
marked action_required with zero jobs. Earlier preparation/regeneration checks
passed at 8aed881e; do not label the unstarted current-head run successful or bypass
its platform requirement. Broader identity integration is a separate workstream.

## Proposed adoption sequence and rollback

1. Complete C and B independent restoration and representative application checks.
   C uses its own kernel/disk/daemon with no guest NIC and read-only source shares;
   B must use a distinct overlay of the frozen pre-recovery bootstrap disk. Preserve
   all failed observations, original bundles and A/C evidence. Do not reboot while
   controllers are active.
2. Review recovery 168, then test cron 172. Reconcile latest 168 into the private
   routing review and demonstrate service startup/recreation/reboot persistence.
   Complete remaining WordPress 167 cross-app/fulfillment/private configuration gates independently of
   unfinished broader identity architecture.
3. Review grouped-backup 171 as the sole producer successor, retaining global as
   the default. Complete deployment review of group ordering, exact prior-running
   set restoration, image availability, recovery keys, destination isolation,
   filesystem consistency, and failure handling. No cron activation in this work.
4. At a later explicitly authorized production rollout, begin with reviewed
   non-overwriting destinations and retained global captures. Observe an initial
   complete capture and restore receipt before considering a schedule change.
   Monitor command exit, capture duration, each group's stop/resume status,
   container identity/running-set drift, PostgreSQL readiness, separate user-facing
   HTTP recovery, checksum/inventory completeness, storage/capacity and alerting.
   ERP maintenance 503 is not user readiness. Test3 timing is not a production SLO.
5. Roll back capture scheduling/configuration to the retained global mode and
   known reviewed producer revision. Preserve successful and failed destinations,
   logs and keys; do not prune original inputs. Investigate any incomplete writer
   resumption before another capture. For application rollout, retain prior exact
   images, private configuration and persistent data; avoid destructive restore
   over an existing accepted environment.

No production permission, credential, provider, webhook, email, payment or postage
activation follows from isolated acceptance. PR merges remain an operator action.

## Later native evidence: persistence and WordPress cart

The routing predecessor merge 578da3d7 passed current-head foundation and Fresh host
CI. Four systemd units are enabled/active and survived deliberate service restarts:
rootedops-test3-sg-appsmith, sg-postgres, authentik and wordpress (all .service).
Exact reviewed relay source is root-owned under /usr/local/lib/rootedops-test3,
SHA256 133164acd8761009324f4a988e12840343f75b406e1182784c8d316e2babaee4.
Seven installation/isolation assertions passed, with exact original container set
and loopback-only listeners. Appsmith/WP/Auth HTTP200 plus dedicated DB marker passed;
post-restart fresh browser location/agreement scope repeated all five checks.
Do not mistake service restarts or a Work surface restart for a host reboot.

WordPress now has limited real browser cart acceptance: a separately marked synthetic
product, checkout HTTP200, expected 1.23 total/free pickup, Ship exposing address
controls, synthetic address persisted in the server cart, and switching back restores
pickup. Order count and synthetic stock remain unchanged. External Clover SDK and
all order-placement/provider requests were blocked. Only pickup returned for the
artificial address: delivery and carrier rate scenarios are explicitly NOT passed.
Earlier empty-cart redirect interception failure is retained; native empty checkout
correctly redirects to cart. Private receipt test3-wp-checkout-inspection-1796079151295.

Candidate C is still loading the verified image cache under software emulation;
last inspected progress seven loaded-image receipts, 43.82 GiB free. Its full restore
has not started. B has not started. No host reboot while either controller is active.

## December 1 fresh native checkpoint

The original Candidate C guest passed archive-only ERP hostname validation and
shut down with exit 0. The new isolated retry is in progress. Its independent
data and application receipts are pending, as are B restoration and reboot.
See the continuation for exact receipt and process references. Keep PR171 draft,
retain global backup mode, and preserve both failed and retry guest evidence.

The connector confirmed all 12 requested PRs open and unmerged before these
updates. The prior table's exact unchanged application heads were verified.
SignatureGate #27 remains closed completed and MushroomProcess #109 retains
the verified browser-testing foundation. The two artifact CI runs still
show action_required, and the checks with empty PR-run lookups remain unknown.

- PR168 now includes the ERP archive correction at `0ccf8d0b130dd7eae687e33df6d0385707ce163c`.
  It passed 20 focused host tests locally. The older CI results in the table
  apply to the earlier head. Review updated CI and reconcile PR169 and PR172
  with the new predecessor before eventual merge.
- Integration `1862164b47525d822df3a0fb06d35376b14a6c1c` passed 86 focused
  tests. The correction belongs in PR168, and PR171 adoption depends on this
  recovery path plus complete independent B/C receipts.
- PR171 at `de35b28f13a5b456dc9fe42168bca0da41b9b588` passed Fresh host
  recovery (46666247555) and Commerce foundation (46666247421) before this
  evidence update.
- PR174 remains draft at `9a9750ae0768325b134c02b4704d7d9402ebdbc1`. The earlier
  head `91f42cd` passed Fresh host recovery (46663074482) and Commerce foundation
  (46663074531). Test3 verified repeated non-root installation of the pinned
  CLI, detached execution in tmux, existing interactive login status and
  routine fresh-session execution without approval prompts. The runtime
  rejected a recursive cleanup command. Full fresh-host optional bootstrap
  and behavior after another resume remain unverified.
- Issue #148 has a preserved disposable local FUSE receipt with eight passing
  checks including mount-loss refusal, no fallback exposure, remount and
  container rebind. The earlier daemon-start timeout remains preserved.
  Remote board-document authorization and boot ordering remain separate.

### Exact current-head CI and independent regression results

| PR | Head | Current-head returned PR workflow runs |
| --- | --- | --- |
| RootedOps #168 | `0ccf8d0b130dd7eae687e33df6d0385707ce163c` | Commerce foundation 46684676006, Fresh host recovery 46684675986, Commerce integration contracts 46684675966 all passed |
| RootedOps #171 | `76808e83066c0a9bd2f5d772362517d0d62d9e0e` | Commerce foundation 46685674992 and Fresh host recovery 46685674135 passed before this documentation update |
| RootedOps #174 | `9a9750ae0768325b134c02b4704d7d9402ebdbc1` | Commerce foundation 46685007816 and Fresh host recovery 46685008136 passed |

Four PHP suites passed in the exact restored WordPress image with network none,
a read-only repository and disposable tmpfs. They covered the Authentik
WordPress pilot, board document resolver, hierarchy and supplements.
Two Working Documents manifest tests, four hostname tests, nine Authentik
tests, four private upstream tests and seven WordPress production configuration
tests passed on the clean-guest integration. All four private upstream units
were active. Direct board HTTP revocation, provider renewal and organization
authorization still require isolated end-to-end fixtures. Reboot remains
gated by active recovery work.

The exact MushroomProcess PR131 checkout passed the Woo pack/dispatch workflow
configuration and Appsmith operator smoke scripts. This is source-level
evidence. Full isolated n8n execution still requires a synthetic PostgreSQL
ledger, dedicated authenticated webhook and WordPress credentials, and a new
synthetic order separate from the preserved browser/HTTP fixtures. Delivery
and carrier-rate behavior, browser-driven fulfillment and a historical private
WordPress override remain open. The latter needs the original private override
or an equivalent pre-change effective configuration receipt.


### Recovery predecessor reconciliation

PR169 at `d76db0ec66ab8451dfe1199bd9cfd5560d8af2f6` and PR172 at
`89781c5049bf23706c6b063cfc0e3b1f9c854017` each contain the updated PR168
head as an explicit parent. Focused host recovery passed 20 and 21 tests
respectively. Current-head Fresh host recovery passed for both (46687014343
and 46687020299); PR169 Commerce foundation also passed (46687012839).
PR171 at `a02a08e06a7a825681565be2b365b8ae7fd81e92` passed Fresh host
recovery (46686748354) and Commerce foundation (46686748356). Preserve the
private routing reboot gate and the already accepted cron recreation evidence.
The clean-guest integration records both development branch ancestries with
the established offline-cache and WordPress MU preparation paths intact.

The PR131 workflow export has a production-default Woo list URL and a canonical
ledger site key. An isolated test import must route the Woo request to its
synthetic fixture and use an isolated database and credentials before enabling
the webhook. The dry workflow smoke and prior adapter browser receipt do not
establish that runtime integration.

### December 2 independent recovery status

Candidate C retry image preparation passed. The restore reached ERP MariaDB
and failed before creating the ERP database because the entrypoint's
temporary startup timed out before credential setup. A bounded continuation
is verifying the earlier imports and will initialize a separate ERP volume
before running the ERP/bind tail and full independent data audit. Both
existing C disks, the original recovery inputs, and failure receipts are
preserved. See the continuation for process and receipt identities.

C independent data and application receipts, B independent acceptance, and
controlled reboot remain pending. PR171's adoption gate remains open and the
global backup rollback remains in place. PR174 retains the confirmed
fresh-session execution observation. Production is untouched and the
rehearsal PRs remain unmerged.

Candidate C completed the checksum, archive/inventory, prepared-image and
running-database checks at 03:47 UTC. The bounded continuation is rechecking
the already imported PostgreSQL and WordPress table counts. C and B acceptance
and controlled reboot remain pending. All four private relays are active
and loopback-only in the retained pre-reboot baseline.

### December 2 PostgreSQL gate and bounded continuation

All 610 PostgreSQL table counts passed on the C retry. The private
continuation then exited on a WordPress dump filename error before
ERP mutation. The successor reuses the completed counts on the sealed
offline guest and checks the actual WordPress archives before proceeding.
Independent C data and application acceptance, B and reboot remain gated.

PR174 at `c2bd69017e4486915bd24ab8366a73a638eec174` adds the Test3
persistent terminal and controller operating model, narrow recovery
continuation and measured emulation constraints. It retains the fresh
versus resumed approval observation and native Git authentication limits.
Full optional bootstrap was not rerun on Test3.

The corrected continuation passed both WordPress count checks and completed
separate-volume ERP initialization, authenticated startup and SQL restore.
The failed volume and its diagnostics remain preserved. The independent
audit is in progress. Candidate B and reboot remain gated. PR174's exact
head passed Commerce foundation (46878617325) and Fresh host recovery
(46878617273).

Candidate C independent **data acceptance passed** at 12:53 UTC on the
separate retry guest. The audit verified 22 image identities and platforms,
43 archive trees, 610 PostgreSQL table counts across seven databases, and
1,008 MariaDB tables and 65,202 rows across three databases. Local keys,
ERP encryption identity and writer isolation passed. C representative
application acceptance is active. B and reboot are pending. PR171 remains
gated and global backup mode remains the rollback.

C application acceptance has partial proof for ERP site files, signing and
MailFlow decryption. The live Authentik server reached healthy. Its synthetic
administrator and remaining application checks are running under the
corrected bounded continuation. B remains stopped pending the complete C
application receipt, unchanged-source checks and graceful shutdown.

### December 2 Candidate C application acceptance and B launch

C independent data and eight representative application assertions passed.
This includes both WordPress sites, MailFlow encrypted credentials, Authentik
health plus a synthetic administrator, ERPNext live database read, ERP site
files, test signing material and offline isolation. The final original C
checksum check passed. The accepted guest shut down gracefully with exit 0
and its disk is preserved. The previous failed ERP guest and volume remain
preserved.

B launched at 13:23 UTC only after the C acceptance and shutdown receipts,
strict A/B/C original-input checksums and the clean bootstrap and B source
identity checks. B data and application acceptance, reboot, and the separate
live application and identity gates remain open. Keep PR171 unmerged and
grouped production backup disabled. Global mode remains the rollback.

B clean-target prerequisites passed after a bounded preparation continuation.
The first attempt stopped on `growpart NOCHANGE` because cloud-init had already
expanded the root disk. The successor verified the exact offline B guest,
existing filesystem capacity, empty Docker state and read-only source shares.
B independent data and application acceptance remain pending. The active
guarded watcher owns those phases and leaves reboot pending.

B verified its private image cache and entered offline image loading at
13:47 UTC. B data and application receipts are pending. The fenced native
controller and watcher remain active with durable stage and outcome receipts.
The global backup rollback remains in place until independent B acceptance
and the remaining adoption review pass.

### December 3 B preparation correction

B completed its image-cache load. The strict bundle validator rejected an
unlisted `.DS_Store` before restoration. The original input remains intact.
The bounded continuation uses a verified, read-only, manifest-exact view
and the unchanged validator on the existing offline guest. B data and
application acceptance and controlled reboot remain pending. C acceptance
remains valid. PR171 remains gated and global backup mode is the rollback.

### Adoption and rollback checklist

- After B independent data, application, checksum and shutdown receipts pass,
  review PR168 recovery prerequisites before PR172 and PR169. Review PR171
  against those accepted contracts. Keep the existing global schedule and
  verified destinations through the review. Repository CI and native
  independent recovery are distinct gates.
- For a separately approved rollout, record the exact producer revision,
  current schedule and effective `BACKUP_QUIESCE_MODE`. Retain the latest
  verified global capture and the known-good global configuration. First
  run one supervised grouped capture to an approved distinct destination
  with `BACKUP_QUIESCE_MODE=grouped`. Validate the full manifest, checksums,
  image platforms, volume inventory, required keys and independent restore
  and application receipts before proposing a schedule change.
- Record group stop/capture/resume timestamps, original versus final writer
  sets, command exit, destination completeness, disk headroom and end-user
  probes. Alert on any failure, missing receipt, stalled group, source-writer
  drift, incomplete destination or failed application probe. Compare measured
  interruption with the recorded global baseline. Record maintenance responses
  separately from application readiness.
- On a failed gate, cancel further grouped runs, preserve the failed capture
  and logs, and restore the reviewed global schedule and
  `BACKUP_QUIESCE_MODE=global`. Verify the prior writer set, user-facing
  services and a new global capture with a complete receipt before resuming
  normal operations. Preserve all earlier inputs and accepted disks.

PR176 at `c23184289acf657ffe6287b56854716951999eec` is a separate draft.
Its current-head orchestration and Fresh host recovery CI passed
(46886544229 and 46886544289). Its native acceptance remains separate from
this rehearsal. The B inventory finding was recorded in issue #175.

B's strict offline image preparation passed at 01:53 UTC and the guarded
controller started the restore. PR171 remains gated on successful B data and
application receipts. Current-head CI was rechecked across the recovery and
application PRs. The two generated-artifact workflows still report
`action_required` (46526172952 and 46533589005); the workflows with empty
current-head results have no fresh CI verdict.

### December 3 orchestration preflight

PR176's current reviewed head is `b48a718760969a1a87ccd2a78c0994151a3f5981`.
The independent small-trial integration `a4fc86e2fb3a984be13c38c62865f2b65699d831`
contains #168, #171 and #176 and passed all 89 focused tests and release
validation. Native B was still restoring at the last observation. The host
has not been released to the package, and no fixture guest has started.

The small trial covers orchestration only. Its result will not certify the
nine native application scopes. SignatureGate still needs a distinct tracked
reviewer-denial assertion and MushroomProcess needs its existing-harness
prerequisite under #109. Other producer runs require pinned deployed versions
and private reviewed synthetic fixtures, fingerprints and credentials. The
PR176 trial is separate from PR171 grouped-backup adoption.

B passed seven PostgreSQL imports and table comparisons. The first MariaDB
import stopped on authentication after temporary initialization timed out.
The bounded continuation preserves the failed volume and uses separate
initialized volumes, the exact pinned images, authenticated readiness and
the unchanged independent audit. B and grouped adoption remain gated.

PR176 head `b48a718760969a1a87ccd2a78c0994151a3f5981` passed current-head
Persistent recovery orchestration (47010971005) and Fresh host recovery
(47010971039). The original release gate refused to start the separate small
trial after B failed. The successor requires successful B receipts before
provisioning either fixture guest.

The first MariaDB continuation's empty-volume attempt was preserved. The
corrected explicit server command passed authenticated initialization on a
separate Rooted Psyche volume. Dank and ERP initialization, the restore tail,
independent B data and application acceptance, the packaged native trial and
controlled reboot remain pending.

B completed the data restore tail after successful authentication on all
three separately initialized MariaDB volumes. The independent data audit
began by 05:15 UTC. B application acceptance, shutdown, the native package
trial and reboot remain pending. Grouped mode is still disabled in production.

B independent data acceptance passed with exit 0 at 05:46 UTC, including
22 image identities/platforms, 41 archive trees, 610 PostgreSQL tables and
1,008 MariaDB tables totaling 64,986 rows. The representative application
probe is now active. The backup recoverability evidence is distinct from
full commerce, identity-provider and board revocation certification.

### December 3 original recovery release

Independent A, C and B recovery acceptance is complete. B's eight
representative application assertions, final original checksum check and
graceful shutdown passed by 06:03 UTC. The separately initialized MariaDB
volumes required the pinned temporary startup allowance and authenticated
readiness. The previous failed volumes and source evidence are preserved.
The manifest-exact view was required for B's unlisted .DS_Store, using the
original checksum manifest and unchanged strict validator.

The B result closes the independent recovery gate for PR171 and PR168
review. The published supervised rollout, monitoring and global-mode rollback
checklist remains applicable. Do not change production scheduling as part
of review. PR172 and PR167 remain reviewable for their scoped proofs.
PR169 still has a controlled host reboot and post-reboot routing gate.
The independent PR176 small trial is active and is not a prerequisite
for PR171 review or eventual separately authorized adoption.

PR168 and PR171 are now ready for operator review and remain unmerged. The
independent A/B/C receipts resolve the recovery gate; outstanding browser,
carrier and live identity work does not gate review of those recovery PRs.

PR176's first trial failed before reaching QGA because the fixture exceeded
its 1 GiB QEMU container limit. Docker recorded exit 137 and OOM true;
fixture two was never started. The corrected PR176 head
`c78a4721a99785672db28c66470633053240e72d` keeps 512 MiB guest RAM, permits
2 GiB container memory and reports exited or OOM startup promptly without
redispatch. The focused suite passed 90 tests. The package retry is separate
from accepted B/C and uses a new sealed clone and new overlays.

PR176 head `40c1416b5c3143183c21edb8ba6fcdef57fd16e0` includes the fresh-plan
driver check, bounded QEMU translation cache and explicit cloud-init Git home
from native startup observations. The full exercise remains gated on native
interruption, reconciliation and two sequential graceful shutdown receipts.
RootedOps PR174 exact-head CI (46878617325 and 46878617273) and the existing
Test3 CLI, npm, Node.js and detached terminal were verified. The optional
bootstrap installer and initial interactive sign-in remain fresh-host checks.

### December 3 consolidated review snapshot

Use the exact heads and review status below for the December 3 integration
review. Earlier sections retain the chronology of each native attempt.

| PR | Exact reviewed head | Current-head runs and gates |
| --- | --- | --- |
| RootedOps #168 | `0ccf8d0b130dd7eae687e33df6d0385707ce163c` | 46684676006, 46684675986 and 46684675966 passed. A/B/C accepted. Ready. |
| RootedOps #172 | `89781c5049bf23706c6b063cfc0e3b1f9c854017` | 46687020299 passed. Recreation and targeted cron acceptance passed. Ready after #168. |
| RootedOps #169 | `d76db0ec66ab8451dfe1199bd9cfd5560d8af2f6` | 46687014343 and 46687012839 passed. Test3 pre-reboot probes passed for four enabled loopback services. Pending controlled reboot. |
| RootedOps #171 | `a02a08e06a7a825681565be2b365b8ae7fd81e92` | 46686748356 and 46686748354 passed. Grouped capture and three independent acceptance records support review. Ready. |
| RootedOps #167 | `ae6ce388e3d58e948991090f2e63dadd0da9c79e` | 46277820397, 46277820362 and 46277820350 passed. Scoped runtime proof passed. End-to-end commerce remains open. |
| RootedOps #174 | `6c8434309d21c83e851e50b315e1ebb271ac1b54` | 47048924884 and 47048924782 passed. Existing-host CLI proof documented. Optional fresh bootstrap, initial sign-in and maintained Node runtime remain open. |
| RootedOps #176 | `e26fb2d47ad7b5012ccc287dd7442c7d2635b095` | 47048681693 and 47048681670 passed. The package now treats QGA powerdown as asynchronous and verifies exit from the exact container. Native exercise pending. |
| SignatureGate #51 | `6357cf1895a623747cb465b337ad8f01b2b53a56` | Existing native browser harness accepted. No current-head PR workflow returned. |
| SignatureGate #52 | `e3c56533f0416ba99b50603b006960d8caf2a81c` | Representative native acceptance passed for the revised artifact. 46526172952 requires action. |
| SignatureGate #53 | `afdd36126d07eceae9a07921bc5e734fb06e6166` | Existing native role and private failure proofs passed. No current-head PR workflow returned. |
| SignatureGate-Appsmith #22 | `f1e7b0afc0c4c0d9ab43a93921d6729869255fc5` | 46288335080 passed. Source predecessor to #23. |
| SignatureGate-Appsmith #23 | `9892be1b1b5615dde94efe011ce570ed73509618` | Source pinned in SignatureGate #52. No current-head PR workflow returned. |
| MushroomProcess #131 | `11cc899735735707c2be4caad1a918e48551dfd5` | Workflow configuration and browser navigation evidence exist. 46533589005 requires action. |

Review RootedOps #168 first. #172 and #169 follow their recovery predecessor
for respective cron and routing changes. Review #171 after #168 with the
published supervised production procedure and global-mode rollback. #167's
runtime scope can proceed through review while the commerce gate stays open.
Use the Appsmith #22 then #23 source chain and SignatureGate #51 harness before
integrating sibling #52 and #53 work, honoring their current-head CI gates.
Review #174 as optional host tooling. Review #176 independently after its
pinned recovery predecessors and native synthetic proof. PR171 adoption uses
its independent B/C receipts and retains the known-good global schedule.

The native FUSE receipt was rechecked and records all eight passing
mount-loss, fallback, remount and container-rebind assertions. Live board
document revocation needs an isolated board membership and private document
fixture. Remaining commerce requires the dedicated n8n ledger, authenticated
webhook and WP permissions, fresh synthetic order and isolated delivery/rate
fixtures. Historical runtime parity needs the private override or effective
pre-change reference. Broader native application production receipts remain
subject to each producer's private source, credential and deployed-version
requirements.

PR176 exact head `4cb6d11bb03f877aefbc18cd0daa50a858e4d454` passed
orchestration CI 47049873259 and Fresh host recovery CI 47049873269.
The identical tested PR tree ran in integration
`d40c9ede700cb3eaeb22be9b865e81b00206459c` and passed the complete two-guest
native synthetic SQLite trial, 92 focused tests and release validation.
Both actual QEMU exits were 0 without OOM, with verified sequential
execution, duplicate rejection, worker survival, receipt reconciliation
and a safe phase boundary. The terminal evidence is posted in #175 and
#176. Scope is synthetic orchestration. The nine full native application
scopes retain their documented prerequisites.

## Final operator closeout — December 3, 2026

This section supersedes earlier provisional status entries. Production was
untouched and every PR remains unmerged.

### What passed

| Scope | Evidence |
| --- | --- |
| Candidate A | Independent data recovery and representative applications accepted from original `20261128-073001`. Acceptance retained without rerun. |
| Candidate B | Independent data and eight application assertions accepted by 06:03 UTC. 22 exact images/platforms, 41 archive trees, 610 PostgreSQL table counts across seven DBs, and 1,008 MariaDB table counts totaling 64,986 rows across three DBs. Required keys, original checksums, isolation, and shutdown exit 0 passed. Failed MariaDB and inventory evidence and original backup retained. |
| Candidate C | Grouped source `20261130-113111` accepted independently. 22 exact images/platforms, 43 archive trees, 610 PostgreSQL and 1,008 MariaDB table counts totaling 65,202 MariaDB rows. Required keys, eight application assertions, unchanged input checksums, offline isolation and graceful shutdown passed. Both C disks retained. |
| Grouped capture | Prior grouped/global captures, writer availability, failure recovery, checksum and consistency classification remain accepted. The grouped mode is per-group consistent. The transient SQL differences are retained in the earlier capture comparison. |
| Orchestration | Sealed integration `d40c9ede700cb3eaeb22be9b865e81b00206459c`, with #168 and #171 plus PR176 source `e26fb2d47ad7b5012ccc287dd7442c7d2635b095` and base `0010d40eb99f82b0bf6da71fa3587540ee6d10ea`. Tested PR source tree matches current #176. Native SQLite trial completed 26 phases in 1640.6 seconds. Actual worker survived interruption; duplicate exit 2, single restore per guest, receipt reconciliation, safe boundary and two readiness attempts per guest passed. Max observed concurrency one. Both exits 0 without OOM. Sampled peaks 720 and 719 MiB. All 92 tests and release validation passed. |
| Reboot | Guard exit 0. New host boot at 06:56:46 UTC. Initial verifier restarted six exact fixture IDs then timed out because two superseded enabled relay units owned the intended loopback ports. Preserved exit-1 receipt. After disabling those superseded units, the same-boot re-verification against the original baseline passed exit 0 on the first check. Four relays, 24 expected running containers and preserved stopped/unstarted guests matched. No restore replay or second reboot. |

Representative restored application acceptance includes Authentik, MailFlow
decryption, both WordPress installations and ERP application/database access.
Complete workflow certification still requires isolated n8n and browser
fulfillment, delivery/carrier fixtures, historical effective WordPress
configuration, provider and board revocation acceptance, and the nine producer
specific prerequisites. SignatureGate needs a tracked reviewer-denial assertion
for the producer and MushroomProcess still needs the reusable harness under
#109. Existing browser and eight-check local FUSE evidence remains valid.

### PR inventory

The GitHub open search returned nine RootedOps PRs. Related cross-repository
PRs are included for dependencies and explicit deferrals. Run IDs are exact
head observations. An empty search does not establish a CI pass.

| PR | Exact head | Current base | Exact-head CI | Disposition |
| --- | --- | --- | --- | --- |
| RootedOps #114 | `a278314899c8b9ec045c9a164643bd8be7090b21` | feature/commerce-clover-capture | 43872276221 success, 43872276220 success, 43872276003 success | Draft. Separate Clover accounting. Its capture base is already in main. Needs redacted funding, fees, and matching bank evidence. |
| RootedOps #167 | `ae6ce388e3d58e948991090f2e63dadd0da9c79e` | main | 46277820397 success, 46277820362 success, 46277820350 success | Open for scoped review. Preserve the historical override reference and finish isolated commerce and repeatable repository-only deployment before activation. |
| RootedOps #168 | `0ccf8d0b130dd7eae687e33df6d0385707ce163c` | main | 46684676006 success, 46684675986 success, 46684675966 success | Ready. Independent A/B/C recovery gate passed. |
| RootedOps #169 | `d76db0ec66ab8451dfe1199bd9cfd5560d8af2f6` | feature/test3-recovery-preflight | 46687014343 success, 46687012839 success | Ready for scoped routing review after successful reboot re-verification. Reconcile with #168 on main and install only one unit per port. |
| RootedOps #170 | `14dd225f777a5a6cd63d33042ff89b7bf5492a18` | main | 46285824658 success, 46285824650 success, 46285824632 success | Separate postage accounting. Coordinate reviewed receipt contract with MushroomProcess #130. Live authorized carrier/ERP evidence remains open. |
| RootedOps #171 | `a02a08e06a7a825681565be2b365b8ae7fd81e92` | main | 46686748356 success, 46686748354 success | Ready. Retain production global mode. Adoption needs a separate operator window and witnessed capture. |
| RootedOps #172 | `89781c5049bf23706c6b063cfc0e3b1f9c854017` | feature/test3-recovery-preflight | 46687020299 success | Ready after #168. Native cron recreation/persistence passed. |
| RootedOps #174 | `6c8434309d21c83e851e50b315e1ebb271ac1b54` | main | 47048924782 success, 47048924884 success | Draft. Existing-host toolchain verified. Maintained Node source, fresh opt-in bootstrap and initial sign-in still require validation. |
| RootedOps #176 | `4cb6d11bb03f877aefbc18cd0daa50a858e4d454` | main | 47049873259 success, 47049873269 success | Ready. Accepted two-guest synthetic orchestration trial. Nine application scopes retain their own gates. |
| SignatureGate #51 | `6357cf1895a623747cb465b337ad8f01b2b53a56` | main | No current-head PR run returned | Harness predecessor to #52 and #53. Existing native proof passed. |
| SignatureGate #52 | `e3c56533f0416ba99b50603b006960d8caf2a81c` | feature/27-test3-browser-proof | 46526172952 action_required | Pinned Appsmith #23 source plus #51. Refresh generator provenance after source merge. Resolve generated workflow approval. |
| SignatureGate #53 | `afdd36126d07eceae9a07921bc5e734fb06e6166` | feature/27-test3-browser-proof | No current-head PR run returned | Sibling of #52, also stacked on #51. Preserve both release and role suites when reconciling. |
| SignatureGate-Appsmith #22 | `f1e7b0afc0c4c0d9ab43a93921d6729869255fc5` | master | 46288335080 success | Merge before #23, preserving the tested anonymous donor fix. |
| SignatureGate-Appsmith #23 | `9892be1b1b5615dde94efe011ce570ed73509618` | fix/test3-anonymous-donor-state | No current-head PR run returned | Stacked on #22. Pins actor-scoped agreement and optional UUID fixes for SignatureGate #52. |
| MushroomProcess #128 | `8942f259fd7bd4a5a6c6050126012c72c45cc1f5` | main | 46282966417 success, 46282966527 success | Separate printer routing. Coordinate with #129 before eventual integration and verify physical devices separately. |
| MushroomProcess #129 | `6a81c57cf67f65795057bef14322bd1656113a5e` | main | 46286331994 success, 46286331977 success, 46286331942 success | Separate shipment stages and printing. Ancestry predecessor to #130. Reconcile printer changes. |
| MushroomProcess #130 | `931f71546409ac4bd02eb27bc164c835a1a7eecb` | feature/127-shipment-preparation | 46286351617 success, 46286351613 success | Stacked on #129. Provider authorization and coordinated carrier and receipt acceptance still open. |
| MushroomProcess #131 | `11cc899735735707c2be4caad1a918e48551dfd5` | main | 46533589005 action_required | Scoped isolated edit-origin proof. CI approval and full n8n/browser fulfillment remain open. |

### Operator merge sequence

1. Land #168 through a merge commit to preserve its ancestry for #169 and
   #172. Verify Fresh host recovery, Commerce foundation and Commerce
   integration contracts on main. Confirm archive hostname handling,
   Authentik and MailFlow recovery, clean-target guards and release validation.
2. Retarget #172 and #169 to updated main after #168. Review the resulting
   diff for only their scoped cron and routing changes. Prefer a merge commit
   or a scoped squash once the parent is visibly present. If #168 is squashed,
   replay only the scoped child patches on main and re-review before merging.
   Run cron recreation/persistence and private-route checks. Install exactly
   one canonical relay per loopback port and check ownership before enabling
   it. The corrected Test3 unit inventory is the operational reference.
3. Reconcile #171 on the reviewed #168 main baseline. Resolve overlapping
   restore, CI, version and release-note edits with both coverage sets intact.
   Prefer a merge commit preserving the exact reviewed capture history.
   Then confirm format-2 compatibility, checksum/inventory, writer recovery,
   failure paths, image platform and application smoke gates. Keep production
   global by default. #172 may be integrated first for its cron protection.
4. Land #167 after reconciling overlapping host recovery, restore and cron
   changes; include #169 where the reviewed private route is used. Preserve
   tracked deployment and old-runtime rollback inputs. Run WordPress MU,
   fresh-host and commerce CI, then isolated deployment and provider-safe
   fixture checks. Withhold production workflow rollout pending those gates.
5. Integrate #176 only after #168 and #171, using a merge commit or explicitly
   reviewed conflict resolution that retains the tested package and all
   release entries. Run package CI and Fresh host recovery on main. Compare
   the merged implementation with the accepted integration and rerun only
   materially affected native checks. #176 is independent of #171 adoption.
   Keep #174 separate and draft until its maintained runtime and optional
   fresh-host verification pass.
6. Appsmith #22 then #23, and SignatureGate #51 before #52/#53. Preserve parent
   history or rebuild child work on the resulting main branches. Regenerate
   #52 against the actual reviewed Appsmith source if the merge changes its
   pinned provenance. Resolve CI approval through GitHub, refresh exact-head
   CI, and verify the generated artifact and representative browser proof.
   MushroomProcess #131 is separate, with exact CI approval and isolated
   cross-app prerequisites. Shipment #129 precedes #130 and overlaps printer
   work #128. Coordinate #130 with RootedOps #170's receipt contract in a
   separate authorized shipping rollout. Retarget #114 from its already
   landed capture predecessor to current main and review the delta only with
   the redacted accounting evidence. Avoid mixing either accounting track
   into recovery.

### Issue dispositions

| Issue | Disposition and close condition |
| --- | --- |
| RootedOps #98 | Scoped Test3 recovery, recreation and reboot re-verification complete. Eligible after #169 merges and post-merge routing smoke passes. |
| RootedOps #175 | Synthetic persistence and recovery orchestration acceptance complete. Eligible after #176 merges and post-merge verification. Track full application prerequisites separately. |
| RootedOps #160 | Rehearsal complete, awaiting #171 merge and production adoption with separately approved scheduling. |
| RootedOps #166 | Partially addressed. #167 review and the private historical effective-config reference, deploy parity and applicable commerce gates remain. |
| RootedOps #148 | Local mount lifecycle accepted. Production boot ordering, consumer/remote identity and adoption still open. |
| RootedOps #75 and #150 | Partially addressed. Isolated same-session provider revocation and private direct-document authorization fixtures still needed. |
| RootedOps #139, #149 and #151 | Partially addressed. Restore evidence exists. Shared identity provisioning, linking, organization enforcement and provider/session lifecycle need their own approved fixtures and rollout. |
| RootedOps #152 | Test hostname policy checked. Production legacy DNS and callback migration deferred. |
| RootedOps #178 | Explicitly deferred, separate project. |
| SignatureGate #27 | Already closed as completed on November 30 for the representative harness. Related unmerged PR integration and generated CI approval remain open, as does the separate tracked producer assertion. |
| MushroomProcess #109 and #127 | #109 blocked on a tracked existing harness. #127 remains open for browser-driven fulfillment, authorized carrier/pickup and physical/device acceptance. |
| RootedOps PR #162 | Closed superseded producer; #171 is the sole adoption candidate. Keep earlier evidence. |

### Production activation and rollback

Approve a distinct supervised grouped capture into a non-overwriting
destination after post-merge validation, while retaining complete verified
global backups. Record exact producer revision, capacity, each group's
capture/resume timestamps, original and final writer sets, user-facing
availability, strict checksums and inventory, and independent restore and
application receipts. Alert on missing or failed receipts, stalled groups,
writer drift, incomplete upload/destination, or failed user probes. Compare
against the global baseline. Schedule grouped mode only after operator
review of the supervised evidence.

On a failed gate, suspend further grouped runs and restore the reviewed
schedule and `BACKUP_QUIESCE_MODE=global`. Verify all expected writers and
application probes, then take and verify a new global capture. Preserve failed
and successful inputs, keys, logs and disks. For routing, revert only the
reviewed test-service configuration and avoid enabling a second listener.
For orchestration, request a boundary stop and preserve sealed state and
receipts. For WordPress, restore the reviewed image, private configuration
and preserved mounts under separate rollout approval.

### Test3 retention and decisions

Test3 is suitable for reuse as an isolated rehearsal host after an access
review and capacity budget. Observed 15 GiB RAM with about 11 GiB available,
495 MiB swap with zero use, and 76 GiB free of a 315 GiB filesystem. Docker
reported 28 images, 55 containers and 51 volumes. The 24 active containers
include the existing Test3 databases/apps and six isolated synthetic
fixtures. Keep four canonical loopback relays. The two superseded units and
one-shot verifier are disabled and retained as evidence. The reboot verifier
and controller state confirm no active recovery worker, automatic replay or
host slot reservation.

Retain original A/B/C backup bundles and checksum manifests, read-only B
manifest view, offline image cache, frozen base, all accepted and failed
disks and overlays, and private phase/browser diagnostics with restricted
permissions. Archive reviewed non-sensitive reports in Git and retain the
private source/receipt mapping separately. Preserve isolated fixture DBs and
their access controls until the operator makes a retention decision. Stop
unused non-recovery synthetic services only after owner approval for the
next use. Do not prune cached images or disks during triage.

The host has Node.js 18.19.1, npm 9.2.0, Codex CLI 0.172.0, tmux 3.4 and
an attached closeout session. One main checkout and 20 additional linked
worktrees were present at inventory. The deployment account has two SSH
authorized-key entries. Their owners, any external grants and expiration
must be verified by the operator; no entries were removed. UFW was active
with host SSH/HTTP/HTTPS allowances. The verified private application relays
listen only on loopback. No credential material was published.

Operator decisions are merge approval and ordering, the production grouped
capture window and rollout/rollback ownership, CI approval and application
fixture owners, maintained bootstrap runtime, and Test3 retention/access
review. Keep Test3 running and preserved at this gate. Defer all #178 work
until its own separate operator handoff.

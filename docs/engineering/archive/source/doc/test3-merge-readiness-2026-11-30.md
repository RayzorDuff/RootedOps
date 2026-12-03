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
| 167 | ae6ce388e3d58e948991090f2e63dadd0da9c79e | WordPress runtime/parity/MU deployment implemented; WordPress, foundation and Fresh host CI pass | Native runtime checks, three cross-app browser repeats, HTTP authorization/fulfillment/replay and empty-fixture recreation pass; genuine delivery/carrier rates, browser-driven fulfillment, complete private comparison and repository-only full deployment remain | Open for operator review, not production activation; coordinate 168/172/169 and MushroomProcess131 |
| 171 | 228828e6c8ad97d496c39bbd5e744b25327d6531 before this documentation update; producer151e078d | Grouped producer and offline exact image cache implemented; foundation/Fresh host CI pass | Accepted grouped/global/failure/timing/SQL classification and cron repeat preserved; independent C/B application restoration remains the principal gate | Single successor to closed, unmerged162; keep draft until independent acceptance; do not enable production grouped mode |

The development integration branch `work/test3-clean-guest` at
017019af493a011873f616b4505fc3689d95df40 reconciles all five implementation heads,
the latest checkpoint and upstream main 0010d40eb99f82b0bf6da71fa3587540ee6d10ea.
Its full tree 9e687ed6863bc27d478b3a5fd2cc58bbb5fc9250 matches the reviewed local tree.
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
latest inspection found nineteen loaded-image receipts and 33.31GiB free. Existing
image controller3382714 and independent data controller3423399 remain active. The
data controller waits for successful preparation; no full restoration success is
claimed. Candidate B now has a separate128GiB overlay of the frozen pre-recovery
bootstrap disk, fresh firmware/seed and compiled launch/prepare/restore controllers.
It is NOT started. Its launcher requires C's successful data and application
receipts, stopped C VM/controllers, unchanged read-only bootstrap and B checksum
manifest. No host reboot while either guest controller is active.

## Cross-application WordPress proof and its limits

MushroomProcess PR131 is READY for operator review, unmerged, at
11cc899735735707c2be4caad1a918e48551dfd5. It corrects a production-only edit-link
origin check using exact Test3/local host allowlists; production behavior, matching
order identity and selection-race guards remain. Its generated artifact SHA256 is
53036e3bbe61ddbb3c93f00d30427ef75ec87630f108996933d324815c36493d; full tree
5cb8e6531dd9630a3602eca2e5d4a274e50117b8 matches the reviewed local generation.
Fresh import retained16pages/469actions. Only a narrow synthetic REST adapter is
configured; the PostgreSQL datasource remains unconfigured. Three fresh browser
contexts each passed six checks, including actual reviewer/Fulfillment UI, sole
marked unpaid fixture, source-generated Test3 navigation and authenticated order
edit, with external requests and WordPress mutations blocked. The third repeat
followed recreation. Current artifact-head run46533589005 is action_required;
successful source lint/regeneration at dd180739 does not make this run green.
Earlier regeneration-order failure and baseline Products navigation drift on
unchanged main80aeb1d remain documented. This is a focused cross-app proof, not
completion of the broader MushroomProcess browser suite.

A separately empty WordPress database prevents synthetic accounts from accessing
restored private orders. Exact recovered images, four read-only repository MU
files, new isolated networks/volumes and explicit mail/HTTP rejection are used.
Three real HTTP identity checks passed: anonymous401, customer403, synthetic
administrator200. Nine HTTP fulfillment checks passed, covering partial/final,
idempotent replay, changed/excess409 rejection and stock preservation. The initial
test expected400 where canonical code correctly returns409; its failure and
responses remain preserved. A continuation verified the exact partial state
before completing only outstanding operations. Final state: one completed order,
two dispatch receipts/two units, stock18 after the original order deduction.

Seven recreation checks passed: exact image and mounts, unchanged database
container/configuration, four MU hashes, persistent order/dispatch/stock and
recovered application-password access. Recorded8.422seconds is the entire
recreation/verification interval, NOT container interruption. Sampled HTTP
first-to-last bad response was1.114seconds, subject to half-second probe spacing
and request duration; it is not exact downtime. The raw timing label and explicit
clarification are both preserved. These checks do not prove a repository-only
full WordPress installation: fixture static core/plugin/theme bytes came from
the exact recovered runtime. The adapter replaces n8n and performs no inventory
assignment, payment, provider or ERP operation. HTTP fulfillment is not a browser
fulfillment proof. Actual delivery/carrier checkout rates and private configuration
comparison remain separate gates; no production activation follows.

Private evidence: test3-woo-browser-e2e/{http-permission-result.json,
http-fulfillment-result.json,recreation-result.json,recreation-timing-clarification.json}
and e2e/fresh-mp131-1796080625289/open-wordpress-* beneath the existing evidence
root. Keep credentials, cookies, traces and raw application data private.

The later read-only original-store verifier again exited0 against generated
Test3 configuration: exact image/health/environment, effective constants, URLs,
routes and all four mounted MU hashes/readability passed. Preserved underlying
volume copies of history and fulfillment are byte-identical to the checkout.
Shipping is815bytes versus tracked812bytes; PHP token_get_all comparison excluding
only whitespace/comments is exactly equal. This resolves the documented shipping
source discrepancy without changing preserved bytes. The customer webhook is
absent from the underlying HTML volume, as expected for its separate bind; its
original archived bind payload and fulfillment's archived bind are byte-identical
to tracked source. Private receipt test3-wp-private-source-comparison.json retains
all hashes and distinctions. Archived meta/docker-compose.yml contains no
WordPress service, and the historical private runtime override is not present
among current WordPress Compose files: complete historical override review remains
unproven, rather than inferred from the successful generated-runtime verifier.

## December 1 current-head and access review

These are fresh connector observations, not additional native acceptance.
The earlier representative browser, backup and source-comparison receipts remain
preserved. SignatureGate27 is already closed completed after consolidated review;
MushroomProcess109 already documents that foundation and separate prerequisites.
Those current issue states supersede this report's earlier pending-closeout text.

| PR | Current head inspected | Base | Disposition | Current-head PR workflow observation |
| --- | --- | --- | --- | --- |
| RootedOps#168 | `36ca32b83322a485926c213a1f3223990685c055` | `main` | Draft, unmerged | Commerce integration contracts: success (46287115461); Commerce foundation: success (46287115524); Fresh host recovery: success (46287115452) |
| RootedOps#169 | `578da3d72574f35d68091f4a272ebf8627d3a9be` | `feature/test3-recovery-preflight` | Draft, unmerged | Commerce foundation: success (46530767651); Fresh host recovery: success (46530767761) |
| RootedOps#172 | `997923ceee3207fc60d1acc0fcabd61f18bd91bf` | `feature/test3-recovery-preflight` | Ready for review, unmerged | Fresh host recovery: success (46467141529) |
| RootedOps#167 | `ae6ce388e3d58e948991090f2e63dadd0da9c79e` | `main` | Ready for review, unmerged | Dank WordPress MU plugin preflight: success (46277820397); Commerce foundation: success (46277820362); Fresh host recovery: success (46277820350) |
| RootedOps#171 | `d137d9194052e3f174f8805537adccd51b74301c` | `main` | Draft, unmerged | Commerce foundation: success (46540212978); Fresh host recovery: success (46540212968) |
| SignatureGate#51 | `6357cf1895a623747cb465b337ad8f01b2b53a56` | `main` | Ready for review, unmerged | No PR-triggered run returned; not a CI pass |
| SignatureGate#52 | `e3c56533f0416ba99b50603b006960d8caf2a81c` | `feature/27-test3-browser-proof` | Ready for review, unmerged | Preproduction preparation checks: action_required (46526172952) |
| SignatureGate#53 | `afdd36126d07eceae9a07921bc5e734fb06e6166` | `feature/27-test3-browser-proof` | Ready for review, unmerged | No PR-triggered run returned; not a CI pass |
| SignatureGate-Appsmith#22 | `f1e7b0afc0c4c0d9ab43a93921d6729869255fc5` | `master` | Ready for review, unmerged | Production candidate checks: success (46288335080) |
| SignatureGate-Appsmith#23 | `9892be1b1b5615dde94efe011ce570ed73509618` | `fix/test3-anonymous-donor-state` | Ready for review, unmerged | No PR-triggered run returned; not a CI pass |
| MushroomProcess#131 | `11cc899735735707c2be4caad1a918e48551dfd5` | `main` | Ready for review, unmerged | lint: action_required (46533589005) |

The run lookup returns only PR-triggered runs and its first page. An empty result
does not establish that no workflow exists or that CI passed. Direct job lookups
for SignatureGate46526172952 and MushroomProcess46533589005 each return zero jobs;
their run records are completed/action_required and identify github-actions[bot].
Native proof does not resolve these platform gates. The operator must inspect
each run's Actions page and resolve its displayed required action/approval before
current-head CI can be assessed. The API evidence does not establish the precise
UI prompt; do not assume a rerun alone resolves it or change security settings.

- https://github.com/RayzorDuff/SignatureGate/actions/runs/46526172952
- https://github.com/RayzorDuff/MushroomProcess/actions/runs/46533589005

Native access is currently blocked: Weblish still fails after a Chromium restart,
and an operator-authorized direct SSH attempt reports Network is unreachable
before authentication. The installed key is unverified. Cloud Manager's running
status does not verify guest/controllers, restoration progress or application health.
There is no new C/B receipt or host acceptance in this session.

PR168 and171 remain draft pending independent recovery; PR169 remains draft pending
reboot acceptance. PR172 and167 retain their existing review dispositions and limits.
No implementation source, version, runtime configuration, production schedule or
PR merge changed. Continue from read-only native C status inspection once a
working access path is available; retain all C-to-B and no-reboot guards.

## Native Codex handoff: phase outcome update

Operator-reported Candidate C image preparation passed (exit 0); the subsequent
full_restore.py invocation failed (exit 1). Failure cause, partial guest state and
data/application acceptance remain unverified here. Preserve prepared images,
the existing guest disk, original inputs and all failure evidence. Diagnose the
existing private result/error receipts locally before selecting a bounded repair;
do not delete RESTORE_STARTED or use the unrelated test2 resume exception.

Native Codex startup is confirmed by the operator, but successful replacement of
the inaccessible Work console is not yet established. This chat has no execution
connection to that separate session or its private logs. Final acceptance must
cite actual diagnostic/recovery milestones and terminal persistence, rather than
CLI installation alone. The existing C-to-B and no-reboot gates are unchanged.

PR174 adds optional future-host operator tooling and remains separate, draft and
unmerged at 91f42cd4acc64bd1804492d3190b0838855288d1. Its updated acceptance description
records required authentication, supported approval controls, existing privileged
access, operator-owned HOME/PATH/prefix, persistent local execution, private
evidence and prevention of competing agents. Existing nohup/flock launcher
requirements apply only if that launcher is selected. Fresh optional bootstrap
and actual recovery-workflow acceptance remain pending. Do not rerun bootstrap
on the restored host. No new native test, successful restore or dependency
installation is claimed by this documentation update.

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

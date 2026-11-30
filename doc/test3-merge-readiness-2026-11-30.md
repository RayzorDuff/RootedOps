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

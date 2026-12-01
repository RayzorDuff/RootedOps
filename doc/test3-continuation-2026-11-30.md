# Test3 continuation checkpoint - November 30, 2026

Production is untouched. All pull requests remain unmerged. Original recovery inputs
and Candidate A are preserved. This is an acceptance checkpoint, not a claim that
the entire rehearsal has passed.

## Published source and PR disposition

Updated after execution recovery on November 30. The pinned guest source remains
879958b; later integration documentation and MailFlow development tooling do not
change its recovery implementation. PR172 is now ready for operator review, unmerged.


| Work | Published revision | State |
| --- | --- | --- |
| Grouped backup and offline image cache, PR171 | 151e078d257a975c965e97c8c2f7f7a954f30f62 | Single active grouped-backup PR, targets main |
| WordPress cron proof, PR172 | 997923ceee3207fc60d1acc0fcabd61f18bd91bf | Stacked on PR168 |
| Development clean-guest integration | 879958b081f16943be0f902613f2b223fd632780 | work/test3-clean-guest, no production publication |
| Integration full Git tree | b92b011a3088920690265780dc230483a831fca0 | Matches reviewed local tree exactly |
| SignatureGate browser/query contracts, PR53 | 796cc27336ecdb8f62189e3d457626f843910f6d | Named artifact repeats, audit/admin passed; corrected release browser proof pending |
| SignatureGate named export / CI, PR52 | 8aed881e25d7d5f7a17a29a79de9c73f9294a183 | Historical CI corrected; scoped artifact regeneration in progress |

PR171 contains all PR162 commits (verified ahead five, behind zero at the earlier
373fd392 checkpoint). PR162 was closed WITHOUT merge, its branch preserved.
PR171 now supersedes it rather than leaving competing active implementations.

The combined development tree passed 98 focused tests: 19 host recovery, 48 bundle,
10 Test3 recovery, seven WordPress production/parity, four private upstream, six
generated backup, four SQL comparison. PR171 at 151e078d passed both GitHub Commerce
foundation and Fresh host recovery checks.

Review order recommendation: recovery PR168 followed by cron PR172; WordPress PR167
and private upstream PR169 can complete their independent review gates. Reconcile
the preserved CI tests and phase/version entries using the development integration.
Adopt PR171 only after independent B/C recovery, application invariants and remaining
operational gates pass. Keep current production global backup mode as rollback.
Do not merge or enable grouped production cron during this rehearsal.

## Verified backup and WordPress evidence

Successful grouped Candidate C: test3-grouped-grouped/20261130-113111.
Successful global comparison: test3-global/20261130-114030.
Both validated inventory/image archives and 72 matching destination files with no
differences, preserving exact running service sets. Injected failure at 114855
exited 42, resumed only prior writers and published no failed destination. Earlier
failed attempts and incomplete-monitor observations remain preserved.

| Measurement, seconds | Grouped | Global |
| --- | ---: | ---: |
| Seven operations containers, interruption span | 216.504 | 298.369 |
| Authentik container interruption | 5.509 | 274.325 |
| Dank WordPress sampled HTTP outage span | 195.714 | 273.894 |
| NocoDB sampled HTTP outage span | 236.795 | 318.217 |
| Authentik sampled HTTP outage span | 14.173 | 286.587 |

HTTP spans run from first to last bad sample, with roughly three seconds plus
probe-time uncertainty. ERP returned to intentional maintenance 503, not user
readiness. All 1,043 grouped and 1,008 global PostgreSQL probes succeeded. Other
writers were intentionally stopped; this is not a production-scale claim.

Native SQL comparison retains four changed tables:
- authentik_tasks_task: six ADDED queued maintenance jobs, no modified/deleted task.
  Outpost update/controller/connection discovery and blueprint cleanup/discovery.
- authentik_tasks_tasklog: six added rows, no modified/deleted log.
- django_postgres_cache_cacheentry: one added cache row.
- Dank wp_options: theme pattern transient, its timeout and doing_cron only.

This fits server background enqueue/cache activity with the Authentik worker
stopped, and the previously undefined WordPress cron guard. These are explicit
classified differences, not an ignore list. Schema, empty MariaDB tables, archive
equivalence and application invariants remain independent acceptance requirements.

Cron correction receipt test3-wp-cron-apply-20261130-163013/result.json passed eight
recreation assertions: running set, other container IDs, image/persistent mounts,
four MU-plugin hashes, cron/test URLs, installed core, HTTP200 and still-stopped
Rooted Psyche writer. Twelve follow-up requests all returned 200; cron stayed
disabled and schedule/lock hashes stayed unchanged. Targeted repeat is sufficient
for this configuration-only correction: the backup producer did not change.
No replacement of original C or consistency waiver is justified.

## Independent restoration: last observed state

A clean software-QEMU guest was bootstrapped on the existing Test3 host using a
verified official Ubuntu image and pinned official package/toolchain inputs.
Host package-manager transaction was left alone when its lock blocked installation;
the toolchain was built in a separate ordinary container.

Candidate C has its own kernel, disk and Docker daemon. Networked package bootstrap
finished before recovered inputs were attached. Its offline launch uses container
network none, guest NIC none, and read-only host binds plus read-only guest shares
for the selected C input and private source/image assets. It does not mount the
host Docker socket. Candidate A's Docker daemon and data are not its restore target.

Last observed native prerequisites PASSED: bootstrap marker, zero existing Docker
containers, no default route, read-only recovery mount and read-only asset mount.
The original image-loading guest stopped with OOMKilled=true and exit 137. Its
container state, controller log and serial evidence were preserved before recovery.
After confirming the previous controller had exited, the same disk was restarted
with a 10 GiB container memory limit. The guest still had zero application containers
and no images, so only the fenced image-load stage was resumed after rechecking
read-only shares and absent route. A 24-image private cache and pinned source bundles
remain preserved. Image loading is active under software emulation; actual C
restoration and functionality are NOT yet verified. A guarded follow-on controller
waits for the successful image preparation receipt before invoking the unchanged
full restorer and independent database/filesystem audit. It stops before mutation
if the guest lacks 20 GiB free space. It does not start applications. A separately clean B target
can use a distinct overlay of the frozen pre-recovery bootstrap disk.

Private native paths:
- /home/rootedops/test3-resume-checkpoint-20261129.md
- /home/rootedops/test3-clean-guests/candidate-c/
- /home/rootedops/test3-prepare-clean-c-controller.log
- /home/rootedops/test3-clean-guests/assets/
- /home/rootedops/test3_guest_control.py

Do not relaunch an existing phase blindly. Inspect its PID/status and stage receipt.
Do not bypass the existing clean-host restorer prerequisite. Offline preparation
still validates exact image ID/platform, checksums, marked environment and internal
networks. B/C actual recovery and original-input preservation remain open gates.

## SignatureGate: last verified results and remaining gates

The revised named PR52 artifact at 77a56e42041c801907361bc9862f27b6cfeb594c
(SHA256 6ef048c17d87fd49a24d96636abc9468fcaa2d8c1fe8e794202efce17133b399)
was imported into a separately preserved private synthetic clone. Its name, 17 pages,
250 database/API actions plus 225 JS actions in 30 collections, and all 235 exact
synthetic PostgreSQL bindings were verified. Original and earlier imported clones
remain preserved. Capacity and practitioner browser probes each passed twice on
this artifact at probe f0f94e3ccb7745d08302ef23425529091df872e3.

Two marked UI writes passed individual audit actor verification: reviewer anonymous
141-cent and practitioner assigned-member 143-cent donations each generated exactly
one successful audit with the individual email and person ID. Earlier 137-cent cash
fixture remains unchanged. Do not replay these fixed-note probes. Administrative
boundaries passed eight assertions at 875a39736e01a6557da0c4739d8367b2ab38c69b:
the synthetic directory manager alone could enter the terminology editor, while
reviewer/practitioner backend mutations and browser editor access were denied.
Mutation checks rolled back and all earlier failed fixture/harness observations remain.

Location acceptance exposed a real query defect: a null selected practitioner was
serialized as literal "null", causing UUID conversion to fail. Agreement lookup also
lacked explicit actor scope. Appsmith PR23, stacked on PR22, corrects three release
queries and their metadata, normalizes only empty/null optional UUIDs, and enforces
canonical application_member_access on agreement lookup. Canonical permissions,
migrations and functions are unchanged. Source revision
9892be1b1b5615dde94efe011ce570ed73509618 passed actual query SQL contracts against
the dedicated synthetic database, including assigned/unrelated signed agreement
fixtures, valid empty selections and rejection of other malformed UUIDs. Prior SQL
errors are retained as failures, not counted as successful authorization denial.

PR52 regeneration was triggered at 8aed881e25d7d5f7a17a29a79de9c73f9294a183 with
this reviewed source pinned. A third separately named scoped import and repeated
browser acceptance remain next; do not overwrite earlier clones.

Historical schema CI is now legitimately green at
fec9360b7ba5238e7cb10a51ba6a667f69f2fd09 (run 46519740148). The old workflow
incorrectly applied a v1.2.0 historical manifest to current SQL after the legitimate
November 11 forward migration. The new historical helper requires byte-identical
manifest provenance and executes the unchanged current validator against the exact
historical schema/migrations. Current-schema mismatch and tamper rejection tests
remain enforced; no historical checksum, migration or proof flags were rewritten.

Do not close SignatureGate27 or proceed with MushroomProcess browser implementation
yet. Remaining proof includes administrative boundaries, individual audit actor,
representative location/workflow browser acceptance and revised fresh export repeats.

## Current execution and next actions

Execution and authenticated LISH access have recovered. The previous unavailable
surface is no longer a blocker. Direct sandbox SSH was not investigated.

Last inspected native processes: image resume controller PID 3382714 is active;
independent C continuation PID 3423399 is waiting for its successful receipt.
Inspect process identity and receipt before any restart. Private logs:
- /home/rootedops/test3-resume-clean-c-controller.log
- /home/rootedops/test3-independent-c-controller.log
- /home/rootedops/test3-release-query-contract.log (actual SQL contract exit 0)

The original OOM observation is preserved under candidate-c/oom-interruption-*.
Current image-load guest PID is 1190; do not compete with the controller reaping
its result. Inspect separate guest-exec status only. Do not reboot the host while
these controllers are active. B has not started and must use a distinct clean overlay.

Next: verify regenerated export provenance, fresh scoped clone and browser positive/
negative release queries; monitor C image preparation and automatic independent data
restore, then representative isolated apps and B. Continue independent WordPress,
identity, routing and FUSE checks as prerequisites permit. Controlled reboot remains
pending controller completion and a preserved recovery plan. Do not publish raw
responses, logs, credentials, backup contents or browser traces.

## Fresh scoped artifact acceptance update

PR52 artifact e3c56533f0416ba99b50603b006960d8caf2a81c, SHA256
 ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370,
was imported and privately published as a third preserved synthetic clone. All 17
pages, 250 native queries plus 225 JS actions, and 235 exact synthetic PG bindings
passed. Capacity/practitioner each passed twice; administrative eight checks,
location/agreement five checks and individual audit actor three checks passed.
Two new fixed scoped audit notes preserve the earlier named proof and prevent replay.

At afdd36126d07eceae9a07921bc5e734fb06e6166, the explicit read-only failure reporter
passed seven checks: intended single assertion failure, screenshot, trace, HTML/JSON,
unchanged donation/audit counts and owner-only files. First reporter mode failure
remains preserved; copied assets now receive explicit owner-only modes inside their
already private outer directory. Earlier original clean reset/browser runs each
passed two tests, zero unexpected/flaky. A native database.test invocation WITHOUT
reset opt-in correctly refused before mutation; do not enable reset on the preserved
proof database merely to repeat a check.

SignatureGate 51/52/53 and Appsmith 22/23 are now ready for review, all unmerged.
Functional browser proof satisfies the representative issue27 acceptance gate;
issue remains open for consolidated review closeout. Bot-generated export head
has a separate CI run46526172952 action_required, zero jobs; this platform gate is
not bypassed or reported as passing. Prior regeneration/preparation at8aed881e pass.
See test3-merge-readiness-2026-11-30.md for dependencies/adoption/rollback.

## Current native persistence and WordPress update

Private relay PR169 is now 578da3d72574f35d68091f4a272ebf8627d3a9be and explicitly
contains latest PR168. Its current-head foundation and Fresh host CI pass. Integration
9583d03f1c1139d214f11de505afc8768f329183 records that ancestry without changing the
recovery implementation or active guest source.

Four systemd relay units (rootedops-test3-sg-appsmith, sg-postgres, authentik,
wordpress; each .service) now replace manual relay PIDs. All enabled/active, deliberate
restarts passed; seven isolation assertions, four application checks and a five-check
fresh browser location/agreement repeat pass. Source is root-owned and exact reviewed
bytes at /usr/local/lib/rootedops-test3/private_upstream.py. Private receipts under
test3-relay-systemd-20261130. The installer refuses existing units; do not rerun it.
Host reboot remains untested and prohibited while C controllers are active.

The synthetic WordPress cart browser proof passed checkout, amount/free pickup,
Ship/address controls, server-persisted synthetic address and return to pickup.
Orders/stock unchanged; external Clover/order placement blocked. Only pickup rates
returned for the artificial address, so delivery/carrier rates remain unproven.
Private receipt test3-wp-checkout-inspection-1796079151295/shipping-browser-result.json.
Keep the marked synthetic product and private session/trace evidence for review.

C image preparation remains active (seven loaded-image receipts last observed),
with separate full-restore controller waiting for successful receipt. B not started.
Do not restart a phase or reboot based on these elapsed-time observations alone.

## Latest continuation: cross-app proof and separately clean B preparation

This section supersedes earlier pending cross-app and B-preparation statements;
it does not replace retained failed observations or claim C/B restore completion.

MushroomProcess131 at11cc899735735707c2be4caad1a918e48551dfd5 is ready for review,
unmerged. Exact generated artifact SHA256
53036e3bbe61ddbb3c93f00d30427ef75ec87630f108996933d324815c36493d and full tree
5cb8e6531dd9630a3602eca2e5d4a274e50117b8 match the reviewed local generation.
A new private16page/469action clone passed three independent browser contexts,
six checks each; the third followed WordPress recreation. Actual Appsmith Open
Order reaches an authenticated synthetic WordPress edit page. A restricted REST
adapter replaces n8n and exposes exactly one marked fixture; PostgreSQL remains
unconfigured. No full commerce-ledger/ERP/browser-suite claim. Current-head
workflow46533589005 action_required remains a platform gate; prior source lint
and regeneration passed. RootedOps167 description now reflects this evidence.

The new empty WordPress fixture passed three HTTP role checks, nine actual HTTP
fulfillment/replay/stock checks and seven recreation checks. It shares no restored
private database or credentials. Exact runtime images and four repository MU
mounts are preserved; mail and outbound HTTP are denied. One completed order,
two dispatch receipts/two units and stock18 persist. Earlier incorrect400 test
expectation is preserved; canonical changed/excess responses are409. The fenced
continuation verified existing partial state before final operations; do not
replay these writes. The8.422second recorded interval is whole acceptance, not
container interruption; sampled HTTP first-to-last bad is1.114seconds, not exact
downtime. See merge-readiness report for remaining browser/provider/config gates.

Latest C inspection: image controller3382714 and data continuation3423399 active;
nineteen loaded-image receipts,33.31GiB free. Existing guest image preparation1190
remains owned by its controller. Do not reap/relaunch it. No successful image or
data restoration receipt yet. Data continuation waits for image preparation.

B directory /home/rootedops/test3-clean-guests/candidate-b now contains a fresh
128GiB sparse overlay backed ONLY by the frozen pre-recovery clean bootstrap,
fresh firmware/NoCloud seed, prepare/restore scripts and compiled launch/controller.
VM NOT started. Frozen bootstrap SHA256
af84251549ec886072c8b7bfd00182d0ad37826c6b46fa46fbdb6114f6d2d69f.
Launcher requires successful C data AND application receipts, C VM/controllers
stopped, exact unchanged bootstrap/B checksum manifest, new B container,
network none and exact read-only source/assets/base mounts. QGA helper supports
guest='candidate-b'. Preserve A/C disks and all original inputs.

Next executable action: inspect existing C progress/receipts, then actual C
application/key/Auth/MailFlow/both-WordPress acceptance. Only after that receipt
and graceful C shutdown may B controller run. Controlled host reboot remains
prohibited while controllers are active. Continue independent private comparison,
identity and remaining workflow gates without changing production. No new paid
infrastructure, merges, original-input deletion or sandbox SSH investigation.

Read-only WordPress follow-up: generated configuration verifier exits0. Preserved
shipping815bytes versus tracked812bytes has exact PHP tokens after excluding only
whitespace/comments; history and fulfillment volume files are byte-identical.
Archived customer-webhook and fulfillment bind payloads match tracked bytes.
Customer webhook has no underlying volume copy because it is separately bound.
Private receipt test3-wp-private-source-comparison.json records this without
modifying originals. Historical private runtime override comparison remains open;
archived main Compose has no WordPress service. Latest independent C inspection
still reports image-load stage/nineteen loaded receipts/32.15GiB free. No restart.

## December 1 access recovery and current repository review

This section supersedes earlier present-tense controller/access statements. No new
native restore result was observed in this session. The previous PIDs, nineteen
loaded-image receipts and 32.15 GiB free are historical observations only.

Cloud Manager showed Linode 112172056 running at the expected Test3 IPv4.
Weblish returned "Unexpected WebSocket close" on a new tab and after one retry.
Glish did not establish a usable console. All Chromium windows were closed and
Chromium was relaunched at the operator's request; Weblish still failed.
No host/container/controller restart or reboot was attempted.

The operator subsequently requested a dedicated SSH public key and confirmed
installation. A new direct SSH attempt was therefore explicitly authorized,
superseding the earlier instruction not to reinvestigate SSH for this attempt.
The client first refused an incorrectly owned system SSH include. Running with
an empty client configuration then failed immediately with "Network is unreachable"
to Test3 port 22, before host-key exchange or authentication. This is a Work
execution-network blocker; neither the installed key nor sshd was tested.
Do not change host SSH/firewall configuration based on that client-side failure.
The private session key is not published and may not survive environment replacement.

Next native action remains read-only inspection of Candidate C process identities,
QEMU state/OOM, preparation and restoration receipts, and host/guest capacity.
Obtain a functioning console or permitted SSH execution path, or have the operator
relay sanitized read-only observations. Do not relaunch controllers, reap owned
guest execution, start B or reboot based on the loss of access.

Repository inspection found all eleven requested PRs still open and unmerged at
the heads in the December 1 table in the merge-readiness report. All five RootedOps
heads have successful returned current-head PR workflow runs. Both artifact-head
platform gates remain action_required with zero jobs, not successful CI.

A subsequent issue read resolves the stale SignatureGate closeout statement:
SignatureGate27 was closed completed at 2026-11-30T23:51:42Z after consolidated
acceptance, and MushroomProcess109 already records that verified foundation and
its remaining independent fixture/reset prerequisites. Preserve those dispositions;
do not reopen27 or repeat its fixed writes/reset merely to refresh this report.
C/B application/data restoration, security/operational checks and reboot acceptance
remain unverified beyond the earlier evidence. Production remains untouched.

## December 1 native-session handoff and failed restore invocation

New operator report supersedes the earlier unknown phase outcomes: Candidate C
image preparation passed with exit 0; the following full_restore.py invocation
returned exit 1. The private error/root cause and extent of any partial mutation
have not been verified by this Work session. Do not infer that the completed
image phase must be rerun, or that a restore receipt indicates success.

Native Codex startup is operator-confirmed. It is a separate local execution
session, not an execution connection exposed to this chat. This Work session
cannot read its private host logs or direct its running process. GitHub does not
yet contain a sanitized diagnosis from that session. Native startup is not yet
evidence that it completed recovery work in place of the inaccessible console.

Next native action: inspect the existing resume-images-result.json and
restore-guest-result.json and associated private diagnostics in candidate-c.
Use a local sanitizer to expose only stage, exit status, exception classification
and necessary non-sensitive error context; retain full logs privately. Identify
whether failure occurred before RESTORE_STARTED or after mutation and inventory
the actual guest state before proposing a targeted continuation. The pinned
restorer deliberately refuses a fresh rerun once RESTORE_STARTED exists; preserve
that guard. Its historical test2-specific resume mode is not a Test3 bypass.
Do not remove markers, erase volumes, reload prepared images or recreate the disk
to make a fresh invocation pass. If a continuation is required, validate the
specific preserved partial state and publish a reviewed bounded correction.

Candidate B remains gated on successful C data and application receipts, graceful
C shutdown and inactive controllers. The existing 20 GiB guest capacity guard,
read-only source/assets, absent guest network and original-input checks remain.
No reboot, new bootstrap, merge or production change follows from this report.

Separate tooling PR174 at 91f42cd4acc64bd1804492d3190b0838855288d1 is draft and
unmerged. Its description now distinguishes installation/startup from actual
native recovery acceptance and lists authentication, approval-version compatibility,
operator privileges, PATH/ownership, persistent execution, private receipts and
single-agent ownership as operational closeout criteria. Conditional nohup/flock
requirements are not a mandate to provision another service. No additional
bootstrap dependency has been demonstrated by this Work session. Do not rerun
full Linode bootstrap on the restored host. Final closeout must record whether
native execution actually resolved this access gap using sanitized milestones.

## December 1 native Candidate C diagnosis

Native Codex verified the Test3 IPv4, running QEMU PID 3377220, container
network none, 10 GiB limit, OOM false, and a responding guest agent. Recorded
controllers 3382714 and 3423399 had exited. Image preparation returned 0 and
restoration returned 1. The guest had 15.89 GiB free, below the controller's
20 GiB launch floor. Docker reported 31 containers, nine running, 43 volumes
and 23 image rows.

Sanitized guest inspection traced the failure to full_restore.py line 368
of pinned source 879958b. The requested ERP source site was absent. The
original sites archive and restored sites volume contain the generated Test3
site instead. The restorer had reached all volume extractions and the
PostgreSQL and WordPress imports. Both WordPress databases plus Authentik and
MailFlow databases were running. ERP database creation and bind quarantine
had yet to begin. RESTORE_STARTED exists and the full restore and application
receipts are absent. Exact restored counts remain unverified.

The correction validates the ERP sites archive before mutation. It supports
explicit --retain-erp-test-site only for the hostname matching the generated
isolated deployment receipt. The normal rename to a distinct target remains
available. The host, recovery and Test3 suites passed 21, 55 and 10 tests.
The failed disk is fenced. A fresh overlay from the frozen bootstrap and
verified offline cache is the supported retry path. A directly reusable clean
image-only checkpoint has yet to be verified. Preserve the failed disk and
its preparation and failure evidence. Verify retry capacity, archive identity,
isolation and clean-target preflight. B still requires C's data and application
receipts and graceful shutdown.

### Native restart handoff, 15:46 UTC

- Active deployment checkout: `work/test3-integration` at
  `93301022e08e5371db6e654185d3f4f524a73803`. The separate development worktree
  is `/home/rootedops/RootedOps/.test3-native-recovery`.
- ERP correction: local `9b928e1fb44bd1efac5f41575f9a6a59453cadcb`, published
  `d21b751f4e8e90da6790e273a24948913798392a` on
  `work/test3-native-recovery`. Both have tree
  `ea866421685d788b85d5fba758997a17518c54e9` and parent
  `017019af493a011873f616b4505fc3689d95df40` (`work/test3-clean-guest`).
  GitHub issue 160 and PR 171 received the sanitized diagnosis.
- Candidate C QEMU PID 3377220 is still running with network none and no OOM
  exit, and the guest agent responds. Process inspection found no active known
  C/B controller or numeric guest restore process. B's container is absent.
  Host resources at handoff were 3.4 GiB available RAM, effectively full swap
  and 169 GiB free disk. The host-side receipts still show image prep exit 0,
  restore exit 1 and no application result. The failed guest disk, markers,
  receipts and image store remain in place.
- Completed tests: `python3 -m unittest discover -s tests -p 'test_host_recovery.py'`
  (21), the same discovery for `test_recovery*.py` (55) and
  `test_test3_recovery.py` (10), plus `git diff --check`. The previous tool
  call to apply the new ERP archive check to Candidate C was interrupted.
  No exit or pass receipt was observed for that check.

The first executable action in the new session is an archive-only check
through the existing Candidate C QEMU guest agent. Load the reviewed
`Recovery.validate_erp_sites` method from the development revision without
installing it in the guest. Use the guest's generated deployment receipt and
read-only `/recovery` mount. Verify that the old source is rejected and the
archived generated hostname passes with `retain_test_site=True`. Record the
sanitized result and exact exit status. This check leaves `RESTORE_STARTED`
in place. After the check, size and stage a separate clean overlay against the
verified bootstrap and image cache. Verify host capacity before scheduling a
retry alongside any running guest. Keep B and controlled reboot gated on the
existing prerequisites.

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

## December 1 fresh native session

Local checkpoint `5e198cc` and published `8acc68b` match tree
`cafb9bee54636d813e5f5726cf3cb4627ddd9032`. The newer PR171 branch at
`de35b28` was inspected independently. Test3 answered natively and routine
commands plus authorized noninteractive sudo ran without Codex approval
prompts. Native Git HTTPS write authentication was unavailable. GitHub
connector writes succeeded with exact tree checks.

Candidate C read-only ERP validation exited 0 using correction `9b928e1`.
Guest PID 647399 rejected the old source and accepted the archived generated
hostname against the isolated deployment receipt. The recovery and asset
shares were read-only and no default route was present. Private receipt
`candidate-c/erp-validation-result.json` records the checks.

The original C guest shut down gracefully, exit 0 and no OOM, with the failed
disk, images, RESTORE_STARTED and failure evidence preserved. A clean image-only
checkpoint was unavailable. Retry uses a new 128 GiB overlay, fresh firmware and
seed, the verified read-only pre-recovery bootstrap and the exact offline cache.
The Candidate C checksum-manifest SHA256 is
`e999de9dcdcea5391fe33f89bfa50882e6b67ff76363213630ccfc6fcd18d6b2`.

Retry controller PID 658986 owns `test3-candidate-c-retry-offline`, QEMU PID
661801 at launch. Docker network and guest NIC are none. Original inputs, base
and assets are read-only binds. Private receipts and logs are under
`/home/rootedops/test3-clean-guests/candidate-c-retry/`. Monitor its stage and
phase results. Do not relaunch or reap its guest-agent processes. Data and
application acceptance are still pending. Guest-agent preparation PID 864 started. A separate read-only probe reported
122.9 GiB root capacity and 120.6 GiB available before image preparation.
Candidate B's staged successor scripts compile and require successful C retry
data/application receipts, both C guests stopped, inactive controllers, and
strict source checksums for A, B and C before launch. The original B launcher
is preserved. Candidate B has one archived configuration matching its original
source hostname. B remains unstarted and host reboot remains gated.

ERP correction and regression tests are published on `work/test3-clean-guest`
at `1862164b47525d822df3a0fb06d35376b14a6c1c` (86 focused tests passed) and
PR168 at `0ccf8d0b130dd7eae687e33df6d0385707ce163c` (20 focused host tests
passed). PR171's producer acceptance remains valid. Complete independent C
and B data and application acceptance before considering grouped adoption.

### Guarded follow-on and independent checks

Retry guest preparation verified clean-target prerequisites and reached
`verifying_private_runtime_cache`. Guest root capacity is 122.9 GiB. Watcher
PID 675929 runs `finish-c-then-b.py` and waits for the C data receipt. It has
no authority to advance if a phase fails. After successful C data checks it
runs the separate application probe, verifies the original checksum set, and
requests a graceful shutdown. The B controller then independently requires
both stopped C guests, successful C data/application receipts, inactive C
controllers, and strict original A/B/C checksums. B application acceptance
and graceful shutdown run only after B data acceptance. No reboot is scheduled.

Use `candidate-c-retry/stage.json`, `candidate-c-retry/controller-result.json`,
`finish-c-then-b-stage.json` and `finish-c-then-b-result.json` for status in
the private clean-guest directory. An absent result while the process is
active means the stage has not yet returned. Preserve any failure before
selecting a bounded continuation, and never clear a restore marker.

## December 2 native ERP continuation

Candidate C retry image preparation passed with exit 0. Full restore returned
exit 1 after the PostgreSQL and WordPress import stages. The host watcher
stopped at its C data gate and Candidate B stayed stopped. The retry guest
remains offline (QEMU PID 661801), with RESTORE_STARTED and both failure receipts
preserved. The failed ERP MariaDB initialized files but its temporary server
timed out before the official entrypoint reported completion. Docker restarted
it once. The configured credential matches the container environment but
authentication fails on both the socket and TCP. The backup includes logical
ERP SQL and no raw ERP MariaDB data volume.

A bounded continuation is active, controller PID 1568013 and guest PID
340865. It requires read-only shares, the exact recovery manifest and images,
archive hostname, expected running DB set, and a repeat of existing
PostgreSQL and WordPress table counts. It will initialize a separate ERP
volume using the pinned image and official entrypoint with a longer startup
wait, verify initialization and authenticated startup, preserve the failed
volume and diagnostics, and run the reviewed ERP/bind restore tail followed
by the existing independent audit. It retains RESTORE_STARTED and records a
separate result in `candidate-c-retry/erp-continuation-result.json`.

Watcher PID 1568456 (`finish-c-after-erp-then-b.py`) waits for that exact receipt,
then applies the existing C application, input checksum and shutdown gates.
Candidate B remains stopped until the successor launcher independently
verifies those prerequisites. Existing watchers and results are preserved.
Host reboot remains gated. PR174 already records the fresh-session execution
observation at 9a9750a.

At 03:36 UTC the continuation had completed its source checksum pass and
advanced through the compressed image-archive validation scans. It was still
working through the archive, with both controllers alive and no data receipt.
A separate read-only probe matched the prepared Compose and backup inventory
seals. All B image identities are represented in the verified offline cache.
The staged B recovery uses the same exact MariaDB image with an isolated
first-start deadline extension and requires authenticated initialization
before returning to the stock entrypoint on the same volume. B remains stopped.

The staged application probe compares all ERP site files and links except the
deliberately rewritten site configuration, verifies the test signing
certificate and checks WordPress over the guest's internal network. Its data
audit precedes application changes. A read-only database probe found both
Dank URLs already set to the Test3 host, and neither Rooted Psyche URL set to
its generated host. The application stage records the original URL options
before conditionally updating only those two values in the isolated database.

A private pre-reboot baseline captured the Test3 boot identity, running
container inventory and all four enabled, active, loopback-only relays.
Local Appsmith and Authentik returned HTTP 200, WordPress returned 302,
and the PostgreSQL relay accepted a TCP connection. This is only the
pre-reboot baseline. No reboot has been scheduled.

At 03:47 UTC Candidate C reached `verify_existing_database_counts`.
The continuation passed source checksum, format-2 inventory, prepared image
identity, ERP archive-hostname, and expected running-database checks. The seven
PostgreSQL dumps contain 610 COPY table inventories to recheck before any
ERP volume creation. Both WordPress MariaDB inventory/count checks are also
required by this gate. No independent data receipt exists yet. B remains
stopped and the guarded follow-on watcher is active.

### December 2 continuation after the WordPress filename failure

The prior bounded continuation passed all 610 PostgreSQL table comparisons
across seven databases. It exited 1 on the first WordPress count because the
private runner derived a dump filename from the database service name,
including an extra `-db`. ERP initialization had not started. Both the
failed continuation and failed watcher receipts are preserved.

On the same running offline C retry, controller 2300953 launched guest PID
848740 and watcher 2300954 was started. The successor requires the exact
prior failure receipt and log, the same host/container identity and
prepared input seals, and the expected running database set. It reuses the
completed PostgreSQL comparisons, verifies the WordPress counts using the
actual dump names, and advances to separately initialized ERP storage and
the existing data audit. The successor receipt is
`candidate-c-retry/erp-resume-counts-result.json`. The follow-on watcher
`finish-c-after-counts-then-b.py` gates C application checks and B startup
on that receipt and the existing checksum and shutdown checks.

The two WordPress table-inventory and exact-count checks passed. The pinned
ERP MariaDB image completed temporary startup and credential setup on the
separate volume in about 59 seconds, authenticated successfully, and
exited 0 on the initialization container's graceful stop. A read-only
inspection confirmed the failed ERP volume and its private diagnostics
remain present. The reviewed ERP SQL and bind-quarantine tail completed,
and the independent data audit began at 12:24 UTC. The original ERP volume
and guest disks were retained. The data acceptance receipt is still pending.

At 12:53 UTC the independent C data audit passed with exit 0. Private
`candidate-c-retry/erp-resume-counts-result.json` records 22 exact image and
platform identities, 43 exact archive trees, seven PostgreSQL databases
(610 table counts), and three MariaDB databases (1,008 tables and 65,202
rows). Key checks passed and the independent audit confirmed application
writers were stopped. Both failed ERP diagnostics and the failed volume
remain preserved. Application acceptance is now running as guest PID
889327 under watcher 2300954. B and reboot remain gated.

The host had about 3.5 GiB available RAM and 122 GiB free disk while C was
running. Swap was effectively full. Heavy guests remain sequential. B's
phase controller now creates an exclusive start marker before launch and
keeps atomic stage and exact exit/signal receipts. It bounds successive
guest-agent transport retries and records the existing guest PID on a
monitoring failure so execution can be inspected without relaunch.

C application checks passed ERP site-file integrity, the test signing
certificate, and MailFlow encrypted-credential recovery. Authentik reached
healthy after approximately six minutes of startup. Its synthetic administrator
command exited 1 before WordPress startup. The helper's original diagnostic
did not distinguish its 120-second execution limit from another command
failure. The first continuation stopped before running the helper because
Docker top requires the PID column. Both failure receipts remain preserved.

The corrected process check (`docker top -eo pid,args`) passed on the live
isolated Authentik container and found no active earlier administrator exec.
Watcher 2375737 now owns the unfinished checks, guest PID 902180, with stage
and result in `finish-c-after-app-checked-then-b-*.json`. It retains the
completed C app assertions, uses the same private synthetic fixture without
resetting an existing password, extends the Authentik command deadline, and
keeps any underlying failure diagnostics private. B and reboot remain gated.

### Candidate C accepted and shut down. Candidate B launched.

C Authentik synthetic administrator verification passed with the same private
fixture after extending the management command's deadline. A subsequent Dank
WordPress check stopped on a CLI URL-scheme assertion. The original two URL
values already matched the generated HTTPS target and were unchanged. The
corrected test set the CLI HTTPS context explicitly, then required real
internal HTTP success. It preserved the prior journal and recorded the two
Rooted Psyche URL changes separately.

C independent application acceptance passed with exit 0. All eight assertions
passed: ERP site-file integrity, test signing material, MailFlow encrypted
credentials, Authentik healthy with a verified synthetic administrator, Dank
and Rooted Psyche WordPress installed and login pages reachable, ERPNext live
database read and offline isolation. The original C input passed the final
strict checksum check. C shut down gracefully with exit 0 and no OOM, and its
accepted disk remains preserved. Private receipts are
`candidate-c-retry/application-acceptance-result.json` and
`candidate-c-retry/application-shutdown-result.json`.

At 13:23 UTC the fenced watcher 2385415 verified shutdown, strict original
A/B/C input checksums, and the frozen bootstrap and B source identities. It
launched `test3-candidate-b-offline` with a separate disk and no network.
B's native `candidate-b/stage.json`, `offline-launch.json`, phase results and
`controller-result.json` are authoritative. The watcher automatically requires
successful B data before B applications, verifies unchanged B input, then
requests graceful B shutdown. Any unsuccessful phase stops that chain.
No host reboot has been scheduled. Keep both C disks and all prior failures.

B's first preparation exited 1 because cloud-init had already grown the root
partition and `growpart` returned `NOCHANGE`. A read-only probe confirmed
122.9 GiB ext4 root capacity on the planned device, 120.6 GiB free, zero
containers and images, and no attached recovery or asset share. No restore
stage ran. The original boot and failure receipts remain preserved.

On the same offline B guest (QEMU PID 2398097), the bounded preparation
successor skipped the redundant growth only after verifying the planned
128 GiB disk and already expanded root. Controller 2408639, guest PID
1437 and watcher 2408638 own the successor. Its clean-target prerequisite
receipt passed with zero initial containers, zero default routes and
read-only recovery and asset mounts. Continue from
`candidate-b/stage-resumed.json`, `candidate-b/controller-resumed-result.json`
and `finish-b-after-partition-nochange-*.json`. The watcher advances from
successful preparation to independent data, then separately verified
applications, unchanged B input and graceful B shutdown. Reboot stays
gated. The guards preserve C's accepted disk and avoid relaunching B.

At 13:47 UTC B completed the SHA256 verification of the private image cache
and entered `loading_verified_runtime_images`. QEMU PID 2398097, guest
preparation PID 1437, controller 2408639 and watcher 2408638 were active.
The initial load had no completed image receipt yet, so preparation remains
pending. Image loading under software emulation is the current prerequisite
for B restore. Do not relaunch it or reap the owned guest process.

The next executable recovery action is owned by the running B controller:
require a successful offline image preparation receipt, then run the
isolated B restore with the pinned ERP startup adjustment. The watcher
advances only after successful data restoration, verifies applications and
unchanged inputs, and shuts down B gracefully. If the chain stops, inspect
`candidate-b/controller-resumed-result.json`, the phase's guest exit receipt,
and owner-only diagnostics before selecting a bounded continuation. The
live n8n/carrier and identity/board gates still require isolated fixtures and
capacity. Reboot remains gated on completed recovery and inactive controllers.

### December 3 Candidate B inventory continuation

B finished loading all 24 cached images. Image preparation then exited 1
at the strict source inventory comparison. The native inventory comparison
found exactly one unlisted file, the top-level `.DS_Store`, and no missing
listed files. Neither B data restore nor application acceptance ran. The
original backup and failed preparation receipts are preserved.

The same offline B guest remains QEMU PID 2398097. The bounded continuation
started watcher 3307243, controller 3307247 and guest PID 3937. It checks the
original checksum manifest, each required cached image identity and platform,
the absence of an initialized restore, and the exact inventory discrepancy.
It constructs a separate read-only guest view with the manifest-covered
payloads and unchanged original checksum manifest. The original host input
remains read-only and intact. The existing strict validator runs against
that view. The continuation neither relaunches the guest nor reloads images.

The next gated phases are B restore, independent data audit, application
acceptance, original source checksum verification and graceful guest
shutdown. Inspect private `candidate-b/stage-inventory.json`,
`candidate-b/controller-inventory-result.json` and
`finish-b-after-inventory-result.json`. Candidate C remains accepted and
stopped with both disks preserved. Reboot is gated on B acceptance and
inactive controllers. This bounded native work is separate from issue
#175 and PR #176.

At 01:53 UTC B image preparation passed with exit 0 against the manifest-exact
read-only view. The existing pinned preparer verified the source archives and
checksums, processed the embedded image archive, and pinned the offline
runtime identities. Controller 3307247 automatically launched restore guest
PID 4888. Watcher 3307243 is active. B input preservation, the independent
data audit, application acceptance and graceful shutdown still require their
completion receipts. Both C guests remain stopped and no reboot is scheduled.

### December 3 B restore observation and packaged trial preflight

At 03:57 UTC B's original restore remained active under QEMU PID 2398097,
controller 3307247, watcher 3307243 and guest PID 4888. The guest had reached
PostgreSQL restore/count verification, with Documenso active. There was no
new failure or final data, application or shutdown receipt. No recovery
operation was relaunched.

The small issue #175 trial has an independent full clone at integration
`a4fc86e2fb3a984be13c38c62865f2b65699d831`. Its exact predecessors are
#168 `0ccf8d0b130dd7eae687e33df6d0385707ce163c`,
#171 `a02a08e06a7a825681565be2b365b8ae7fd81e92`, and
#176 `b48a718760969a1a87ccd2a78c0994151a3f5981` over
`0010d40eb99f82b0bf6da71fa3587540ee6d10ea`. Normal local integration conflicts
were reviewed, keeping both the offline-cache and ERP hostname checks and
all integrated release entries. The clean commit passed all 89 focused tests
and release validation.

The existing standalone clean frozen bootstrap hash matches the reviewed
native plan. The pinned existing amd64 QEMU image supplied clean UEFI code
and variable-template assets. Host qemu-utils and cloud-image-utils were
installed without package upgrades or a Docker restart. The private
preparation configuration explicitly records the host as unreleased until
B passes and all original controllers exit. The small package has not yet
created or started guests. Keep the original recovery and the fixture trial
distinct.

A separate, finite host release gate is active as
`rootedops-test3-dec03-package-release.service`. It waits for successful B
data, application, checksum and graceful shutdown receipts, exact stopped B/C
guest state and inactive original controllers before releasing the host.
Only then does it run the documented `prepare-small`, `prepare`, `exercise`
and `report` commands against the sealed integration clone. It uses no B/C
disk or application data. The private state and logs are in
`/home/rootedops/test3-orchestration-dec03`. Inspect
`native-package-release-stage.json` and `native-package-release-result.json`
before any rerun. A B failure prevents the trial from starting. No reboot
has been scheduled. A private post-reboot verifier is staged for the later
controlled reboot after both workloads finish.

### December 3 B MariaDB continuation

The independent B restore passed the seven PostgreSQL imports and their table
comparisons, then returned exit 1 on the first Rooted Psyche MariaDB import
with error 1045. Its temporary startup timed out before credential setup,
restarted once, and reported healthy without having completed initialization.
The failed volume, original logs, prior controller receipts and both C disks
remain preserved. Neither the B audit nor application acceptance had started.

The bounded B successor retains the original restore marker and previous
PostgreSQL results. It verifies the sealed Compose, image and input inventories,
then initializes separate MariaDB volumes with the pinned images and an
extended temporary startup allowance. It tests authenticated readiness before
the unchanged MariaDB and bind restore tail and independent audit. The
successor runs on the same offline B guest at PID 2398097, guest PID 80628.
Watcher 3606733 owns the phase. Inspect `candidate-b/stage-mariadb.json`,
`candidate-b/controller-mariadb-result.json` and
`finish-b-after-mariadb-result.json`.

The original packaged release unit correctly stopped on the B failure before
creating a trial guest. Its successor `rootedops-test3-dec03-package-b.service`
waits for the new B data, application, input and shutdown receipts and
inactive controllers. Private package diagnostics are under
`/home/rootedops/test3-orchestration-dec03` with the
`native-package-b-mariadb-*.json` prefix. The trial has not started.

The first bounded MariaDB attempt exited before initialization because its
entrypoint override supplied no server command. Its empty-volume attempt and
receipt remain preserved. The corrected continuation explicitly supplies the
resolved database command or the exact pinned image's default command. It
passed authenticated initialization of a separate Rooted Psyche volume and
advanced to Dank initialization at 04:59 UTC. The active watcher is 3615327
and guest PID is 85719. Inspect `candidate-b/stage-mariadb-command.json`,
`candidate-b/controller-mariadb-command-result.json` and
`finish-b-after-mariadb-command-result.json`. Do not repeat accepted phases.

The small trial now waits under
`rootedops-test3-dec03-package-b-command.service`. Its records have
`native-package-b-command-*.json` names. Its separate observer samples
fixture-only resource usage and overlap when exercise starts. Neither fixture
guest has been created. Reboot remains pending after both workloads.

At 05:15 UTC B passed authenticated initialization on all three separate
MariaDB volumes and completed the reviewed WordPress, ERP and bind restore
tail without repeating PostgreSQL imports. The independent data audit
is active on guest PID 85719. Its application watcher and the package
release unit remain gated on the separate acceptance receipts. No fixture
guest has been created, and no reboot is scheduled.

### Candidate B independent data acceptance

At 05:46 UTC the B independent data audit passed with exit 0. Exact
private receipts include `candidate-b/restore-mariadb-command-guest-result.json`
and the guest's `/root/clean-acceptance/independent-data-acceptance.json`.
The audit verified 22 images/platforms, 41 archive trees, 610 PostgreSQL
table counts and 1,008 MariaDB table counts totaling 64,986 rows. The
failed MariaDB volume and original preparation failures remain preserved.
The existing watcher automatically started the separate application
probe, guest PID 133952. B shutdown, the original-input checksum receipt,
and the small native trial remain gated.

### Candidate B accepted and original rehearsal released

At 06:03 UTC B's final watcher receipt `finish-b-after-mariadb-command-result.json`
recorded exit 0 and `candidate_c_and_b_complete`. The B application receipt
verified the ERP site-file tree, test signing certificate, MailFlow encrypted
credentials, Authentik health and the isolated synthetic administrator,
both WordPress login pages, live ERP application DB access, and offline
isolation. The original B input passed strict checksums. B shut down
gracefully with exit 0, no OOM, and its disk remains preserved.
The A/B/C independent recovery gate is complete.

The gated native package has entered exercise using clean integration
`a4fc86e2fb3a984be13c38c62865f2b65699d831`. Both C disks and B's original
and failed receipts are retained. The package uses two separately identified
small synthetic guests. Its logs and run identity remain under
`/home/rootedops/test3-orchestration-dec03`. Do not start a second trial or
reboot while any fixture controller or worker remains active.

PR168 and PR171 became ready for review after B's successful receipts. Issue
#160 and both PRs record the independent evidence. No PR was merged and
production remains in global mode.

The first small PR176 fixture hit its 1 GiB container memory limit and
exited 137 with Docker OOM true after 46.5 seconds, before QGA or any restore
worker. Fixture two stayed created and never started. The failed overlays,
private source, run receipts, launch diagnostics and sampled peak of 1 GiB
are preserved under `/home/rootedops/test3-orchestration-dec03`. Only the
failed trial's idle controller and driver were stopped.

The correction is PR176 head `c78a4721a99785672db28c66470633053240e72d`.
It preserves 512 MiB guest RAM and sequential execution, allows 2 GiB per
QEMU container without extra swap, and detects an exited or OOM guest during
launch polling instead of waiting on QGA. All 90 focused tests passed. The
corrected clean integration `60f3f502ff6d5493265a8fed5eed92cf4758add7` uses
the same reviewed #168/#171 inputs. The packaged retry is owned by
`rootedops-test3-dec03-package-retry.service` with private state under
`/home/rootedops/test3-orchestration-dec03-retry`. Do not replay the
failed trial or reboot while the retry is active.

### December 3 packaged fixture startup follow-up

A failed synthetic fixture's host-wide reservation blocked the following
prepared plan before dispatch. Under the package slot and controller locks,
native review confirmed the exact owner and plan seal, dead controller, only
one recorded launch, no completed phases, and the owner container stopped with
exit 137 and OOM. Both proposed targets were still created. A private release
receipt preserves those observations and ownership before the release.

The same prepared retry then exposed a driver race against its stale blocked
state. Its controller continued independently and passed QGA launch and
identity. The driver now requires a fresh prepared run and exclusively claims
the exercise before starting a controller. Native startup also exposed
anonymous executable translation-cache mappings alongside the guest RAM, and a
cloud-init Git invocation with no HOME. PR176 head
`40c1416b5c3143183c21edb8ba6fcdef57fd16e0` caps the TCG cache at 128 MiB and
sets the cloud-init Git home explicitly. The new committed integration is
`1cf1153e97b2460b1275fd9f7400a0fbbc99e388`. Its guarded native unit waits for
the previous fixture controller to exit successfully, both of its guests to
shut down gracefully, and the host reservation to clear before preparing new
fixture identities. The next action is to observe the existing unit and its
private receipts. No A, B or C disk is involved.

The superseded one-guest package run completed SQLite restore, audit, bounded
readiness retry, application and evidence. Its controller blocked while waiting
for a QGA shutdown response. QGA powerdown has no success reply; the exact
container subsequently exited 0 without OOM. The second container never
started. A second private ownership-release receipt binds the earlier run seal,
terminal Docker state, inactive controller and verified evidence receipt.

The corrected sealed run `5779aedd2bc146c298c5c2a29362dc02` started at 06:24 UTC
from reviewed integration `d40c9ede700cb3eaeb22be9b865e81b00206459c` with
PR176 source `e26fb2d47ad7b5012ccc287dd7442c7d2635b095`, #168
`0ccf8d0b130dd7eae687e33df6d0385707ce163c`, #171
`a02a08e06a7a825681565be2b365b8ae7fd81e92` and base
`0010d40eb99f82b0bf6da71fa3587540ee6d10ea`. Published PR176 head
`4cb6d11bb03f877aefbc18cd0daa50a858e4d454` has the identical tree as the
integrated PR176 source. The canonical exercise and read-only observer run
in private systemd units `rootedops-test3-dec03-package-terminal` and
`rootedops-test3-dec03-observer-terminal`. Both earlier runs and all fixture
overlays remain preserved.

The controlled Test3 reboot guard waits for a successful terminal package
report, the trial-complete receipt, inactive controllers and observer, a
released host reservation and a new private baseline. It then schedules one
normal reboot and an exact post-boot verifier for the four loopback services,
the previous running container set, and preserved stopped guests. Check the
trial, reboot guard and post-boot receipts before reporting completion.

The native package completed with exit 0 at 06:51:59 UTC in 1640.6 seconds.
Both SQLite guests passed 26 total phases, one restore each, two readiness
attempts each, one graceful shutdown each and no OOM. Duplicate exit 2,
worker survival after controller interruption, receipt reconciliation and
phase-boundary stop each have private packaged evidence. Docker recorded
the first exit at 06:40:20.036739765 UTC and the second start at
06:40:20.417641412 UTC. Sampled maximum concurrency was one. Peak
samples were 754,869,862 and 753,716,429 bytes, with 203.81% and 206.82%
CPU, respectively. B/C input and prior guest evidence remain preserved.
The post-reboot verifier is separate from this terminal package result.

### December 3 final native handoff

The controlled reboot guard exited 0 and scheduled one reboot. The host
booted at 06:56:46 UTC with a new boot ID. The enabled post-boot verifier
executed, restarted the six exact isolated fixture containers, and exited 1
after 20 checks. The two older enabled Appsmith and PostgreSQL relay units
had claimed the loopback ports first. Their privately preserved unit
definitions show the same configured targets and ports. No restoration ran.

The two superseded units were disabled and stopped on Test3. The two
baseline relay units resumed service. An initial re-verifier invocation
omitted its verify argument and exited before checks; the corrected native
invocation passed on its first check with exit 0 and wrote
`post-reboot-reverification.json`. The original failed receipt remains
alongside it. The four enabled loopback relays, exact set of 24 previously
running containers, and exact preserved guest state matched the original
baseline. The temporary one-shot boot verifier is now disabled. The four
current relay units remain enabled. No second reboot was scheduled.

Native inspection found no live recovery controller, worker, QEMU recovery
guest or ownership reservation. The accepted A/B/C data and representative
application receipts and PR176 synthetic receipts are terminal. The original
backup directories and evidence are present, including B's manifest-exact
view and both C disks. The post-boot comparison reused the original input
checksum receipts and checked preservation; it did not rehash all payloads.

The repository handoff is for operator review. See the final closeout in the
companion merge-readiness report for exact heads, CI, issue disposition,
global-mode rollback and retention. Test3 remains running. Issue #178 is
explicitly deferred and has no implementation or provisioning from this work.

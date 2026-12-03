# Test3 continuation acceptance record — November 29, 2026

This records verified milestones and outstanding gates, not completion of the
full rehearsal. Production, the two original backup inputs and Candidate A remain
preserved. No PR merge, tag, production DNS change or live provider operation.

## Revisions reviewed and tested

| Source | Revision | Evidence |
| --- | --- | --- |
| Existing live integration checkout | 93301022e08e5371db6e654185d3f4f524a73803 | Clean live checkout; existing restored services preserved |
| RootedOps PR #162 | b8a72625ae1f2060d25f0c23689fa64313fc298f | Current grouped producer/base reviewed; historical staged run documented |
| RootedOps PR #168 | 36ca32b83322a485926c213a1f3223990685c055 | Latest recovery/import recipe and comments reviewed |
| RootedOps PR #167 | ae6ce388e3d58e948991090f2e63dadd0da9c79e | Existing isolated runtime/native shipping acceptance retained |
| RootedOps PR #169 | b217002d233458b09104948511968a74690639da | Existing native changed-IP and fail-closed proof retained |
| New backup extension | c899718 | 45 existing bundle tests, five generated-Test3 tests, release and syntax checks pass |
| SignatureGate PR #51 | 6357cf1895a623747cb465b337ad8f01b2b53a56 | Existing two clean-reset browser runs retained |
| SignatureGate-Appsmith PR #22 | f1e7b0afc0c4c0d9ab43a93921d6729869255fc5 | Anonymous selection fix; pinned export candidate source |
| Export candidate | bb8dde6 | Deterministic rebuild/preservation/rebind/assets checks; not runtime imported |

On November 30 the operator supplied direct standing development/publication and
isolated Test3 authorization. CLI Git lacked credentials, so the connected GitHub
publisher created equivalent commits after full tree-SHA comparisons. RootedOps
draft #171 head 0eb452a5dfd95bdba8f398e329647260de020a87 matches local 794e579's tree;
implementation 21b5352e54d62f89a2532c84a8c2b377b44537e8 matches c899718's tree. Its
Commerce foundation and Fresh host recovery CI checks passed. SignatureGate draft
#52 head bf4cf98aa5603158fca47c85361f4236468e4e20 matches bb8dde6's tree. Neither PR
is merged. Commit metadata differs because the connected publisher assigns it.

## Current native checkpoint

Test3 is the designated Linode, with 238 GiB free at inspection. Candidate A's
restore receipt and both original backup directories remain present. Root and
rootedops crontabs contain zero active entries. Previously accepted expensive
image/checksum/database/archive audits were not repeated.

ERP scheduler and both queues remain stopped. Authentik, isolated Dank WordPress,
NocoDB, SQL databases, ERP web/cache services and independent synthetic E2E stack
retain their prior states. Most other restored application writers remain stopped.
The original ERP configuration was restored byte for byte after its earlier eight
HTTP checks and the subsequent seven authenticated checks: original administrator
login, authenticated identity, Desk HTML, Sales Order metadata, workspace navigation,
POST logout and revoked session. Final private receipt test3-erp-auth-20261130-110133
passes, configuration restoration is true and maintenance ping returns 503. Earlier
logout failures were harness method/token parsing errors; no credential reset or
financial write occurred.

### First new native capture — safely failed; retry in progress

The full generated-project image plan passed. Five absent services were created
stopped (listmonk, Documenso, MailFlow backend/frontend and Rallly web). The first
grouped run exported two custom images and reached volume/bind capture, then failed
on stale original-host bind sources in the stopped Rooted Psyche WordPress container.
Its generated YAML already pointed to verified recovered payloads. This was not
shell splitting of a path containing spaces. Recreating only that stopped container
applied the recovered mappings while retaining its data volumes. All actual bind
sources then existed. A new preflight guard rejects missing test bind sources before
network/image work and application pauses.

The failed backup's exit code was 125. The EXIT trap restarted paused containers;
the independent monitor verified the original running-service set with no unexpected
starts or missing running services. Failed staging was cleaned by the existing trap,
with external logs and monitoring retained. The initial wrapper's exit code was zero
because it did not propagate the backup code; its embedded backup receipt records
125 correctly. The wrapper now propagates the exit code. A monitored retry is in
progress at that checkpoint. That retry subsequently completed operations capture
and restarted its writers, then failed at the already-stopped documents group:
an empty cold-record list emitted a blank line, which Bash treated as an empty
container name. The producer now emits no rows for an empty group and both grouped
and global stop loops reject blank names. The producer regression includes entire
stopped groups and asserts no empty-name Docker calls or stopped-service starts.
The subsequent run at native revision 5ddf95d87a7f3dd6629bded5652c701cf564c7cd
succeeded: 37 services, 22 image identities, all six snapshot groups, validated
inventory/image archive, and 72 matching local destination files with zero
differences. The external monitor completed and preserved the exact running set.
Candidate C capture is retained privately at test3-grouped-grouped/20261130-113111;
independent restoration remains pending. Global comparison also passed at
test3-global/20261130-114030: 72 matching local files, zero differences, exact
running set preserved. The deliberate operations-group failure at 114855 exited
42 as intended, restarted only prior writers, preserved the exact running set
and published no failed destination. External controller receipts confirm both
phases. Failed staging cleanup and original-input preservation remained in effect.

Grouped container interruption spanned 216.504 seconds for seven operations
containers and 5.509 seconds for Authentik. Separate sampled HTTP outage spans
were approximately 195.714 seconds for Dank WordPress, 236.795 for NocoDB and
14.173 for Authentik. These are first-to-last bad sample spans, not exact outage
durations; sampling adds approximately three seconds plus probe time. One initial
WordPress probe timed out; its first subsequent 200 established the baseline
before pauses. ERP returned to its intentional maintenance 503; this proves the
maintenance guard, not user-facing readiness. All 1,043 PostgreSQL readiness
observations succeeded. Other application writers were intentionally stopped,
so this is not a production-scale availability claim.

| Measurement | Grouped seconds | Global seconds |
| --- | ---: | ---: |
| Operations container interruption, seven containers | 216.504 | 298.369 |
| Authentik container interruption | 5.509 | 274.325 |
| Dank WordPress sampled HTTP outage span | 195.714 | 273.894 |
| NocoDB sampled HTTP outage span | 236.795 | 318.217 |
| Authentik sampled HTTP outage span | 14.173 | 286.587 |

All 1,008 global PostgreSQL readiness observations succeeded, as did the 1,043
grouped observations. Global HTTP baselines were established before interruption
and final responses returned to 200 (ERP to intentional maintenance 503). These
timings support the isolated rehearsal, not production adoption.

Native SQL row-multiset comparison at 373fd392 passed source/state identity checks
and found four changed tables. Authentik's `authentik_tasks_task` queue,
`authentik_tasks_tasklog` execution log and `django_postgres_cache_cacheentry` cache
changed between captures (25,067 to 25,080 rows across its compared tables). These
are background-maintenance candidates, not an approved ignore list; task categories
and related application invariants still need review. Dank `wp_options` changed
only the theme-pattern transient and its timeout plus `_transient_doing_cron`;
the compared database retained 48,094 rows. Option values remain private. All
other compared row multisets matched. Schema, empty MariaDB tables, volume-level
consistency and independent recovery remain separate gates.

PR #172's native cron correction subsequently passed eight recreation assertions
and twelve HTTP requests: cron stayed disabled, all responses were 200, and cron
schedule/lock option hashes stayed unchanged. The targeted repeat is sufficient
to verify this configuration correction because the backup producer did not
change. It does not waive the four differences or replace original Candidate C;
independent restore and application invariants still determine backup acceptance.
PR #162 was closed unmerged as superseded after verifying all its commits occur
in #171; #171 now targets main as the single active grouped-backup implementation.

The second attempt's independent monitor exited on a race with a disappearing
temporary archive container; its samples are incomplete. A separate postfailure
state check verified the original running set. The monitor now selects stable
Compose containers only; the successful third run completed 149 samples.

### Additional donor-capacity and WordPress CLI acceptance — passed

SignatureGate draft #53 at 9cf15a5b7e1d86cfa9942896e0a2cff08afeace3 passed two
sequential fresh Chromium contexts, six checks each. The real private app and exact
dedicated datasource were verified. Three artificial reserved identities establish
contributor-only, participant-only and dual-capacity shapes; each appears once in
the actual selector, without a duplicate participant entry for the dual-capacity
person. Donation/audit counts remain unchanged. No cash submit, reset or access
grant occurred; marked synthetic fixtures remain for review. Earlier private
outer-widget click failures are retained; clicking the reviewed visible selector
text resolved those subsequent repeat runs. This is additional probe acceptance,
separate from repeated clean-reset-suite or practitioner/location acceptance.

Six native WP-CLI checks also passed against the recovered Dank container as
www-data: CLI/WordPress version, installed core, Test3 home/siteurl, and the four
must-use plugins. Official pinned WP-CLI 2.12.0 was checked against the release
SHA-512 and copied only into container /tmp for testing. This verifies temporary
CLI compatibility, not inclusion in the source image. No plugin update, migration,
configuration write or provider operation was run. Private receipt is
test3-wpcli-20261130-113855/result.json.

The additional synthetic practitioner account was created and authenticated
through the native self-hosted signup flow, then granted only the existing
synthetic workspace App Viewer role. The form showed no agreement acceptance.
An initial unsubmitted fixture password exceeded the form's accepted size;
the fixture was corrected before successful creation, without resetting an
existing account. Credentials/state remain private. This is setup only;
practitioner browser/location/negative-mutation acceptance remains open.

### Disposable FUSE lifecycle — passed

Eight assertions pass using only a local synthetic rclone source and networkless
PHP consumer: initial fallback denial, exact read-only fuse.rclone source identity,
container document read, absent-mount denial, no consumer created on fallback,
preservation of a synthetic fallback file, remount with fresh container binding,
and no fallback exposure. Both disposable mounts are unmounted and owned fixture
containers removed; source/fallback evidence remains private. An initial inherited
daemon-output pipe timeout was corrected; its failed receipt is retained. No real
Drive content or restored application was involved. This is infrastructure proof,
not acceptance of protected document handlers or remote Drive ACL revocation.

### Additional actual reviewer denial — passed

The current private SignatureGate clone and dedicated datasource were verified
through native read-only APIs. The synthetic database marker passes. Reviewer
lacks Directory Manager; a native attempted terminology mutation raises canonical
permission denial and rolls back. The actual direct page shows denial, hides edit
controls, retains navigation and permits returning to Contributor Functions.
Terminology digest and audit count match before/after. Eight assertions pass.

No fixture reset, permission grant, datasource change or cash operation was needed.
The private probe reused existing Node and Chromium installations. Initial PATH/
browser-cache launch failures are retained; they are not product failures. All
traces, session state, credentials and raw API responses remain private on Test3.

## Priority-specific status

| Gate | Status and next prerequisite |
| --- | --- |
| New grouped/global Test3 capture | Draft #171; grouped and global captures each passed with 72 matching files; deliberate failure42/recovery and state preservation passed |
| Candidate B provenance | Recorded staged grouped run at 75291a1, six groups, 70 matching remote files/zero differences at 2026-11-28 05:26:04 UTC; manifest itself has no mode field |
| Candidate B independent recovery | Pending additional clean target; current restorer refuses any host with existing containers; preserve guard and Candidate A |
| Candidate C | New grouped capture retained privately; independent clean-target restore remains pending |
| Downtime comparison | Equivalent source/state grouped/global interruption and HTTP/SQL evidence recorded; captured-data consistency and independent restore remain |
| SignatureGate #27 | Two clean-reset journeys, reviewer-negative proof and two additional capacity-probe runs pass; practitioner/location matrix and broader failure-artifact review remain |
| Generated export | Pinned candidate generated twice identically; source preservation passes; fresh import/runtime proof pending |
| MushroomProcess #109 | Broader browser expansion remains gated; no substitute UI or production reset |
| WordPress #166 / PR #167 | Restore, hashes, routes, shipping/dispatch safeguards and native temporary WP-CLI compatibility pass; Appsmith order-link/browser integration and recreation persistence remain |
| Authentik #139/#150/#151/#149 | Keys/models and independent local administrator passed; cross-app issuer/client/role/session/document/API/WebSocket lifecycle remains |
| Remaining app health | NocoDB health and MailFlow decrypt proof retained; full authenticated workflows remain separate, with workers/providers suppressed |
| Mount #148 | Disposable lifecycle passes; actual Drive identity/consumer startup and protected documents remain |
| Relay/reboot #98 | Changed IP/marker denial passed; transient Authentik unit and synthetic restart policy need persistence/recovery review before reboot |

The current environment supplies only the preserved Test3 host as an established
recovery target. Do not weaken full_restore.py's clean-host requirement, overwrite
Candidate A, delete its volumes or purchase another server to work around this.
Existing source credentials must be used only in isolated native tests and never
printed/reset. External OIDC/mail/provider tests remain unavailable while their
production endpoints are intentionally excluded.

## PR order and rollout boundary

Review #168 first, then #167 and dependent #169. Assess #167 on its WordPress
implementation/acceptance evidence independently of unrelated identity umbrella
issues. Keep its own browser/Open Order/WP-CLI gaps explicit. Review #162 and the
new generated-source extension after native capture/failure and independent
restore/consistency evidence is complete. Reconcile CI/version conflicts while
retaining all existing tests; keep every PR unmerged for operator review.

No production rollout is authorized in this rehearsal. Future rollout must retain
private configuration/volume identity, verified original encryption/signing keys,
portable or archived exact images, worker suppression until endpoint validation,
and backups/rollback configuration. Production grouped mode remains disabled by
default; global mode is its rollback until acceptance permits a deliberate change.

## Cleanup boundary

Keep Test3 and both original inputs. Preserve Candidate A volumes, private receipts
and approved source work. The disposable FUSE fixture alone has been stopped and
unmounted; its synthetic evidence was retained. A future cleanup plan must name
specific owned projects, mounts and volumes and receive operator review. Never
use broad Docker/volume prune, backup pruning or delete the original recovery
inputs as part of rehearsal cleanup.

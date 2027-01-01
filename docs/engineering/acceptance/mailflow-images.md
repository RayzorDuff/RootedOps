# MailFlow custom image acceptance

The [original readiness report](https://github.com/RayzorDuff/RootedOps/blob/61ec82614e4108133b34874a65367ff30140b04c/doc/MAILFLOW-CUSTOM-RELEASE-1.md)
records repository results for MailFlow [PR #1](https://github.com/RayzorDuff/mailflow/pull/1)
at `35b021c90c0fc0a2344060b9690cab69487138da`. The candidate incorporates
upstream 4.5.2. RootedOps [PR #180](https://github.com/RayzorDuff/RootedOps/pull/180)
owns the build, validation, image distribution and recovery tooling.
RootedOps PR #181 owns the separate OrgWorks integration.

## Native Test3 matched images

Both images were built from the reviewed committed source with Buildx
0.30.1 on Linux amd64. Native local tags share suffix `dev-35b021c90c0f`.

| Component | Image ID | Base |
| --- | --- | --- |
| Backend | `sha256:10fbe8b4c200b74841b0301419f0cca507fdd709d184b4a7b77e659ff43e00e5` | `node@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a` |
| Frontend | `sha256:b97afda7ed81ccfcd452a777437022b0df02d249ee39fc1d368993a3e71f60f1` | `caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0` and the same Node builder |

The official backend baseline was
`ghcr.io/maathimself/mailflow-backend@sha256:1376df954db75ccd127d6937c24c1bf7f4183fc4e141f75b66e22c9bd2dc1998`.
The test seeded encrypted data in the official schema before upgrade. The
candidate preserved the mailbox and owner IDs, custom display name, signature
and ciphertext. The synthetic upgrade then added an additional-client
configuration and binding, checked frontend and backend startup, restored
the custom database with the original key, cleared transient tables, and
verified decryption. The official backend restarted against a separate
pre-binding rollback copy. That test does not establish compatibility of the
old official frontend or old images against newly bound grants.

Trivy 0.77.0 scanned the final saved images on Test3. Backend findings
included 1 critical and 36 high. The critical match is in the base image's
bundled npm package tree, separate from the application lockfile.
Frontend findings included 5 high across Alpine and the Caddy binary.
The production npm audit reported zero backend findings and one new moderate
frontend DOMPurify advisory. These scans block publication and promotion of
this pair pending remediation or disposition. Images remain local.
No registry push or independent fresh-host image recovery was performed.

## Managed mailbox boundary

MailFlow PR #2 remains an open design proposal. Upstream
[issue 97](https://github.com/maathimself/mailflow/issues/97) records unresolved
open-source scope for admin-configured accounts. [Issue 390](https://github.com/maathimself/mailflow/issues/390)
covers shared-account access separately. OrgWorks requires the supported
automation-authenticated entitlement API, including issuer/subject binding,
idempotent attach and read, replacement, revocation and verification of
session/cache invalidation. The multiple OAuth applications change is
independent of that feature.

Live Google consent, IMAP/SMTP, application repair and provider renewal
still require separately authorized accounts and endpoints. Do not infer
live access from the isolated image, repository or identity tests.

## Isolated application and identity checks

The candidate frontend and backend ran with a new synthetic PostgreSQL
database on the isolated OrgWorks Authentik evaluation network. The
browser signed in through Authentik, preserving the existing MailFlow
user identifier and admitting a new regular user once. A foreign-domain
identity was rejected and logout invalidated the prior MailFlow session.

The synthetic administrator configured two Google OAuth applications and
verified that configuration responses omit their secrets. A regular user
could not edit that configuration. The browser selected both expected
client identifiers in authorization redirects and rejected cross-session
state and replay. The test stopped at the provider redirect and simulated
the denial callback. The OrgWorks capability probe verified the deployed
revision and configured OIDC provider against the actual candidate.

Run `tests/mailflow/native-oidc.sh` with a running isolated OrgWorks
evaluation. Set `MAILFLOW_EVAL_DIR` to its private directory,
`MAILFLOW_SOURCE_SHA` to the exact tested commit, and
`MAILFLOW_NODE` and `MAILFLOW_PLAYWRIGHT` to the native browser tooling
paths. Set `ORGWORKS_PROBE` to the independent OrgWorks capability probe
to verify the combined deployment. The optional `MAILFLOW_EVAL_SECONDS`
retains owner-only sockets and a private access file for a bounded review;
the fixture tears down the MailFlow resources when it exits.

Live Google consent, live mailbox protocols, and managed entitlement
attachment remain separate gates.

## Combined compatibility candidate

The original two MailFlow branches stay independently reviewable. The exact
combined compatibility revision tested on Test3 was
`34b1bf92db532cd56eb2a220f3f8bcd7eedbc360`. It contains the standalone
managed runtime fix `7b7c16e74596ec89f509ff024ff8e964666211f0` and the
Google OAuth feature. The combined images used the same immutable Node and
Caddy inputs and official baseline listed above.

| Component | Local Linux amd64 image ID |
| --- | --- |
| Backend | `sha256:de491bc8cdb394a678f167270d78d287c5e429f2172a48904c46db9b0515a0c9` |
| Frontend | `sha256:d77c3d58f655672750fea1be7c220beadf38cd70c1b33ee0a5db663690f7c89d` |

The matched pair passed isolated startup, official-baseline upgrade,
preservation of the original user and account identifiers and encrypted
OAuth token, restore with original key after clearing sessions and temporary
OAuth state, and official backend startup against the pre-binding rollback
copy. On Node 22.23.5 with disposable PostgreSQL 16.16, combined backend
regression passed 4,973 tests, with three existing skips. The frontend
passed 4,881 tests across 551 suites, with no failures or skips. Both lints,
backend plugin-boundary lint and the production build passed. Full and
production dependency audits returned zero findings. The device-code
assertion and the worker exit interruption from the earlier PR #1-only run
did not recur in this run of the combined revision.

The final-image scan still surfaced one critical and 36 high backend
findings and five high frontend findings. The critical match is in the
runtime's bundled npm tree. Alpine BusyBox and OpenSSL findings require
fixed packages in the final filesystem, while Caddy's compiled Go
dependencies require a separately reviewed base update. Findings were
retained. Distribution by registry digest and independent fresh-host
custom image recovery remain open. The isolated images were kept local.

In the paired isolated application evaluation, migration 0082 was present
once. The browser authenticated through synthetic Authentik and confirmed
the existing user ID and independent new admission. In signed
administrator sessions the candidate assigned an existing MailFlow user,
held an invitation and an exact OIDC target pending, and attached the OIDC
assignment once when that user logged in. Rotation kept the account ID,
retry did not duplicate it, ordinary users were denied administrator
access, and revocation denied access through the same user session while
preserving the unrelated personal account. The fixture used only internal
addresses and did not emulate delivery or publicly reachable IMAP/SMTP.

`tests/mailflow/native-managed-recovery.sh` captured the synthetic database
in an age-encrypted archive and restored it to an independent database on
an internal network on the same host. It verified pending, attached and
revoked assignments, preserved the personal mailbox, cleared sessions and
OAuth temporary state, and decrypted the managed credential with the
original key without printing it. The restored app server was kept
offline. The combined PostgreSQL suite covers completed MFA attachment,
provider-side mock boundaries, cached-mail removal, personal mailbox
conflict, and managed application backup/restore.

The offline restore also seeded marker cache and scheduled rows for both the
managed and personal accounts. The candidate revoke operation removed only
the managed account's local rows. The restored scheduler and mail connections
remained offline.

Migration 0082 was confirmed on upgrade. An additional rollback check
started both official 4.5.1 components from the pre-binding database and
verified frontend-to-backend health routing. The official frontend digest
was `sha256:bda596d18aabb510a3e88d82871e5b709914666c2ee5347e58e2169f2c9ba1c1`.
Both official components reported revision
`3c6b67e836e7ee9da28cfd10f5a9907092c8041b` in their source labels.

### Runtime hardening

A separate combined-source hardening commit
`3c2f7b4eedfe2d72df02cb2f8c9b9a8b787e6eec` removed build-time package
managers from the backend runtime and required fixed Alpine BusyBox and
OpenSSL packages. The fork review commit
`ba9230b8622e5c0d55f445d07027c7eae846538c` has the same Git tree.
The local image provenance refers to the tested local commit.

| Component | Hardened local Linux amd64 image ID | Trivy result |
| --- | --- | --- |
| Backend | `sha256:2dbf324fd913e9f95b191c7981a3a6f377b73c3de9773aaded58cc0160612db0` | Zero critical, zero high, one medium |
| Frontend | `sha256:80063c8cd82f22075e52786c892355d15d0c358fd69e504863c2c5dffac95194` | Two high, eight medium, one unknown |

The hardened pair used the same immutable bases. Its image startup,
migration 0082, baseline upgrade, encrypted restore and official backend
rollback startup passed. The frontend remaining highs are in Caddy
`v2.11.9`, `CVE-2026-116587` in go-jose and
`CVE-2026-78661` in x/net. The current Alpine Caddy package reproduced
both binary findings. Distribution remains gated on a reviewed Caddy
remediation or security disposition and independent registry recovery.

## Final three-feature compatibility

The published source is `8afaffc37a99958085f1278a541eab5a25f76975`.
The backend tree `44023b1b440b8c3fa387b73049514c8f2fdf2a92` and frontend
source tree `ee61abaaa4e02ad91b947ebca440452c3660a6df` match the published
execution evidence. Corrected PR #2 and PR #3 are ancestors of this
candidate, along with frozen PR #1 and the refreshed two-feature branch.
The separate acceptance execution passed 5,012 backend tests with three
inherited skips and 4,938 frontend tests. Test3 reused that evidence and
repeated build, focused native lifecycle and production dependency audit
checks. Both production dependency audits reported zero findings.

The exact Linux amd64 pair uses the immutable Node and Caddy bases listed
above. Backend image ID is
`sha256:9c841f4c98e60ebe105a3897934c67601875681fbc8ff92ecd02aaf010fc48e5`
and frontend ID is
`sha256:e9c17f8f7e93096965648c5cfddded8ab0c526c3eb6bb32f922585f39ba67f66`.
Official baseline upgrade, encrypted restore and matched rollback routing
passed. The Test3 machine API exercised inventory, scoped recipient and
permission denial, idempotent replay and conflict, rotation and
revocation, and API policy invalidation. Same-host restore removes
machine credential hashes along with sessions and temporary OAuth state
before serving requests and retains machine client and receipt state.

The exact pair's final Trivy scan reported one critical and 36 high
backend findings and five high frontend findings. The separate local
hardening build `3fe623310801a4a1565a9f716375936983abbc13` reduces this to
zero critical or high backend findings and two high frontend findings.
The remaining binaries include Caddy's go-jose v3 and x/net HTML parser
dependencies. The Test3 frontend serves static assets and proxies HTTP
behind an owner-only local tunnel with Caddy TLS disabled. No path to
untrusted key or HTML parsing was demonstrated in that configuration.
This is isolation evidence and leaves release security disposition open.
The [Go JOSE advisory](https://github.com/advisories/GHSA-mgcc-cww5-fp2q)
lists no fix in v3. The [Go x/net advisory](https://pkg.go.dev/vuln/GO-2026-6860)
identifies v0.62.0 as the fixed boundary. Registry publication, independent
fresh-host recovery and approved live provider tests remain separate.

Native rendered settings verified the real OIDC `providers` envelope,
managed mailbox and machine inventories behind the frontend proxy, and
desktop and 390-pixel layouts. A controlled inventory refresh failure
after a committed retry left stale mutation controls disabled. Refresh
retry recovered. The machine disable confirmation contained keyboard focus
and Escape restored focus to its trigger. Sanitized synthetic screenshots
are retained privately on Test3.

The hardened local backend image ID is
`sha256:77ed96213e6b6fe3f9b57013237c84977fc2a7c2687e0462d20efa54f50cc56f`.
The hardened local frontend image ID is
`sha256:92445646199059581035694ce141393e26b0e73475e0fd571a2b34965d01a2b9`.

## Upstream 4.5.3 synchronization and refreshed compatibility candidate

All three independent MailFlow feature PRs and both compatibility branches
were synchronized with upstream `maathimself/mailflow` main
(`cb2dc40d7295db570a0c895afe8bf06f86730085`, MailFlow 4.5.3 + post-4.5.3
fixes including `react-router-dom` v7, `dompurify` 3.5.1, `ws` 8.23.1,
`/oauth` screen-lock protection, direct user creation, IMAP namespace/pooling
fixes, and SMTP/WebSocket hardening):

- PR #1 (`feat/google-oauth-providers`): `5c5675c98e613bae1c9d0649f17381d9439ea081` (5,046 backend / 5,014 frontend passed)
- PR #2 (`feat/managed-mailbox-provisioning`, base `review/managed-mailboxes-upstream-4.5.3`): `153b6225110f5922cd09c69ea67d325522a5c86d` (5,017 backend / 5,030 frontend passed)
- PR #3 (`feat/admin-machine-provisioning`): `f306f2341924cb80600a358d92691bf8a26bbd8a` (5,056 backend / 5,067 frontend passed)
- Two-feature compatibility (`test/managed-mailbox-google-compat`): `9d07647a9bc1dfefae8edbcda15e97ccc68c6e79` (5,070 backend / 5,084 frontend passed)
- Combined three-feature compatibility (`test/admin-machine-google-compat`): `35ba0433968ee42cefa4c4bed6601169a428908c` (5,109 backend / 3 inherited skips; 5,121 frontend passed; 0 production npm audit vulnerabilities in both backend and frontend)

Exact matched local Linux amd64 evaluation images built from
`35ba0433968ee42cefa4c4bed6601169a428908c` with the same pinned Node and
Caddy base digests:

| Component | Local Linux amd64 image ID | Production app deps | Trivy base-image findings (`HIGH,CRITICAL`) |
| --- | --- | --- | --- |
| Backend (`dev-35ba0433968e`) | `sha256:ef6c407b89ac523cfbf4ba8a557cef1de2552e0870dfe2c0399b5e734686f5d0` | 0 HIGH / 0 CRITICAL (`npm audit --omit=dev`: 0) | 7 Alpine HIGH + 35 bundled `/usr/local/lib/node_modules/npm` (34 HIGH, 1 CRITICAL); 0 secrets |
| Frontend (`dev-35ba0433968e`) | `sha256:f6b46616dcc3e0d7a64337358270f592cdbacc641f1c5fe1ad3c24026c496620` | 0 HIGH / 0 CRITICAL (`npm audit --omit=dev`: 0) | 3 Alpine HIGH + 2 Caddy Go binary HIGH (`CVE-2026-116587`, `CVE-2026-78661`); 0 secrets |

`scripts/mailflow-dev-release-test.sh` passed startup, migration 0082,
official-baseline upgrade preservation, encrypted backup/restore, and
pre-binding rollback startup. `tests/mailflow/native-oidc.cjs` and
`tests/mailflow/native-oidc.sh` were extended to provision four synthetic
Google OAuth applications (default unused, organizational associated with one
disabled synthetic Google mailbox row for delete-protection and replacement
review, replacement unused, and legacy disabled unused) and verify unused
Client ID correction and deletion. Base image remediation, registry
publication, independent fresh-host recovery, and live provider authorization
remain separately gated.

## Consolidated downstream distribution (`4.5.3-rootedops.1`)

`RayzorDuff/mailflow` transitioned from three separate upstream feature PRs to
one consolidated, independently maintained downstream branch
(`downstream/rootedops`) based on the clean upstream 4.5.3 mirror (`main` at
`cb2dc40d7295db570a0c895afe8bf06f86730085`). Release `4.5.3-rootedops.1` at
`5556e8246899263cec5be0e02c79a97ec7fbe701` preserves byte-for-byte runtime,
migration, and test tree equivalence at Patch 5 with `35ba0433968ee42cefa4c4bed6601169a428908c`
(`backend` tree `8ca0caae9506e834d96b37f80217e725a1a97efe`, `frontend/src` tree
`bb4526c8777766dd3dfda683aca462073b473311`), removes superseded development
reports and screenshots from the active patch delta (retained immutably in
historical Git commits), and adds canonical `downstream-release.json` metadata,
AGPL-3.0 remote-network corresponding-source links, downstream error/update
targeting, community documentation, and repeatable upgrade/hygiene scripts.

Full Linux (`node:22-alpine`) + PostgreSQL 16 validation on
`5556e8246899263cec5be0e02c79a97ec7fbe701` passed **5,113 backend tests**
(3 inherited skips; 303/304 files), **5,121 frontend tests** (0 failed; 563
suites), backend/plugin/frontend lint, Vite 8 build, all 11 locales, and
production dependency audits (**0 backend / 0 frontend**).

Exact matched local Linux amd64 evaluation images (`4.5.3-rootedops.1` /
`dev-5556e8246899`) carry OCI labels for `org.opencontainers.image.version`,
`org.opencontainers.image.revision`, `org.opencontainers.image.source`,
`org.opencontainers.image.licenses=AGPL-3.0`, and
`org.rootedops.mailflow.upstream-revision=cb2dc40d7295db570a0c895afe8bf06f86730085`:

| Component | Local Linux amd64 image ID | Production app deps | Trivy base-image findings (`HIGH,CRITICAL`) |
| --- | --- | --- | --- |
| Backend (`4.5.3-rootedops.1` / `dev-5556e8246899`) | `sha256:a2fae229253c61cff176331ba8fb245b4bc506ed1811611395d6b51958a36836` | 0 HIGH / 0 CRITICAL (`npm audit --omit=dev`: 0) | 7 Alpine HIGH + 35 bundled `/usr/local/lib/node_modules/npm` (34 HIGH, 1 CRITICAL); 0 secrets |
| Frontend (`4.5.3-rootedops.1` / `dev-5556e8246899`) | `sha256:b1fb19666a6c24507064b5611d6693ecbaa5c07f66208c612d48793d256ff2d4` | 0 HIGH / 0 CRITICAL (`npm audit --omit=dev`: 0) | 3 Alpine HIGH + 2 Caddy Go binary HIGH (`CVE-2026-116587`, `CVE-2026-78661`); 0 secrets |

`scripts/mailflow-dev-release-test.sh` passed startup, migration 0082,
official-baseline upgrade preservation, encrypted backup/restore, and
pre-binding rollback startup. Base-image CVE remediation/disposition, registry
publication, independent fresh-host recovery, and live provider authorization
remain separately gated.

## Dependency update (`4.5.3-rootedops.2`)

Advisories published after the `.1` validation affect eight of its production
backend packages (four high, four moderate). Commit
`627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9` on `downstream/rootedops`
updates them. It changes no migration, route or frontend source. HTML
nested more than 1,000 levels deep is now dropped by the sanitizer, which is the
upstream fix for a denial of service.

Checked on this revision with Node 22.24.0:

- Production audit: 0 backend and 0 frontend findings.
- Backend tests without a database: 4,711 passed, 0 failed, 405 skipped. Most
  skipped tests need PostgreSQL.
- Backend lint, plugin boundaries and downstream hygiene passed.

Not yet run on this revision: the frontend suite and build, the matched image
build and scan, and `mailflow-dev-release-test.sh` upgrade, restore and rollback
checks. The OrgWorks branch carries a hosted contract test that runs the
PostgreSQL suites and machine API against this revision; see RootedOps #181 for
its result. The `.1` image IDs and scan results above do not apply to `.2`.

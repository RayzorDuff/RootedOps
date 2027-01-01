# OrgWorks acceptance

The browser-to-worker and sidecar baselines are recorded at
[`ee92f0d`](https://github.com/RayzorDuff/RootedOps/tree/ee92f0dd9ed5c3003cdf6026c1338d4baf8372aa)
in [draft PR #181](https://github.com/RayzorDuff/RootedOps/pull/181). The earlier
[engineering record](https://github.com/RayzorDuff/RootedOps/blob/ee92f0dd9ed5c3003cdf6026c1338d4baf8372aa/doc/ORGWORKS-CONTINUATION.md)
is immutable historical evidence. Its earlier component-only statements
have been superseded by the fuller browser and isolated recovery tests.

- Native Test3 browser acceptance exercised Appsmith CE, separate Authentik
  sessions, PostgreSQL authorization and attribution, real n8n execution,
  both synthetic organization profiles, and the manual invitation
  checkpoint. Denial, CSRF, logout, cookie replay and duplicate scenarios
  were covered. The browser panel is a sibling HTTPS origin. Appsmith
  datasource execution is outside the identity path.
- The shared format-2 inventory includes the optional encrypted sidecar
  as inert ciphertext. Independent rehydration recovered PostgreSQL state
  with worker access detached, preserved revocation tombstones, restored
  n8n state and encryption, and imported the private Appsmith artifact
  with provisioning disabled. Whole-stack orchestration does not activate
  the sidecar.
- The private broker test uses real PostgreSQL and a simulated HTTPS
  destination. It verifies secret delivery over TLS, lost-response
  reconciliation without repeated delivery, rotation, scoped revocation,
  restricted SQL permissions and secret-free command output and status.
  Provider adapter tests use synthetic responses.
- Closeout reran native browser-to-worker acceptance before opening the
  bounded Test3 evaluation. The Appsmith, Authentik and panel endpoints
  responded through owner-only sockets. The encrypted recovery harness
  separately verified that restored broker and worker permissions remain
  detached, pending user work is preserved, and the revoked credential
  and entitlement path stays revoked. The shared nightly script fixture
  also staged and published the encrypted payload byte-for-byte.
- [Fresh Host Recovery CI](https://github.com/RayzorDuff/RootedOps/actions/runs/47207121730)
  passed for the baseline. Live mailbox mutation, Google consent and
  MailFlow attachment remain separate acceptance gates.

Run the focused suites for current evidence on an isolated Test3 checkout.

```sh
tests/orgworks/native-browser-worker.sh
tests/orgworks/native-postgres.sh
tests/orgworks/native-gateway-worker.sh
tests/orgworks/native-broker.sh
tests/orgworks/native-recovery-package.sh
python3 -m unittest discover -s tests -p 'test_recovery_bundle.py'
python3 scripts/check_documentation.py
make release-check
```

Set the Python, Node, Playwright and PostgreSQL locations as appropriate.
The [operator guide](../../operations/orgworks.md) lists the Test3 browser
configuration and access procedure. Private credentials, raw browser data
and service logs stay outside the repository.


## Isolated MailFlow capability verification

On Test3, the capability probe reached the paired MailFlow containers at
`35b021c90c0fc0a2344060b9690cab69487138da` using a synthetic TLS CA. It
confirmed the configured Authentik entry and reported managed attachment as
unsupported. Browser tests in RootedOps PR #180 signed in through the
isolated Authentik service, preserved the existing user, admitted a regular
user once, rejected a foreign-domain user, and verified logout. Google
redirect selection and OAuth state tests stayed synthetic and made no
Google provider calls. The native OrgWorks provisioning acceptance above and
the MailFlow capability check cover separate operations. The managed API is
required before testing the complete broker-to-MailFlow mutation path.


## Operator interface feedback

During the first operator session, Appsmith access, individual Authentik
sign-in, both organization previews, Rooted Psyche submission and dependency
status were demonstrated. Operator acceptance was partial. Test3 service
logs show MailFlow cleanup completed at 23:53:53 UTC on December 3, 2026
and OrgWorks cleanup at 00:02:50 UTC on December 4, 2026. Their private
forwarding directories were removed. SSH forwarding failures after cleanup
are consistent with the sockets becoming unavailable. The evidence does
not establish the cause of any earlier application error.

## Managed MailFlow compatibility

Test3 verified the deployed compatibility revision
`34b1bf92db532cd56eb2a220f3f8bcd7eedbc360` and its Authentik provider.
The isolated MailFlow administrator session assigned an existing user,
held invitation and exact OIDC targets pending, and exercised retry,
credential rotation and revocation while preserving an unrelated personal
mailbox. These are MailFlow interactive operations.

The OrgWorks deployment probe reported the reviewed interactive capability
and unavailable machine interface. OrgWorks plans managed attachment as
an administrator checkpoint gated by identity and scoped credentials. The
gateway exposes no path to attest this checkpoint as an automated
entitlement. Native OrgWorks browser-to-worker validation passed separately
for both profiles. The operator's previously recorded acceptance remains
partial.

## Three-feature MailFlow evaluation

Test3 matched the corrected MailFlow revision
`8afaffc37a99958085f1278a541eab5a25f76975` and the reviewed runtime trees.
The Appsmith browser authenticated with Authentik and produced an approved
request in the PostgreSQL ledger. Actual n8n processed the synthetic mailbox
step. The private broker dispatched the fixture's explicitly approved
credential operation to the real MailFlow v1 API. The broker returned a
pending exact OIDC assignment. Normal first recipient authentication
attached it. The evaluator derived the recipient subject from the exact
MailFlow Authentik configuration and did not assume email or cross-client
subject equivalence.

MailFlow native acceptance covered read, idempotent replay and conflict,
scope and recipient rejection, managed credential rotation, revocation and
machine-policy invalidation. Native OrgWorks status rendering was verified
for both organizations with dependency ordering. The credential lease,
membership and organization approval remain ledger-backed. The private
broker handoff in this fixture is separate from automatic dispatch for a
new operator-created request. Credential import, provider identity evidence,
and organization offboarding still require the reviewed provider bindings.
The test host did not establish real mail connectivity or Google consent.

The on-demand launcher was exercised from clean synthetic databases,
verified exact local images, and generated current owner-only sockets,
certificate pins and a bounded operator window. Operator acceptance is
separate from this automated result.

## Native Appsmith identity feasibility

The Test3 experiment used the unmodified Appsmith CE 2.4.2 image
`sha256:ec74dfc5136c72f75581012226d56963dded0e5492e1153b7c35b3441072c49f`.
A disposable application was imported and published with ordinary button
widgets, one REST query and a browser JavaScript action. Two independently
authenticated local Appsmith users loaded the same published page in separate
Chromium contexts. A separate synthetic HTTP peer observed the datasource
requests on an internal Docker network. Appsmith's outbound request filter
remained enabled. It rejected the initial loopback datasource as designed.

| Experiment | Observed result |
| --- | --- |
| Published native REST query | Both executions reached the isolated peer. The protected peer returned HTTP 401 and Appsmith reported that downstream failure in its HTTP 200 action response. |
| Reverse proxy and action context | The action ingress received the Appsmith session cookie and a synthetic identity header. It received a multipart execution request. The outgoing REST request contained neither the cookie nor the ingress header. |
| Editable actor claim | Both REST requests sent the same client-controlled actor value. The protected peer rejected both. |
| Server-side email placeholder | This saved REST header was transmitted literally as `<<APPSMITH_USER_EMAIL>>` on this image and action configuration. This test does not establish behavior on another version or datasource configuration. |
| Ordinary browser control | The same-origin probe resolved each distinct Appsmith session through `/api/v1/users/me`. The anonymous control received HTTP 401. |
| Native JavaScript fetch | Both published action invocations reached the same-origin probe with credentials absent and received HTTP 401, despite passing `credentials: "include"`. |

A second published fixture tested a browser-mediated handoff. An ordinary
browser request with a valid Appsmith session obtained a synthetic opaque
approval expiring after 15 seconds. A native widget redeemed it through
Appsmith JavaScript. Each of two users produced a distinct synthetic actor
attribution. Both repeat redemptions returned HTTP 403 and an anonymous
issuance attempt returned HTTP 401. An unused approval submitted from a
different anonymous browser context nevertheless returned HTTP 200 under
the originating actor. The short lifetime and one-use check did not prove
session possession at redemption. The deliberately read-only probe never
called a provisioning endpoint.

The browser and datasource probes used synthetic Appsmith accounts. They
establish request propagation behavior. The separate OrgWorks gateway
security regressions cover its existing Authentik session and authorization
path. The experiment did not connect these native actions to that gateway.

### Protected published viewer

A follow-up used stock Appsmith CE 2.4.2, real disposable Authentik, the
OrgWorks gateway and a separate synthetic viewer reverse proxy on an
internal network. The editor account imported and published an app with
a native input, button and REST query using the normal Make application
public setting. The viewer proxy presented the Authentik-backed OrgWorks
browser session to the gateway for admission and stripped cookies before
forwarding to Appsmith. An unauthenticated browser received HTTP 401.
A synthetic employee with no OrgWorks administrator grant received
HTTP 403. This exercised gateway-backed admission, with no separate
Authentik proxy group policy configured.

A global and a Dank-restricted administrator rendered the published
widgets in separate browsers. Appsmith reported both as anonymous users.
The viewer forwarded the exact app entry, static resources, app-specific
consolidated viewer boot and page lookup, the anonymous profile query,
and the allowlisted action execution. Requests to the editor and
workspace routes were denied. No WebSocket route was needed for this
fixture. This is an observed route set for CE 2.4.2 and one app, with a
production multi-app and WebSocket policy still to validate.

Each viewer obtained a synthetic Authentik access token by authorization
code with PKCE in the harness and supplied it to the native query.
The same Rooted Psyche workspace query succeeded for the global
administrator and returned HTTP 403 for the Dank-only administrator.
The complete bearer was visible in the input and in the native Appsmith
execution request. It was absent from the two action response envelopes.
The harness did not establish server retention behavior. Logging out of
the OrgWorks browser session denied that viewer access while the other
viewer remained signed in. In a read-only control the other browser
submitted the first viewer's still-valid bearer after logout. The API
returned HTTP 200 with the original viewer's authority. The edge session
and bearer were therefore not bound to the same person. Direct-origin,
Authentik group removal, issuer revocation and token-expiry acceptance
were not completed. Token acquisition and transfer were test
harness controls. No operator-facing token bootstrap was deployed.

### Published native browser transport

The published native candidate combines unmodified Appsmith CE 2.4.2,
native widgets generated by `integrations/orgworks/appsmith/bind_native.py`,
the protected published viewer (`tests/orgworks/native-viewer.cjs`), and
the sibling-origin gateway transport (`integrations/orgworks/gateway/static/native_transport.js`).

#### Appsmith CE `ButtonWidget` pointer-event finding

Earlier runs timed out clicking **Dry run** (and previously **Load
organization**) with Playwright reporting `<div class="sc-cTVMo hnxaco">`
intercepting pointer events. `document.elementsFromPoint`, ancestor
inspection, and full-page screenshot capture on stock Appsmith CE 2.4.2
proved this was **not** an external widget overlap or layout collision:

- `sc-cTVMo hnxaco` is the button widget's own parent `ButtonContainer`
  (`DragContainer`) inside `.t--widget-buttonwidget.t--widget-dryrun`,
  with identical bounding geometry (`x=29.8125, y=508, width=289.1875,
  height=42`).
- In stock Appsmith CE 2.4.2 (`app/client/src/widgets/ButtonWidget/component/DragContainer.tsx`),
  `ButtonContainer` renders in all modes (`showInAllModes`, upstream
  Appsmith PR #12372) with an `&:after { content: ""; position: absolute;
  inset: 0; }` overlay on top of `<button>` and binds `onClick` directly
  to `ButtonContainer`.
- Real user mouse clicks hit `ButtonContainer::after` and fire
  `ButtonContainer`'s `onClick` natively, whereas Playwright's
  `getByRole("button").click()` fails its actionability check because
  `elementFromPoint` returns the parent `ButtonContainer` rather than
  `<button>` or a descendant.
- Updating `tests/orgworks/native-published.cjs` to wait for `<button>`
  to be visible and enabled and then perform a normal, unforced click on
  its `ButtonContainer` (`control.locator("..")`) unblocked all native
  button clicks without forced clicks, keyboard workarounds, or any
  Appsmith fork.

#### Multiline `TEXT_WIDGET` binding root cause and correction

After resolving button interaction, `Plan`, `Status`,
`EntitlementInventory`, and `RequestHistory` initially rendered empty
while `SessionStatus`, `WorkspaceStatus`, and `Acknowledge` (`enabled`)
worked normally. Inspection of stock Appsmith CE 2.4.2 and the SQL
ledger confirmed two causes:

- Appsmith CE 2.4.2 marks `Application.evaluationVersion` as read-only on
  import (`Imported Appsmith evaluationVersion=unset`) and defaults the
  evaluation worker to `self.evaluationVersion = 1` (`setupEvalEnv.ts`).
  Under `evaluationVersion <= 1`, `sanitizeScript` (`evaluate.ts`) runs
  `unescapeJS()` before `eval()`, turning `.join('\n')` into a literal
  newline inside single quotes (`SyntaxError`). Replacing `.join('\n')`
  with `.join(String.fromCharCode(10))` and setting `overflow="SCROLL"`
  resolved multiline rendering across all four widgets without backslash
  escapes.
- `orgworks.plan()` (`001-ledger.sql`) returns column `name` (not
  `step`), and `orgworks.audit.step` is nullable for request-level
  events. Updating `Plan` to `x.name + ' · ' + x.provider` and
  `RequestHistory` to `(x.step || 'request') + ' · ' + x.state` aligned
  all displayed rows with the ledger schema.

#### Native transport reliability

`integrations/orgworks/gateway/static/native_transport.js` was hardened
with bounded FIFO request queueing (replacing silent drops while
`active`), monotonic sequence and generation/selection fencing so delayed
responses cannot overwrite newer organization or request selections,
immediate `logout` preemption and organization-switch state clearing,
separate post-write refresh error reporting (`refreshError`,
`refreshStatus`, `lastCommittedRequestId`) so committed writes are never
repeated on refresh failure, preserved idempotency keys across
uncommitted write retries, and fail-closed `401`/`403` state clearing.
Deterministic regression coverage lives in
`tests/orgworks/native_transport_regression.cjs` (9 tests).

#### Isolated Test3 native published acceptance result

`ORGWORKS_NATIVE_PUBLISHED=1 tests/orgworks/native-browser-worker.sh`
**passed end-to-end** on an isolated Test3 checkout against unmodified
Appsmith CE 2.4.2, real disposable Authentik, PostgreSQL, and n8n,
verifying:

- Private Appsmith editor setup, import, publication, and protected
  public viewer admission (restricted and global administrators admitted;
  anonymous `401`, unauthorized employee `403`, and viewer
  editor/workspace routes `403` denied).
- Cross-organization denial (`Rooted Psyche` denied for the
  Dank-restricted administrator).
- Both **Dank Mushrooms** and **Rooted Psyche**: organization selection,
  automatic workspace load, individual/mailbox input, service checkbox
  selection, visible dry-run `Plan`, request submission and approval,
  `RequestInventory` reopening, visible `Status` and `RequestHistory`,
  and existing-member lookup (`Find by name` -> `ExistingPerson`).
- Synthetic n8n worker progression to `collaboration · awaiting_admin`,
  administrator checkpoint acknowledgement (`Record Essentials invitation`),
  workflow resumption to `activation · awaiting_user`, visible
  `EntitlementInventory` (`mailbox · active`), credential action
  planning (`issue`), organization-specific offboarding
  (`mailbox · revoked`), grant revocation denial (`403`), and explicit
  logout with replayed `__Host-orgworks-session` cookie rejection
  (`401`), plus direct PostgreSQL ledger attribution assertions.

Operator acceptance, independent fresh-host recovery, immutable image
publication, protected provider bindings and scoped machine credentials
for independently created operator MailFlow requests, and approved live
provider connectivity remain separate gates.

Deterministic validation can be run locally without live providers:

```sh
python3 -m json.tool integrations/orgworks/appsmith/OrgWorks.json >/dev/null
python3 integrations/orgworks/appsmith/bind_native.py https://panel.orgworks.test /tmp/orgworks-native-check.json
python3 -m json.tool /tmp/orgworks-native-check.json >/dev/null
rm -f /tmp/orgworks-native-check.json
node --check integrations/orgworks/gateway/static/native_transport.js
node --check tests/orgworks/native_transport_regression.cjs
node tests/orgworks/native_transport_regression.cjs
node --check tests/orgworks/native-published.cjs
node --check tests/orgworks/native-viewer.cjs
node --check tests/orgworks/native-appsmith.cjs
node --check tests/orgworks/native-authentik-browser.cjs
node --check tests/orgworks/native-browser-worker.cjs
sh -n tests/orgworks/native-browser-worker.sh
PYTHONPATH=integrations/orgworks/providers python3 -m unittest discover -s tests/orgworks -p 'test_*.py' -v
PYTHONPATH=integrations/orgworks/gateway python3 tests/orgworks/browser_session_regression.py
python3 tests/orgworks/mailflow_machine_regression.py
python3 scripts/check_documentation.py
```

On an isolated Test3 host with cached images and Playwright installed,
run the published native suite with (optionally setting a private
`ORGWORKS_DIAGNOSTIC_DIR` outside the repository to retain failure
screenshots):

```sh
ORGWORKS_NATIVE_PUBLISHED=1 \
  ORGWORKS_DIAGNOSTIC_DIR=/path/to/private/diagnostics \
  ORGWORKS_PYTHON=/tmp/orgworks-178-venv/bin/python \
  ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-browser-worker.sh
```

The MailFlow three-feature compatibility candidate
`8afaffc37a99958085f1278a541eab5a25f76975` (MailFlow PRs #1, #2 and #3;
RootedOps PR #180) remains separate from this OrgWorks native UI
recovery. The demonstrated fixture-approved broker dispatch to the
MailFlow machine API is distinct from an independently created operator
provisioning request, which still requires protected provider bindings
and separately issued scoped machine credentials.

### Operator acceptance corrections and interface refinement

Follow-up refinements addressed December 9, 2026 hands-on operator feedback while preserving unmodified Appsmith CE 2.4.2, native widgets, `GatewayTransport`, separate private developer authentication, and Authentik-protected operational access:

- **10-section structured native interface (`bind_native.py`):** Organized into clearly labeled sections (1. Organization and authenticated operator, 2. Person and organizational account, 3. Service selection, 4. Provisioning preview, 5. Request inventory, 6. Provisioning status and required actions, 7. Entitlements, 8. Credential management, 9. Request history, 10. Offboarding) using compact native `TABLE_WIDGET_V2` tables (`Plan`, `Status`, `EntitlementInventory`, `RequestHistory`) sorted in provisioning order with skipped steps last, adjacent checkbox labels (`alignWidget: "LEFT"`, `labelPosition: "Right"`), explicit accessible button colors, human-readable service/provider/state labels preserving canonical backend identifiers, clear selected-request identification after submission and approval, plain-language explanations for `pending`, `blocked`, `awaiting_admin`, and `awaiting_user`, conditional visibility for `Record Essentials invitation` (only when Dank Mushrooms `collaboration` is `awaiting_admin`), and explicit offboarding confirmation naming the person, organization, and affected services.
- **Authenticated operator context (`014-operator-context.sql`, `orgworks_gateway.py`, `native_transport.js`):** Added read-only `orgworks.operator_context(uuid)` (`GRANT EXECUTE` to `orgworks_gateway` only) and `GET /v1/operator`, fetched over `GatewayTransport` with session-generation fencing (preserved across organization switches and `403` denials, cleared fail-closed on `401` and `logout`).
- **Developer experience and zero editor validation errors:** Eliminated all six original Appsmith editor validation errors on `CredentialAction`, `ExistingPerson`, and `RequestInventory` (missing `defaultOptionValue` plus `optionValue` validation failing against empty `sourceData`), replaced trigger `if` statements with Appsmith `evaluationVersion = 1` expression-safe arrow IIFEs, explained disconnected editor preview via `appsmith.mode === 'EDIT'`, and hid the confusing Appsmith `Sign in` button on the published viewer using official unmodified Appsmith CE `unpublishedApplicationDetail.navigationSetting.showSignIn: false`. Verified **`0` Appsmith editor errors (`Debug`)** in live Test3 acceptance. Confirmed that residual `cs.appsmith.com` toast notifications inside the isolated editor originate from stock Appsmith CE backend cloud-service calls on the `--internal` no-egress Docker network (even with `APPSMITH_DISABLE_TELEMETRY=true`, `APPSMITH_DISABLE_INTERCOM=true`, and `APPSMITH_AIRGAP_ENABLED=true`), not from OrgWorks.
- **Evaluation harness improvements (`operator-evaluation.sh`, `operator_access.py`):** Replaced hardcoded historical checkout paths with the active checkout directory, added pre-launch prerequisite validation, differentiated `inactive`, `starting`, `ready`, `failed`, and `expired` evaluation states with progress milestones and sanitized failure diagnostics, and generated a six-account operator testing guide explicitly distinguishing local login from Authentik SSO login with readable private credential retrieval commands.
- **Validation:** Extended deterministic suites (`test_native_binder.py`, `test_operator_access.py`, `native_transport_regression.cjs` with 11 tests) and isolated Test3 native published browser acceptance (`native-published.cjs`) covering empty states, editor zero-error checks, hidden `Sign in`, both organizations, checkpoints, credential planning, offboarding, revocation, logout, and sanitized visual acceptance captures.
- **Refreshed MailFlow 4.5.3 compatibility integration:** Updated `mailflow_capabilities.py` and `operator-evaluation.sh` to recognize and verify the MailFlow 4.5.3 synchronized three-feature compatibility candidate `35ba0433968ee42cefa4c4bed6601169a428908c` (matched local images `sha256:ef6c407b89ac...` backend and `sha256:f6b46616dcc3...` frontend, alongside historical 4.5.2 `8afaffc3`) and four pre-configured synthetic Google OAuth applications (default unused, organizational associated, replacement unused, and legacy disabled unused).
- **Consolidated MailFlow downstream distribution (`4.5.3-rootedops.1`):** Updated `mailflow_capabilities.py`, `test_mailflow_capabilities.py`, and `operator-evaluation.sh` to accept downstream semver release strings (`4.5.3-rootedops.1`) and pin the consolidated `downstream/rootedops` revision `5556e8246899263cec5be0e02c79a97ec7fbe701` (matched local images `sha256:a2fae229253c...` backend and `sha256:b1fb19666a6c...` frontend). Isolated ephemeral paired OrgWorks + MailFlow revalidation on Test3 verified end-to-end Authentik SSO, AGPL-3.0 corresponding-source rendering, `/api/version` provenance, four synthetic Google OAuth applications, managed mailboxes, scoped machine API, and private broker handoff without disrupting the active operator evaluation session.

### MailFlow machine API contract in hosted CI

`tests/orgworks/native-mailflow-contract.sh` builds the pinned MailFlow
backend from its public source, runs MailFlow's own PostgreSQL suites, and
then drives the installed broker command against the running backend and the
real OrgWorks ledger. All processes share a network namespace with only a
loopback interface. `tests/orgworks/native-broker.sh` runs it after the
simulated destination, so the existing OrgWorks workflow covers it.

The contract covers a response lost after MailFlow commits, exact and
conflicting replay, an ungranted recipient, machine credential replacement,
rotation, offboarding and revocation. It also searches broker output, the
ledger, receipts and the MailFlow log for the synthetic secrets.

Writing it exposed a defect: the broker command accepted
`mailflow_policy_file` but sent the operation to the generic destination
endpoint, which MailFlow does not provide. Earlier Test3 acceptance called
the delivery function directly and did not exercise the command. The command
now uses the machine API in both MailFlow modes, with a regression test.

The contract does not cover Appsmith, Authentik, n8n, the MailFlow frontend,
attachment after a first login, or real mail transport. The browser
evaluation in `operator-evaluation.sh` still pins `4.5.3-rootedops.1` and
its local images. It needs a matched `4.5.3-rootedops.2` image pair and a
new run before that release has browser evidence.

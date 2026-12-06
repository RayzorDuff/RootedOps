# OrgWorks browser identity and recovery boundary


## Accepted architecture

OrgWorks targets the official Appsmith Community Edition. Developers and
platform administrators use native Appsmith authentication through a private
editor ingress. Operational users enter the published native application
through Authentik admission. The OrgWorks gateway separately resolves the
individual actor and checks organization permissions in PostgreSQL. Editor
SSO is outside initial acceptance. The standalone reference panel remains
available during native implementation. See [#139](https://github.com/RayzorDuff/RootedOps/issues/139)
for the platform-wide identity architecture.

The browser-only gateway mode uses the confidential Authentik OAuth client,
authorization code with PKCE, a verified issuer and dedicated audience, and
an opaque host-only session cookie. The gateway retains the access token
only in process memory. The session expires after five minutes or at the
earlier token expiry. Expired sessions cannot authorize requests and the
store prunes expired entries before saving new sessions. The gateway
requests no refresh scope. Each authenticated API request checks token
activity with Authentik and resolves current organization permissions.
Explicit application logout deletes the local session before attempting
provider token revocation. It leaves the Authentik sign-in session available
for a fresh application login. Provider outages fail API authorization
closed. A request already authorized when logout or revocation occurs can
finish. Removing a ledger grant denies later operations through that grant.
Confirm separate Authentik application-policy removal and IdP session
termination behavior against a deployed viewer before acceptance.

The approved viewer experiment established published boot and native query
execution. The checked-in browser-only mode prevents that experiment's
bearer transport from authorizing against the gateway. Appsmith JSObject fetch
omits cookies, and normal server-side REST actions do not see the browser
cookie. A handoff to Appsmith's server-side REST datasource remains open.
Keep access tokens, session cookies and provider secrets out of widget inputs,
Appsmith storage, query bindings, action requests and execution records.
Validate both successful and failed action traces when the native handoff
is available. The isolated fixture currently exercises the reference panel
using browser-only mode.

## Native browser transport

The isolated native candidate uses Appsmith's fixed-layout URL widget only
to load a blank gateway transport document. The Appsmith inputs, selections,
buttons, request inventory and status widgets remain native. Appsmith sends
operation data through its documented `postWindowMessage` interface. The
transport matches the dedicated viewer origin and parent window, then makes
a same-origin browser request to one of the existing gateway routes. The
gateway continues to verify the session, CSRF, resolved actor and current
organization access. The transport returns results through the widget's
documented message interface. The cookie, CSRF value, OAuth token and provider
credentials stay outside Appsmith bindings and action records.

The viewer ingress exposes the published page, its view-only boot resources
and static assets. It strips browser authentication before forwarding to
Appsmith and uses the gateway's current organization grant for admission.
Reserve the viewer origin for this application and keep the raw Appsmith
listener and developer editor private. The Test3 fixture uses separate ports
on the gateway hostname for viewer admission. Keep same-site browser cookie
behavior and narrowly scoped frame permissions when reviewing a deployment.

These operations use browser HTTP queries. Appsmith's server-side REST
datasource does not receive the gateway session. The Custom Widget document
uses an opaque sandbox origin with its default settings, and its documented
model and event interface does not convey the browser session. The
transport uses the URL widget's separate HTTPS origin and retains the usual
Appsmith sandbox settings. The standalone panel remains a regression surface.

[Appsmith widget messaging guide](https://docs.appsmith.com/build-apps/how-to-guides/Communicate-Between-an-App-and-Iframe)

## Reference layout

The reference layout embeds the gateway's URL panel using the fixed-layout
Appsmith CE 2.4.2 Iframe widget. Appsmith hosts the private page. The panel
owns the provisioning controls and calls its own HTTPS API. Run the panel on
a different origin in the same HTTPS site as Appsmith. Use a dedicated panel
hostname. Set the exact allowed Appsmith origin in the panel's frame policy.
Keep Appsmith editor access and its private sharing settings independently
restricted. The panel and its API enforce their own authorization.

Appsmith's authenticated REST datasources share configuration across queries.
Incoming reverse-proxy headers would authenticate the incoming Appsmith
request only. No forwarding by Appsmith has been assumed or configured.
Appsmith user fields, caller-supplied proxy headers and posted role or actor
fields carry no authority. Using the URL iframe also avoids relying on the
sandboxed inline-document widget, which has an opaque origin. Keep the
inline-document sandbox enabled. The same panel can open directly in its own
top-level browser tab if the application is deployed across different sites
or the browser blocks embedded cookies.

The browser navigates to Authentik in a top-level tab. The gateway performs
the authorization-code exchange with PKCE, validates one-time state and the
ID-token nonce, checks the issuer, dedicated audience and JWKS signature,
and binds the access token to the same subject. In the original reference configuration it discards both tokens
before returning a random, host-only, HttpOnly, Secure cookie. No token or
proxy identity header is sent into Appsmith or its datasource state. Cookie
requests use the panel's exact HTTPS origin and a per-session CSRF token for
writes. The gateway resolves organization access and actor UUID in
PostgreSQL for every operation. The session expires at the earlier of five
minutes and the access token's expiry. Explicit panel logout deletes the
session server-side. IdP-side logout and revocation are bounded by the local
session lifetime. Database grant removal applies to subsequent requests
even if a panel session remains active.

Use one gateway process for the in-memory, bounded session store in this
reference. A process restart invalidates existing sessions. A multi-worker
deployment needs a private shared session store and atomic one-time login
state consumption. End TLS at the gateway in the reference layout. If a
reviewed edge terminates TLS upstream, expose the gateway only to that edge,
set WSGI's HTTPS scheme through an authenticated/private transport, reject
unexpected Host values and overwrite inbound forwarding and identity
headers. Exclude callback query strings, cookies and authorization headers
from logging and tracing. Do not publicly expose the upstream Appsmith or
gateway listeners around the reviewed HTTPS entry points.

## Reference evaluation before the native browser transport

The provisioning UI in the original evaluation is the gateway panel.
The checked-in Appsmith export provides the application and page shell.
The evaluation binder replaces the canvas with one iframe. All provisioning
forms, queries, history, checkpoints and lifecycle controls run in the
gateway panel. The previous choice kept the gateway cookie on its own
origin and preserved verified actor attribution while evaluating Community
Edition. The panel remains a functional reference. Native provisioning
through the Appsmith editor and published page remains unaccepted.
See [#178](https://github.com/RayzorDuff/RootedOps/issues/178) and
[PR #181](https://github.com/RayzorDuff/RootedOps/pull/181).

MushroomProcess stores native widgets and queries in its Appsmith export.
SignatureGate-Appsmith stores native pages and separately declared datasources.
These establish authoring patterns. Their existing datasource definitions do
not establish an Authentik issuer and subject for every OrgWorks call.
[#151](https://github.com/RayzorDuff/RootedOps/issues/151) tracks the shared
identity question.

In Appsmith CE 2.4.2, the authorization-code datasource callback persists
the token in datasource storage keyed by datasource and environment. Native
queries therefore cannot use that configuration to forward each viewer's
identity. Proxy authentication on ingress also does not attach viewer identity
to the separate server-side datasource request. Appsmith documents a
server-side session email placeholder. Even where available, that email lacks
the verified Authentik issuer, subject and session continuity needed here.
[Appsmith CE source](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-server/src/main/java/com/appsmith/server/solutions/ce/AuthenticationServiceCEImpl.java)
[Appsmith REST datasource documentation](https://docs.appsmith.com/connect-data/reference/rest-api)

The preferred investigation is an identity-aware Appsmith action integration
that can associate each allowed datasource invocation with a verified viewer
session. A proxy on its own cannot correlate the two requests. A maintained
Appsmith hook or extension would need to attest the action and intended
gateway audience, use an immutable issuer/subject, and support single-use
proofs, session checks and logout. The gateway must still enforce organization
and action permissions using PostgreSQL. Verify supported extension hooks in
the deployed version before committing to this design.

A separate browser-mediated, single-use authorization handoff is another
candidate. It requires a supported path to bind the handoff to the originating
Appsmith user and exact action, and tests showing that platform execution
records and client state cannot expose a redeemable grant. A same-origin
browser action interface could also work if Appsmith exposes a supported
cookie-aware browser call from native widget actions. Confirm that hook and
test CSRF, replay, session isolation and sign-out before enabling it. A paid
OIDC login feature would still need proof of per-query actor propagation and
is outside the Community Edition requirement.

The current panel remains available for regression comparison. No native
mutation control should be enabled until two simultaneous sessions and a
restricted organization admin can independently demonstrate correct actor
attribution, scope enforcement, logout and replay rejection on the published
app and the gateway.

### Test3 feasibility and decision

[Test3 browser and HTTP observations](../acceptance/orgworks.md#native-appsmith-identity-feasibility)
confirm that stock CE does not expose individual Authentik identity at
either tested native action boundary. The Java session service can resolve
an authenticated Appsmith user during action ACL checks. The REST executor
receives the action DTO, datasource and configuration, with no verified
Authentik principal. In the JavaScript worker the fetch override always
sets `credentials: "omit"` after applying caller options.
[Action executor source](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-server/src/main/java/com/appsmith/server/solutions/ce/ActionExecutionSolutionCEImpl.java)
[Worker fetch source](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/client/src/workers/Evaluation/fns/overrides/fetch.ts)

The preferred next architecture for review is server-side attestation at
the REST action transport boundary, using an upstream supported hook if
one can be made available. Scope a prototype to published actions and
operator-configured gateway destinations. Establish the immutable Appsmith
instance/user ID association with an Authentik issuer and subject through
an explicit flow proving both authenticated sessions. A trusted issuer
would mint a short-lived, one-use proof for the actual action ID, gateway
audience, method, route and resolved payload digest. The gateway would
check the linked session, consume the proof atomically, and authorize the
action against current organization grants. Proofs should be added
immediately before transport and excluded from action data, telemetry,
browser responses and persisted credentials.

An ingress relay could resolve the Appsmith session and mint a similar
proof. Carrying it through the observed multipart action endpoint would
require ownership of that version-specific protocol, exact action and
environment allowlists, tamper-proof binding to the outgoing request, and
network controls around direct origin and datasource egress. A native
browser fetch change would require an explicit same-origin allowlist and
a dedicated application origin. It would expand the worker's current
credential boundary and would still need independent gateway origin,
CSRF and role checks. A broad change to include cookies is inappropriate.

The browser-mediated test allowed pre-use transfer across browser sessions.
A secure version needs proof of possession tied to the originating session
and exact operation, in addition to one-use, expiry and audience checks.
Avoid placing an authorization code in a URL or in ordinary Appsmith
execution state. The demonstrated handoff is unsuitable for production.

A source-based solution needs a pinned, reproducible CE build, an image
scan, a two-user authorization and redaction regression on every upgrade,
and review of upstream extension options. Paid SSO would require separate
approval and evidence that a verified viewer identity reaches each action.
This decision does not adopt a custom build, paid edition, or protocol
interception in deployed OrgWorks.

### Minimal-maintenance options

Keep access control, Appsmith session establishment, workspace admission,
API action identity and OrgWorks role enforcement distinct. Authentik forward
auth in Nginx can enforce access before Appsmith. Preserve the official local
Appsmith sign-in and a separately restricted emergency administration route.
The proxy can verify both sessions and register an immutable association,
but stock datasource requests do not carry either session to the gateway.
The tested app-level handoff likewise lacks a binding at redemption.
An external relay is viable for investigation only if it owns the action
protocol, binds both sessions and the resolved outgoing action, strips
client actor claims and fences direct origin. That protocol is version
specific and has no demonstrated supported contract.

CE 2.4.2 exposes Google and GitHub client registration and a Google callback
setting. Those settings belong to those providers. The CE custom client
registration manager returns no custom registration. Form login and the
social sign-ins are legitimate native session entrypoints. They provide
no supported external session minting or Authentik provider alias.
No provider impersonation or interception was attempted.
[CE settings](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-server/src/main/resources/application-ce.properties)
[CE registration manager](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-server/src/main/java/com/appsmith/server/authentication/oauth2clientrepositories/ce/CustomOauth2ClientRepositoryManagerCEImpl.java)

The shipped image separates the Java server JAR from a PF4J datasource
plugin directory. The workspace plugin installation method activates a
registered catalog entry. Upstream's plugin contribution procedure also
adds a catalog migration. The plugin execution interface receives a
connection, execution DTO and configuration. It does not declare a
trusted viewer principal or an authentication provider extension. Depending
on Spring's internal reactive security context or modifying the catalog
outside the supported build would be release-specific, even if a custom JAR
could load. No plugin with verified per-user authorization was demonstrated.
[CE plugin configuration](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-server/src/main/java/com/appsmith/server/configurations/PluginConfiguration.java)
[Plugin executor](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/appsmith-interfaces/src/main/java/com/appsmith/external/plugins/PluginExecutor.java)

| Option | Maintenance boundary and decision |
| --- | --- |
| Forward auth and native session | Official image and existing Nginx/Authentik, zero CE changes. Useful for entry protection and dual-session association. Native action identity remains open. |
| External action relay | Official image and one independent relay, zero CE changes. Depends on private action request encoding and needs a version-matched compatibility suite and direct-origin fencing. Remains unaccepted. |
| Datasource JAR | One potential plugin module plus catalog registration. No supported principal or authentication extension was found. No independent plugin upgrade or rollback contract was verified. |
| Pinned server attestation patch | Prefer one server module at the action execution/transport boundary, plus a small independent session and identity service if needed. The build script packages the Java backend and plugins separately. A transport-only change should allow retaining the official frontend, subject to a verified server artifact build and runtime test. No patch size, build time or resource measurement exists yet. |
| Full fork or commercial SSO | Full fork deferred. Commercial SSO would require approval and still needs proof of action-level propagation. |

For a server-only candidate, maintain an explicit patch against the
Apache-licensed CE sources, pin and scan the complete deployed image,
rebuild and rerun the native two-user acceptance suite on each upstream
security update, and test rollback using the official distribution with the
native privileged datasource disabled. Preserve existing sessions and app
ownership through dual verification with stable account IDs. Keep reusable
identity integration under RootedOps shared integration ownership and
OrgWorks-specific grants under OrgWorks. Do not activate commercial
functionality or consume proprietary source.
[Server build](https://github.com/appsmithorg/appsmith/blob/v2.4.2/app/server/build.sh)

### Published viewer with external admission

The disposable stock CE viewer demonstrates a legitimate separation
between developer login and application viewer admission. Public Appsmith
publication cannot itself confer sensitive access. Prefer dedicated viewer
origins, explicit application and action allowlists, a separately
restricted editor origin, and a private Appsmith upstream. Pin viewer
requests to the intended app and page, including consolidated boot calls.
Treat native action inputs as user-controlled and always authorize the
resolved operation at the protected gateway.

The documented custom-authentication pattern can transport an individual
token through a native query. The Test3 fixture verified this against the
real OrgWorks API, and also showed that the bearer is present in the
Appsmith action request. The plain bearer path does not bind a request to
the same Authentik session admitted at the edge. The Test3 control accepted
a still-valid bearer from a different authorized viewer after its owner
logged out. Keep this avenue ahead of
a source patch, with a trusted same-session authorization bridge and
request-bound proofs still required before enabling provisioning. Do not
persist access or refresh tokens in Appsmith state. Keep the production
editor and publication settings outside this experiment.
[Appsmith custom authentication](https://docs.appsmith.com/advanced-concepts/custom-authentication)
[Appsmith permissions](https://docs.appsmith.com/advanced-concepts/granular-access-control/reference/permissions)
[Appsmith embedding documentation](https://docs.appsmith.com/advanced-concepts/embed-appsmith-into-existing-application)

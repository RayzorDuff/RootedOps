# OrgWorks browser identity and recovery boundary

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
and binds the access token to the same subject. It discards both tokens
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

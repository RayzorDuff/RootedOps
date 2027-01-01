# Operate OrgWorks

Use the private Appsmith page to preview, submit and approve email and authentication provisioning. The embedded panel opens Authentik in the top-level tab for sign-in. After consent, return to the Appsmith page to continue. Appsmith sharing remains a separate access control. The gateway performs every organization authorization check.

Configure the existing gateway environment plus
`ORGWORKS_PANEL_ORIGIN`, `ORGWORKS_APPSMITH_ORIGIN`, and a privately stored
`ORGWORKS_OIDC_CLIENT_SECRET`. Register the panel's exact
`/panel/callback` URL on the confidential OrgWorks Authentik client. Limit
its grants to authorization code and its scope to OpenID. Render a deployment
artifact using `integrations/orgworks/appsmith/bind_panel.py` with the
verified HTTPS panel origin and a new output path. Import it into the
dedicated private workspace. The unbound export keeps provisioning disabled.

## Encrypted recovery package

With OrgWorks workers drained and provider connectivity disabled, capture
a consistent custom-format PostgreSQL dump (`ledger.dump`), dedicated
n8n state (`n8n-state.tgz`), and protected configuration
(`protected-runtime.env`) in a private directory. Include the n8n encryption
key or its protected resolver reference, and the approved Authentik and
provider binding references. Exclude session stores, raw bearer tokens,
browser cookies and execution history. The session store in this reference is
in memory and is never archived. Keep the encryption identity off the backup
host.

Run `integrations/orgworks/recovery/seal.sh` with the private directory,
the approved age recipient and a new output path. Set
`BACKUP_ORGWORKS_PACKAGE` explicitly for the shared RootedOps backup. Its
format-2 inventory requires the encrypted sidecar and the existing checksum
and publication checks cover it. Existing snapshots without OrgWorks remain
valid. The shared restorer leaves this sidecar encrypted and inert.

Use `unseal.py` with the age identity in a new private staging directory.
Restore PostgreSQL into a new isolated database with service CONNECT
revoked. Import workflows and the Appsmith artifact into isolated instances
with provider connectivity detached. Recheck offboarding receipts against
post-cutoff revocation evidence before reviewing any pending operations.
The snapshot alone cannot prove that historical permissions are still
current. Keep workflow triggers and provider bindings disabled while
reconciling restore state. Rollback removes only the disposable restores and
leaves the original encrypted snapshot and release artifacts intact.

## Isolated Test3 evaluation

Run on Test3 as `rootedops` from the OrgWorks checkout. This procedure requires
Docker with the cached images used by the harness, Nginx, the Python gateway
dependencies, and a local Node and Playwright installation. Use the provided
synthetic credentials file only with the disposable deployment. The harness
creates an internal Docker network and runs browser acceptance before making
owner-only Unix sockets available. It retains the evaluation for at most
one hour. A stop marker releases the resources earlier.

```sh
python3 -m venv /tmp/orgworks-178-venv
/tmp/orgworks-178-venv/bin/pip install -r integrations/orgworks/gateway/requirements.txt
ORGWORKS_EVALUATION_SECONDS=14820 \
  ORGWORKS_PYTHON=/tmp/orgworks-178-venv/bin/python \
  ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-browser-worker.sh
```

Use the private directory printed after **evaluation ready**. On your local
computer resolve `appsmith.orgworks.test` and `panel.orgworks.test` to
`127.0.0.1` in a local browser profile. Replace the two shell
variables below with your existing Test3 SSH destination and the printed
directory. The forward binds only to local loopback. The browser uses a
dedicated profile for the disposable test certificates.

```sh
ssh -o ExitOnForwardFailure=yes -N \
  -L "127.0.0.1:18444:$evaluation_dir/appsmith.sock" \
  -L "127.0.0.1:18443:$evaluation_dir/panel.sock" \
  -L "127.0.0.1:9443:$evaluation_dir/authentik.sock" "$test3"
```

For a Chromium evaluation profile, obtain the two certificate public-key
pins over the existing SSH connection. This scopes the disposable browser's
certificate exception to the evaluation keys. Use the same shell variables
as for the forward, and keep the tunnel open.

```sh
panel_pin=$(ssh "$test3" cat "$evaluation_dir/server.crt" |   openssl x509 -pubkey -noout | openssl pkey -pubin -outform DER |   openssl dgst -sha256 -binary | openssl base64 -A)
auth_pin=$(ssh "$test3" cat "$evaluation_dir/certificate.pem" |   openssl x509 -pubkey -noout | openssl pkey -pubin -outform DER |   openssl dgst -sha256 -binary | openssl base64 -A)
chromium --user-data-dir="$(mktemp -d)"   --host-resolver-rules='MAP appsmith.orgworks.test 127.0.0.1, MAP panel.orgworks.test 127.0.0.1'   --ignore-certificate-errors-spki-list="$panel_pin,$auth_pin"
```

Read `operator-access.json` from that directory through your authorized SSH
session. It holds the Appsmith URL and the short-lived synthetic operator
passwords. Keep it private. Open the recorded Appsmith URL, sign in to
Appsmith, then use **Sign in with Authentik** in the panel. Deployments with a
configured `ORGWORKS_APPSMITH_RETURN_URL` return to that Appsmith application
after sign-in. The gateway accepts an exact application URL on the configured
Appsmith origin, selected by server configuration. Appsmith and the panel
still have individual sessions. If the browser blocks the panel's
host-only cookie in the embedded context, use the dedicated panel directly. For a new evaluation, choose an unused synthetic address with the selected
organization's domain. Use **Existing person** to find an active member in
that organization and select the person explicitly. The profile presets
cover mailbox-only and mailbox with activation. **Choose services** lets
you select individual services, with prerequisite checks in the ledger.
Preview before submitting, then open the saved request to approve it.
**Request inventory** reopens existing requests and shows recent history,
entitlements, and outstanding work. **Refresh status** reads the latest
worker state. After a verified Essentials invitation, record the
administrator checkpoint when prompted. User-side steps require their own
evidence. The panel cannot attest user consent or issue scoped passwords.

When a supported credential action is available, the panel records it for
administrator reconciliation. Organization access revocation records local
revocation and pending provider actions. Use the observed state to verify
completion. Individual application-role grants require their separate
integration. On supported MailFlow builds, administrators can create, rotate
and revoke assignments interactively in MailFlow. OrgWorks records the
manual checkpoint after identity prerequisites. Confirm any action in
MailFlow itself. The external machine API is required for automatic
attachment, credential delivery and reconciliation.
Close the local browser profile and SSH tunnel after evaluation. To stop
early, create the `stop` file within the private evaluation directory.
For the transient Test3 service named `orgworks-178-evaluation`, use
`systemctl --user stop orgworks-178-evaluation` to stop it and run cleanup.
The service can also end if the Test3 user manager exits.

## Live pilot acceptance

The first separately authorized live pilot is `ray@dankmushrooms.net`.
Before approval, an operator must verify the existing Authentik principal's
immutable issuer and subject, active Dank Mushrooms membership, confirmed
mailbox ownership and destination entitlement. Preview mailbox onboarding
with the verified principal record. Compare the proposed services, mailbox
reservation, group grants and planned checkpoints against the actual
approved change. A preview performs no live mutation.

Required configuration includes a confidential Authentik client, exact
origins and callback, assigned organization grants, a provider-isolated
worker and a dedicated broker login bound to the organization. Store the
PurelyMail account token, destination-scoped token and database authentication
in different protected references. Restrict any Authentik service token to
the approved group and user objects. Verify provider connectivity and
recovery fencing in a fresh isolated deployment before enabling any live
provider path.

After separate live authorization, reconcile the mailbox against the
PurelyMail account listing and operator-confirmed ownership. A missing
mailbox requires separately reviewed creation with the welcome email
disabled. A conflicting or ambiguous record requires manual reconciliation.
Use an approved one-time out-of-band handoff to the verified account holder
for initial webmail access, then require password rotation and MFA as
supported. Keep all credentials and verification codes outside requests,
receipts and browser state. An operator sends the Essentials invitation
through the team dashboard, confirms the exact address and records
attestation. The account holder completes Google activation, signs in to
Authentik, and grants any independent OAuth consent. Group changes must
target the approved existing principal and explicit organization groups.

The scoped PurelyMail app-password creation and lost-response hold remain
administrator checkpoints. The broker can deliver an externally verified
credential through the reviewed MailFlow v1 machine API. Before enabling a
live broker binding, review the exact destination release and grant only
the required operations and approved MailFlow recipient. Verify the MailFlow
provider, issuer and subject separately from the OrgWorks login identity.
Keep the pilot pending until the production deployment, release security,
independent recovery and live-provider change are approved. The Test3
assignment proves the application contract with synthetic credentials.

A deployment operator can run the read-only capability probe from a trusted
network when reviewing a pinned MailFlow deployment.

```sh
python3 integrations/orgworks/providers/mailflow_capabilities.py "$MAILFLOW_ORIGIN" "$MAILFLOW_REVISION" authentik
```

Pass `--ca-file` for the isolated evaluation CA. The probe checks health,
the exact build revision and the named OIDC provider. Reviewed revisions
can report browser administrator and v1 machine API support from the
pinned build identity. Check the machine policy and scoped credential
separately. The probe has no provider administration credential or mutation
capability. Sign in individually
through MailFlow. Google mailbox authorization is a separate MailFlow user
action. Keep Google Contacts consent separate. Provisioning can continue
while the managed MailFlow step is pending.

Success means one mailbox, an unchanged primary Authentik account, only
approved organization grants, verified Google access, and one managed
MailFlow entitlement once supported. Confirm repeated reconciliation creates
no extra provider objects. For partial completion, disable the affected
worker, reconcile by stable provider subject, operation and resource
reference, and keep uncertain credential issuance on hold. For offboarding,
drain and reconcile outstanding leases, revoke OrgWorks grants and the
specific MailFlow entitlement, revoke the organization credential and remove
only approved organization groups and memberships. Leave personal accounts,
other memberships and provider data intact unless a separate retention
decision authorizes their removal.

## Operate the private credential broker

Run the broker as a dedicated OS account. Use a dedicated database login
bound by the ledger owner in `orgworks.broker_principal` and grant only
schema usage and execute access to `broker_action(uuid)`,
`broker_begin(uuid)` and `broker_confirm(uuid,uuid)`. Keep the broker
and its secrets inaccessible to Appsmith and n8n. Restrict outbound
connectivity to the reviewed destination. The gateway and worker must
have separate database roles. Restored credentials and login grants stay
detached until reconciliation and destination review.

The private broker config has `organization`, `destination_origin`,
`database_file`, `destination_token_file` and an optional `ca_file`.
The database file contains the broker DSN. The destination token file holds
only the destination-scoped token. The config and credential files must
be regular files owned by the broker, with no group or other permissions.
The supported deployment uses a verified HTTPS origin and no network proxy.
Never place these files in Appsmith, n8n, a Git checkout or a shared log.

Plan the action with the authenticated OrgWorks API and record the
operation UUID. After an operator has verified the provider state, place
an operation-bound import file in the broker's private input directory.
It carries `operation`, `credential` and `prior_revoked`. For issue,
supply the approved scoped credential and set `prior_revoked` to false.
For rotation, supply the new scoped credential only after verifying
revocation of the previous credential. For revocation, use a null
credential after provider revocation has been verified. Use an approved
secret handoff, then remove the temporary import after reconciliation.

```sh
python3 integrations/orgworks/broker/credential_broker.py "$broker_config" "$operation"
python3 integrations/orgworks/broker/credential_broker.py "$broker_config" "$operation" \
  --operator-import "$private_import"
```

The first form reconciles read-only for the generic destination contract. With
a MailFlow configuration it reports the recorded ledger state and contacts
nothing; see [MailFlow broker configuration](#mailflow-broker-configuration). If delivery is interrupted, repeat
the read-only command first. A missing receipt for an ambiguous action
requires provider and destination review. Preserve the same operation
identifier until it is resolved. Do not issue another application password
to clear a hold.

### On-demand integrated Test3 evaluation

Run the start command from the active Test3 development checkout as its owner (for example `/home/rootedops/RootedOps-OrgWorks-dev`).

```sh
cd /home/rootedops/RootedOps-OrgWorks-dev
tests/orgworks/operator-evaluation.sh native start
```

Omit `native` to launch the legacy embedded reference panel instead of the published native Appsmith fixture. In the native evaluation, the published operational link uses Authentik SSO (with Appsmith's built-in `showSignIn: false` navigation setting hiding Appsmith's separate `Sign in` button), while the private developer editor uses the separate local Appsmith developer login. In editor preview, OrgWorks explicitly explains that gateway session transport remains disconnected outside the published Authentik-protected viewer. Any `cs.appsmith.com` toast notifications observed in the isolated editor are stock Appsmith CE backend cloud-service calls failing inside the `--internal` no-egress Docker network rather than OrgWorks application errors. The standalone reference panel remains available for comparison.

Before launching services, `operator-evaluation.sh` validates required host commands, systemd user bus access, Docker permissions, Python/Node/Playwright runtimes, cached OrgWorks images, and the exact local MailFlow image pair identity and revision. During startup it prints staged progress milestones and sanitized failure diagnostics on error. Use `status` to clearly inspect whether the pair is `inactive`, `starting`, `ready`, `failed`, or `expired`. Use `access` to retrieve current SSH and macOS Chrome commands, certificate pins, an operator testing guide covering all six synthetic account categories (explicitly distinguishing local login from Authentik SSO login), readable private credential retrieval commands, and cleanup deadlines. Use `launcher` to retrieve the Mac shell launcher. Both `access` and `launcher` require a `ready` evaluation and owner-only forwarding sockets. The useful window is approximately four hours after the pair becomes ready. Use `stop` to end and clean up early; start again after expiry to get new paths and certificates.

Open the seeded Dank Mushrooms request in OrgWorks and verify mailbox
creation, administrator checkpoint history and the recorded credential
operation. Open MailFlow as the synthetic `machine` recipient to inspect
attachment for that request. The workflow uses synthetic providers and
the actual MailFlow machine API. Its loopback test mailbox host does not
offer message transport. Inspect MailFlow's managed mailbox and machine
credential panels with the local synthetic administrator. The fixture
invalidates its startup machine credential after verification. New dispatches need a scoped machine credential and an approved recipient
association. Use the seeded request for inspection.

### MailFlow broker configuration

Apply the OrgWorks migrations before granting the dedicated broker login
access. Keep the broker disabled on restored systems until the fencing and
credential replacement checks have passed. Configure a verified TLS MailFlow
origin, the private machine credential and `mailflow_policy_file` once per
organization. The owner-only policy contains the expected OrgWorks identity
`issuer`, MailFlow `provider_id` and approved non-secret IMAP/SMTP
`configuration`. The broker derives the authentication username from
the approved organizational mailbox.

Register each approved recipient once in `orgworks.mailflow_recipient`.
A row associates the organization's existing ledger issuer and subject with
the MailFlow OIDC provider and its verified subject. Keep writes with the
authorized deployment operator. Never infer the association from email or
assume two OIDC clients have identical subjects. Grant the scoped broker
login access to the broker functions only. The operator must separately
issue a MailFlow credential with explicit recipient or assignment grants.
The machine API cannot mint its own credentials or expand those grants.

Select MailFlow on the provisioning request and approve it. Plan the credential
operation after the mailbox is reconciled. Supply the protected provider
credential import to the broker for that operation after completing the
provider's administrator checkpoint. No per-operation MailFlow binding file
is needed for policy-based dispatch. The broker pins the resolved non-secret
intent before contacting MailFlow. Retain the exact protected import for
reconciliation. On an ambiguous result, retry the same approved operation
and import. The broker uses the operation UUID as the idempotency key and
checks current assignment status. A pending assignment requires the
recipient to complete ordinary MailFlow authentication.

For policy-routed credentials the broker records the assignment ID with the
confirmed operation and derives later rotation and revocation routes from
that record. An existing legacy configuration can keep using
`mailflow_binding_file`. The broker rejects configurations selecting both
modes. Legacy assignments without a recorded policy delivery still require
their previously approved explicit binding for lifecycle operations.

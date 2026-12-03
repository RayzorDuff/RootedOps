# OrgWorks continuation

Issue #178. Worktree `/home/rootedops/RootedOps-OrgWorks`, branch
`feature/178-orgworks`, based on main `d917417`. The clean worktree is
separate from the recovery and integration worktrees.

## Test3 inventory

The host reports localhost, runs commands as rootedops, and has the Test3
private relay units and recovery container inventory. Inventory recorded 6 CPUs,
11 GiB available RAM and 76 GiB available on /. Docker inventory is available
through sudo. Candidate B/C offline containers are retained and stopped. The
Candidate A service replicas, WooCommerce fixture and SignatureGate test stack
include running services. Retained backup/evidence directories include
`test3-backups`, `test3-clean-guests`, and `test3-orchestration-dec03-verified`
under /home/rootedops. No qemu/restic/rclone/rsync process was visible at the
inventory point. Treat all existing services, volumes, snapshots and files as
owned by their respective projects. Configuration inspection uses repository
templates and image metadata, without reading restored secret values.

## Coordination

Reviewed #178, #139, #144, #134, #163, #177, #149, #150, #151, #160 and #175.
MailFlow branch `origin/feature/144-mailflow-custom-images` at `61ec826`
contains the current image preservation candidate. Its release notes separate
multi-Google OAuth from upstream managed mailbox PR #2. The director tool is
present on that branch. Keep it in place and integrate through reviewed
interfaces as changes land. No predecessor branch merge is needed for the
ledger. Grouped backup and orchestration work remains on its own branches.
Review the live release API and recovery contracts again before writing shared
deployment integration.

## State

Inventory, ledger, synthetic workflow and Appsmith foundation increments are
published in draft PR #181. No production mutation performed.

## Verified increments

- Architecture and threat model established. MailFlow candidate is PR #180.
- PostgreSQL schema, organization profiles, least-privilege callable interfaces,
  dry-run planning, submission, explicit approval, mailbox reservation and
  worker lease/receipt foundations are committed. The SQL gateway interface
  assumes an already verified actor. No HTTP auth gateway is deployed.
- Native Test3 PostgreSQL 16 verification passed inside a disposable
  network-disabled container. Covered both profiles, existing-person
  reference, new ledger person, mailbox-only dry-run, unprivileged and
  cross-organization denial, duplicate request and mailbox rejection,
  dependency enforcement, retry, stale-lease denial, user-action state,
  entitlement receipts and a logical dump/restore of audit and step state.
  A new ledger person does not imply Authentik enrollment.
- Native n8n 2.16.1 import and execution passed for both deterministic mailbox
  fixtures in an ephemeral container with `--network none`. The fixture
  exercises an actual parent/sub-workflow call and checks receipt shape.
  It uses no provider credentials and has no database connection.
- Native Appsmith CE v2.4.2 accepted the portable export in a disposable
  network-disabled instance. Using the existing SignatureGate Playwright
  installation, a synthetic local operator imported and published the app,
  confirmed it was private, loaded the provisioning page in Chromium and
  verified both actions were disabled. Authentik integration and operating
  the provisioning lifecycle through this page remain unverified.
- `make validate` passed (9 existing Authentik regression tests).

## Reproduce and roll back

From this worktree on Test3:

```sh
sudo -n docker run --rm --pull never --network none --user postgres \
  --entrypoint sh -v "$PWD:/source:ro" -w /source postgres:16 \
  -c 'tests/orgworks/native-postgres.sh'
sudo -n tests/orgworks/native-n8n.sh
ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-appsmith.sh
make validate
git diff --check origin/main HEAD
```

The checks use cached images and ephemeral PostgreSQL, n8n and Appsmith
instances with no published ports or attached provider networks.
Each container is removed on exit. The PostgreSQL runner also works without
Docker on a host with the PostgreSQL server binaries and an unprivileged
account. Set `ORGWORKS_PG_BIN` if the server binaries are outside the path
reported by pg_config. No OrgWorks daemon, database, volume or gateway
remains provisioned on Test3 by these checks. Do not clean existing Test3
candidate resources.

For the next isolated deployment, provision separate NOLOGIN roles
`orgworks_gateway` and `orgworks_worker` before applying migrations in
numeric order as the isolated ledger owner. Keep the roles detached from
logins until the corresponding service is configured. Allow no public table
access. To suspend execution, remove worker ingress/egress, terminate only
its connections and disable its login. Restore into a fresh database with
no worker login or provider connectivity. Verify ledger and audit history
and compare external state against the backup cutoff before authorizing
any restored work. For a schema rollback retain a fresh logical capture and
bring up the previous deployment against a separate verified database.

## Remaining implementation and acceptance

1. Implement the Authentik session gateway with organization grant lookup
   and bind Appsmith through a verified per-user session. Add explicit
   role intent and authorization policies, first-party checkpoint verification,
   inventory, resume/reconciliation, and revocation UI and APIs. Prove separate
   global operator, organization operator and non-administrative users
   through the actual API and Appsmith browser.
2. Bind the dedicated n8n worker to the ledger after implementing
   reconciliation-before-mutation and proof-carrying checkpoint completion.
   Exercise concurrent claims, ambiguous outcomes, credential rotation and
   organization-specific offboarding. Worker completion currently accepts a
   typed result from the trusted worker role. Live completion must be gated
   by provider reconciliation and independent runtime authority.
3. Verify the managed MailFlow API against the deployed candidate and add
   a supported credential broker. Keep the production OAuth source and
   shared Authentik flows untouched. Validate board roles and the separate
   synthetic employee enrollment end to end. PurelyMail's documented API
   lacks scope inputs and app-password listing. Google documents a manual
   Essentials invitation path.
4. Integrate OrgWorks with the reviewed #160/#175 backup manifests and
   orchestration when the dependency-group contract is settled. Test restored
   pending work, previously revoked access, protected encryption-key
   restoration and independent provider gating. The current dump/restore
   validates ledger data only.

## Pilot procedure to complete after native acceptance

Prepare a dry-run for the separately authorized existing-person pilot
`ray@dankmushrooms.net` using the reviewed Authentik principal UUID and
source subject. The current ledger requires an existing person to have an
explicit org grant before they can be selected. Review mailbox reservation,
initial access, Essentials admin invitation, user activation, source
association and managed MailFlow entitlement in order. Confirm the same
primary Authentik and MailFlow accounts remain accessible and personal
connections are preserved. Verify a second dry-run does not schedule duplicate
work. Exercise the separate new non-administrative synthetic employee before
authorization. Preview uses no credentials. Real provider mutations and
invitations remain gated on separate operator authorization and completion
of the dependencies above.

## Gateway and connected worker follow-up

Migrations 004 and 005 add the authenticated gateway's scoped request reads,
manual Essentials invitation acknowledgement, and plan snapshots with explicit
skipped steps. The gateway validates RS256 against a configured HTTPS JWKS
endpoint and verifies issuer, audience, timestamps and subject. The verified
issuer and subject resolve through the ledger identity table. Admin permissions
come from the database on each request. The gateway accepts bearer tokens
intended for a dedicated OrgWorks audience. Configure a short token lifetime
and keep the gateway private until the Authentik client and Appsmith per-user
token handoff are reviewed. Appsmith CE's shared REST datasource OAuth
credential cannot represent an individual operator.

Configure the WSGI factory
`orgworks_gateway:from_environment()` with `ORGWORKS_OIDC_ISSUER`,
`ORGWORKS_OIDC_AUDIENCE`, `ORGWORKS_OIDC_JWKS_URL` and
`ORGWORKS_GATEWAY_DSN` via the deployment's protected environment. Its
database login needs only `orgworks_gateway`, and a separate worker login
needs only `orgworks_worker`. Reserve synthetic provider privileges for
the ephemeral fixture login. An operator provisions the reviewed issuer
and subject bindings and organization grants. Do not copy email or group
claims into these mappings as authorization proof. Retain #177's source
mapping restrictions and coordinate Authentik person linking through the
approved immutable identity flow.

On Test3:

```sh
python3 -m venv /tmp/orgworks-178-venv
/tmp/orgworks-178-venv/bin/pip install -r integrations/orgworks/gateway/requirements.txt
ORGWORKS_PYTHON=/tmp/orgworks-178-venv/bin/python tests/orgworks/native-gateway-worker.sh
PYTHONPATH=integrations/orgworks/providers python3 -m unittest discover -s tests/orgworks -p 'test_*.py'
```

The integrated Test3 harness passed. It created a unique internal Docker
network, dedicated PostgreSQL and n8n containers, and synthetic logins.
The Flask WSGI test client used real SQL grants and verified signed JWTs.
Only signing-key retrieval was mocked. Tested unauthenticated requests,
wrong issuer/audience, expired and invalid signatures, unknown and
non-administrative subjects, a forged admin claim, client identity
injection, and an administrator limited to Dank Mushrooms. The n8n parent
workflow leased PostgreSQL work, invoked its mailbox sub-workflow, and
recorded sanitized receipts. After an injected lost response it reconciled
the previously created synthetic mailbox. A scoped administrator attested
the Essentials invitation, then n8n advanced to user activation without
repeating mailbox creation. The harness injects a synthetic mailbox-access
proof before the invitation checkpoint. It verifies skipped steps and
partial completion for both profiles. No live Authentik login, Appsmith
gateway action or real provider call is implied by these results.

The recovery test restores PostgreSQL state into a fresh database with
CONNECT revoked before loading the dump. It strips service schema grants
and checks preserved entitlements, synthetic mailbox references, and
pending user actions. In a real recovery environment also keep provider
network access and credentials detached, compare revocations that occurred
after the backup cutoff, and reconcile pending work before restoring
execution authority. The shared backup manifest and proof of restoring
Appsmith and n8n configuration as a package remain pending.

The Authentik membership adapter implements read-before-write, named group
bindings and verification for the documented scoped group membership
operations. Unit tests cover replay, lost response, scoped removal and
superuser-group denial. It currently awaits approved group and subject
bindings and isolated API acceptance. Grant only object-specific view and
add/remove permissions and view of managed user objects. Keep group parents
reviewed and leave superuser permissions unassigned. Provider offboarding
still requires application session invalidation, verified external
revocation and organization entitlement lifecycle integration.

The published PurelyMail credential contract remains a manual credential
scope checkpoint. The invitation acknowledgement API accepts only
Essentials collaboration attestation. It cannot acknowledge credential
scope, user activation, or provider consent.

MailFlow fork PR #2 at `9057b3d` has reusable personal mailbox validation,
but its managed entitlement design remains a proposal. The separate
multi-Google OAuth branch is at `35b021c`. The OrgWorks adapter still needs
a supported automation-authenticated API for attach, read/reconcile,
rotate and revoke by entitlement UUID, with immutable principal binding,
secret transfer outside workflow state, audited outcomes and independent
personal connections. Keep synthetic mailbox receipts separate from
MailFlow attachment and consent.

## Native Authentik follow-up

A fresh, internal-only Authentik 2026.8.7 environment verified the membership
adapter using the actual group API. It added distinct synthetic membership
and application-role groups for an existing user record, reconciled a
repeated assignment, and removed only the Dank groups. The Rooted Psyche and
personal memberships and the existing Authentik account survived. The test
uses its disposable bootstrap administrator. Scoped service-account
permissions and source-linked account provisioning still need acceptance.

Chromium completed the normal local Authentik login and explicit OAuth
consent with PKCE, state and nonce. The gateway verified the resulting
access token using Authentik's actual JWKS endpoint and the PostgreSQL
issuer/subject mapping. The browser-issued principal could preview Dank
Mushrooms and received a denial for Rooted Psyche. This checks the Authentik
login and API authorization path. The Appsmith page and n8n ledger worker
have separate native checks. Appsmith does not yet initiate this flow or
supply a verified user session to the gateway.

Reproduction on Test3 reuses the native Chromium and Playwright setup:

```sh
ORGWORKS_PYTHON=/tmp/orgworks-178-venv/bin/python \
  ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-authentik.sh
```

The test pins the disposable Authentik HTTPS certificate inside its private
network namespace. The default certificate lacks a loopback IP hostname.
Only the fixture uses that pinned local certificate without hostname
matching. The regular gateway verifies HTTPS through the system trust
store. The browser test validates OAuth state, checks the ID token nonce,
and verifies the Authentik signatures and issuer/audience before binding a
synthetic subject. The fixture directory is private and removed with the
disposable containers and network after the run.

## Appsmith browser identity and v1.6.0 coordination

RootedOps v1.6.0 was published on 2026-12-03 at `c07e954` after #182.
The OrgWorks development branch merged that main commit. The release tag
points to main, outside the OrgWorks development commits. The MailFlow
fork still advertises multi-Google OAuth PR #1 at `35b021c` and managed
provisioning PR #2 at `9057b3d`. The managed-entitlement API contract
remains unchanged.

See [browser identity and recovery](ORGWORKS-BROWSER-IDENTITY.md) for the
Appsmith CE URL panel, independent per-user Authentik session, deployment
content-security policy, and encrypted sidecar integration. The baseline
unbound export remains safe to import. Deploy the configured private
panel on a sibling HTTPS hostname to preserve host-only cookie isolation.

Migrations add explicit credential plans with exclusive outstanding
operations and ambiguous state. The gateway handles scoped planning and
offboarding. Broker UUIDs identify secrets held outside the ledger. Worker
and gateway logins cannot attest provider proof. Rotation confirmation
must attest the usable replacement and revocation of the previous
credential. Offboarding revokes the organization membership, grant and
ledger entitlements and queues scoped provider revocations. The synthetic
mailbox adapter marks only its matching resource revoked and leaves a
tombstone. Production Authentik group reconciliation remains a separate
supported adapter. A live credential broker, provider proof, scoped
service credentials and application session invalidation remain
deployment and acceptance work.

The native PostgreSQL suite exercises ambiguity, rotation, revocation,
scope preservation and a fresh restore of revoked state with service
access suspended. The encrypted sidecar has a shared recovery inventory
test and an age round-trip with synthetic package contents. Full shared
stack backup and restore with an installed OrgWorks deployment is pending.
The shared restorer does not unpack or run the sidecar.

### Browser-to-worker reproduction

```sh
ORGWORKS_PYTHON=/tmp/orgworks-178-venv/bin/python \
  ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-browser-worker.sh
PYTHONPATH=integrations/orgworks/gateway /tmp/orgworks-178-venv/bin/python \
  tests/orgworks/browser_session_regression.py
python3 -m unittest discover -s tests -p 'test_recovery_bundle.py'
make release-check
```

The native harness creates a fresh internal network and disposable Appsmith,
Authentik, PostgreSQL and n8n services. Private mount and network namespaces
resolve the synthetic Appsmith and panel sibling hostnames without changing
Test3's host configuration. The test imports and publishes the private
Appsmith export, runs separate Authentik sessions, submits and approves both
profiles from the panel, and runs the actual n8n worker. A synthetic fixture
attests mailbox access before the Dank Essentials invitation checkpoint.
The approved browser actor acknowledges the invitation. Repeated worker
runs leave exactly one synthetic mailbox for each approved request.

Acceptance checks include anonymous and unauthorized access, restricted and
global admins, cross-organization denial, forged actor and proxy headers,
cross-origin CSRF rejection, separate browser sessions, panel logout and
cookie replay denial, cookie isolation from the Appsmith origin, and
approval and checkpoint actor attribution in PostgreSQL. The session
regression test also covers expiry and OAuth state replay. Provider token
contents and credentials are excluded from the browser fixture's evidence.
Live provider acceptance and a supported MailFlow managed entitlement
attachment remain separate gates.

The full sibling-host Test3 run exited successfully for both organizations.
The local native PostgreSQL lifecycle and revoked-state restore suite, the
three browser-session regression tests, all 50 shared recovery-bundle
tests, and `make release-check` passed. A disposable age identity sealed
and recovered synthetic configuration and app artifacts, and the ciphertext
did not contain the configuration canary as plaintext. This round-trip
checks encryption and packaging. Native service rehydration from the
encrypted shared sidecar remains a separate acceptance step.

The native encrypted package harness uses an actual revoked-state dump,
the dedicated n8n state and encryption key, and the portable OrgWorks
Appsmith artifact. It rehydrates PostgreSQL with execution authority
detached, verifies the revoked membership/entitlement path through its
tombstone and receipt, decrypts only a synthetic canary in the isolated
restored n8n instance, and runs the recovered offline fixture. It then
imports the recovered unbound Appsmith artifact into a disposable
network-disabled instance. Shared whole-stack recovery orchestration
continues to carry the sidecar as inert ciphertext.

```sh
ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-recovery-package.sh
```

The package test requires age and age-keygen. The restored unbound Appsmith
controls stay disabled until a deployment-specific panel is configured and
its authorization and provider isolation are reviewed.

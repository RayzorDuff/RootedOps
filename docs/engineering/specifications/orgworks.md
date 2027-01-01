# OrgWorks provisioning specification

OrgWorks is a separate Appsmith app and RootedOps integration. The first page
covers Email and Authentication Provisioning. HR and payroll modules have no
runtime dependency. Follow SignatureGate's Git artifact conventions or the
MushroomProcess portable export convention. Review generated exports for
credential bindings before committing them.

Use a dedicated provisioning n8n instance. Community edition lacks projects
and shared credentials. Shared RootedOps n8n also allows node access to
environment variables. Treat anyone with provisioning workflow edit access as
privileged. Restrict instance administration to platform operators, use an
independent encryption key and database role, omit shell and Docker access and
disable execution data persistence. Keep external provider credentials behind
narrow broker interfaces when their scope exceeds a workflow's authority. The
separate instance adds a small service, database and key to operate and recover.

The [browser identity decision](../decisions/orgworks-browser-identity.md)
defines the sibling-origin panel and server-side grants. Membership,
authentication and application entitlement are separate. Future modules
[#184](https://github.com/RayzorDuff/RootedOps/issues/184),
[#185](https://github.com/RayzorDuff/RootedOps/issues/185) and
[#186](https://github.com/RayzorDuff/RootedOps/issues/186) are outside this contract.

## Provider dependencies

| Capability | Dank Mushrooms | Rooted Psyche |
| --- | --- | --- |
| Mailbox | PurelyMail | Google Workspace for Nonprofits |
| Initial access | PurelyMail webmail before Google activation | Google Workspace account activation |
| Collaboration | Essentials Starter team admin invitation then user acceptance | Workspace account |
| Identity | Approved immutable Google subject via Authentik | Approved immutable Google subject via Authentik |
| MailFlow | Managed IMAP/SMTP after mailbox and identity | Individual Gmail OAuth after mailbox and identity |
| Contacts | Optional independent Google consent after identity | Optional independent Google consent after identity |
| App roles | Explicit org/application grant after identity | Explicit grant, with board authorization separately reviewed |

Google documents the [team dashboard invitation and cancellation path](https://support.google.com/a/users/answer/9939676?hl=en).
Keep an administrator checkpoint until a supported Essentials Starter API is
verified. Membership removal does not imply deletion of the Google identity.
PurelyMail documents [per-protocol app passwords and independent revocation](https://support.purelymail.com/support/solutions/articles/159000412945).
The [official OpenAPI specification](https://news.purelymail.com/api/index.html)
uses the account-level `Purelymail-Api-Token` header. `createUser` takes
`userName`, `domainName`, and `password`; explicitly set
`sendWelcomeEmail: false` for a separately approved creation. `listUser`
returns mailbox addresses (documented cap 1,000), so it cannot by itself
prove a mailbox belongs to a specific request. `createAppPassword` takes
`userHandle` and an optional `name`, and returns `result.appPassword`.
`deleteAppPassword` requires the full mailbox address in `userName` and the
original `appPassword`. The published creation schema exposes no scope
parameter and the spec exposes no app-password listing endpoint. Treat
scope enforcement and lost-secret reconciliation as manual administrator
checkpoints until a supported API is verified. Never retry credential
creation blindly. Store revocation material only in an approved secret
broker, referenced by a non-secret identifier. Native clients should
receive independent IMAP/SMTP credentials where approved and use only their
needed scopes. Webmail requires the mailbox's own login. For first access use
an approved out-of-band one-time handoff to the verified user, then require
rotation and MFA as supported. Review this handoff before live use. Admins
record completion only. Codes and passwords never enter OrgWorks.

## Lifecycle contract

A dry-run derives a plan from the versioned profile and proposed services.
Approval binds the actor and exact stored plan with a request UUID. The
organization and normalized email reserve the mailbox. Immutable subjects
require verified provider assertions and explicit linking. The execution
contract uses the request and step UUID/name, a lease token and a typed result.
Provider workflows receive only required input and return a typed status and
internal reference. A credential broker transfers secrets directly to a
supported destination. Retries reconcile by stable operation identifier
before mutation. An ambiguous outcome requires an authoritative lookup or
intervention. Optional steps cannot block independent progress. Checkpoint
completion requires dedicated verification and must not be inferred from a
client-supplied status.

MailFlow must support authenticated idempotent attach/reconcile, replace and
detach by organization entitlement and immutable principal, with secret
transfer outside n8n execution records. Gmail and Contacts require separate
user consent as appropriate. Leave personal connections and the primary
MailFlow account intact. Existing director provisioning remains separate
until tests demonstrate exact role parity. Offboarding revokes organization
app roles and sessions, independent sharing and managed credentials before
closing the membership. Account retention is provider- and policy-specific.

## Threat model and recovery

- A compromised administrator is constrained by explicit organization scope,
  provider capabilities, approval records and audit. Board grants need an
  explicit policy and review.
- A compromised workflow editor can change orchestration and call allowed
  services. Separate editors and credentials from shared n8n, narrowly allow
  network destinations and require brokers to validate approved operations.
- Credential compromise is bounded by organization, provider and protocol
  scope where supported. Never store raw provider results in receipts.
  Disable execution data and pinning for sensitive flows.
- Email is a mailbox address, never an identity proof. Keep immutable
  issuer/subject mappings. Missing verified metadata under #177 is handled
  through supported verified evidence, with shared Authentik flows unchanged.
- Serialize competing operations at the ledger. Expired leases fence late
  writes but cannot cancel a provider mutation. Reconcile before retry.
- Restore only into a network-restricted target, with execution authority
  disabled independently of the database. Review pending requests, external
  operations and revocations since the backup before re-enabling. Restore an
  application dependency group including ledger, n8n metadata and protected
  key references. Rebuild the Appsmith app from versioned artifacts, and
  restore approved bindings separately. Stop only OrgWorks writers when
  creating a consistent capture. Validate rollback in an isolated database.

## Credential broker and destination API

A dedicated broker login is mapped to exactly one organization. Its SQL role
calls only the broker functions. The gateway and n8n worker retain their
existing narrower grants. The broker's private configuration refers to
separate database authentication and destination OAuth or service tokens.
Provider administration uses separate credentials. For example the
PurelyMail account token and an individual app password are different
secrets, and the service token for Authentik should have only the approved
group-object permissions.

The broker accepts an explicit operation UUID and a private operator import.
The import asserts the action-specific preconditions. For replacement or
revocation, verify the previous provider credential was revoked before
setting the attestation. For issuance, verify the scoped credential in the
provider console before importing it. The broker implements direct
credential delivery; it has no automatic password-creation operation.

The destination contract is `GET /v1/credential-operations/{operation}`
and `PUT /v1/credential-operations/{operation}`, authenticated with a
destination-scoped bearer token over verified TLS. The mutation binds the
operation to the organization, request, mailbox, action and prior reference.
The destination receives the credential in the TLS request body. It returns
only the operation identifier and a typed state. A confirmed receipt must
also carry the request, organization and action. The destination must
apply an operation at most once, persist its proof atomically with the
change, and revoke or replace only that managed entitlement. Its receipt
must never contain the secret. The current HTTPS simulator implements this
contract for acceptance. This contract is not a claim about MailFlow's
available API.

Before delivery the broker commits an ambiguous-state fence in PostgreSQL.
A crash or lost response leaves only read-only reconciliation by stable
operation UUID. A missing receipt after the fence remains ambiguous for an
operator to resolve. Ordinary worker credentials cannot attest completion.
Broker confirmation records only a typed outcome and the opaque operation
reference. HTTPS failures and malformed provider responses produce
sanitized outcomes without raw response bodies.

The PurelyMail adapter lists mailboxes and revokes a known original
application password. A listing entry is not identity evidence. Truncated
results or uncertain delete responses require manual reconciliation. There
is no automated password issuance. Google Workspace account reads require an approved immutable user ID, expected
primary address and configured tenant customer ID. Use the Directory
`admin.directory.user.readonly` scope for account reconciliation. Group
reconciliation uses the immutable group and member IDs to read and remove an approved
`MEMBER` association. It checks the exact organizational group and
preserves the account plus unrelated groups. Grant only
`admin.directory.group.readonly` and `admin.directory.group.member`
as needed for these operations. Workspace mailbox creation, any verified
identity/entitlement binding and external revocation need live provider
acceptance. Google Essentials Starter invitations remain a team-dashboard
administrator action. The account holder completes activation and consent.
The Authentik group adapter remains scoped to confirmed group and user
bindings.

See the [Google Directory groups API](https://developers.google.com/workspace/admin/directory/reference/rest/v1/groups)
and [group members API](https://developers.google.com/workspace/admin/directory/reference/rest/v1/members)
for provider authorization requirements. [MailFlow #144](https://github.com/RayzorDuff/RootedOps/issues/144)
and [managed mailbox PR #2](https://github.com/RayzorDuff/MailFlow/pull/2)
track the isolated integration and reviewed deployment. MailFlow PR #2 provides browser administrator operations and reusable server-side operations. Its internal attachment hook runs only after normal admission and MFA. The separately reviewed MailFlow PR #3 implements the machine interface described below.

## MailFlow machine interface

MailFlow's fork PR #3 implements the v1 administrative machine contract
used by the optional private broker transport. Its published [API
reference](https://github.com/RayzorDuff/mailflow/blob/eed0af83bf660966f3a899bcd3cba05acb982fce/docs/admin-machine-provisioning.md)
is authoritative for authentication, exact operations, response fields
and idempotency. This is an isolated integration and is not permission
to provision actual provider accounts.

The broker uses the ledger's operation UUID as the machine idempotency
key. A scoped MailFlow bearer and private operator binding establish
delivery authority. Assignment IDs are checked against the request
mailbox before any rotate or revoke, and the current server reference
is checked before confirmation. A successful pending assignment is a
credential delivery receipt and still requires normal MailFlow
authentication before attachment. Identity and organization checkpoints
remain independent. The design considerations below record the prior
proposal and inform future automation review.

### Machine interface design considerations

Use a separate machine identity registry and administrative credential
audience. Evaluate short-lived opaque tokens backed by server-side hashed
storage and immediate revocation. Define independent permission scopes for
create, read, credential replacement, retry and revoke. Enforce mailbox and
principal ownership at the server boundary. Interactive sessions and
personal tokens are ineligible for this interface.

The proposed versioned contract has assignment creation, assignment or
receipt lookup, credential replacement, retry and revocation operations.
A create request targets exactly one existing user ID, invitation ID or
configured OIDC provider ID plus exact issuer and subject. Already linked
users require affirmative reconciliation of stored immutable identities.
Email matches are insufficient. Invitation and federation targets remain
pending until existing admission and MFA complete. Keep operator approvals
and provider account creation in OrgWorks.

Bind idempotency to machine principal, operation, authorization scope and
canonical request. Exact repeats return the same sanitized receipt. Reject
changed intent and rate-limit operations per principal. Credential
replacement must be a generation-fenced operation with secrets delivered
by the broker over TLS. Keep secrets out of audit and receipts. Publish
state, assignment ID, operation receipt and credential generation only.
Before replay after an ambiguous response, reconcile the stable operation.
Revocation fences pending attachment, removes local managed access and
disconnects the account without modifying other mailboxes or provider mail.

Test stolen or revoked tokens, mistaken issuer or subject, cross-scope
operations, user consent and MFA, concurrent replacement and revocation,
stale caches and sessions, sanitized audit attribution and restoration.
Restored credentials should fail closed until reauthorized. Reconcile
post-cutoff revocations before resuming any operation.

Keep the machine API in an independent MailFlow topic based on reviewed
managed-mailbox server operations. New authorization scopes and runtime changes require separate review. OrgWorks currently records a
manual administrator checkpoint after identity prerequisites and does not
record an entitlement from that checkpoint. The HTTPS broker simulator
remains available for isolated testing.

### MailFlow credential issuance checkpoint

The supported MailFlow v1 assignment API accepts existing, explicitly scoped
machine credentials. Issuance, replacement and recipient grant administration
belong to the separate interactive MailFlow administrator interface. The
broker uses its imported grant for assignment creation, status, rotation and
revocation under the approved organization binding. Keep credential issuance
at the existing administrator checkpoint and continue other eligible work.

A provider-side enhancement would be needed only to automate this checkpoint.
Review that capability with MailFlow independently of OrgWorks. It would
require an administrator-authorized issuance or grant-management interface
with a separate principal and explicit ceilings for provider, recipient or
assignment, permitted operations and expiry. Include revocation, auditable
administrator attribution, safe repeated requests and one-time secret
delivery to the private broker. Existing assignment credentials retain their
current scope. Production rollout does not depend on adding this interface
if interactive issuance remains acceptable.

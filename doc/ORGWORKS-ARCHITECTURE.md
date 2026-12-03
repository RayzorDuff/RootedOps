# OrgWorks architecture decision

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

Appsmith calls an authorization gateway with a verifiable per-user Authentik
session. Validate issuer, audience, expiration, subject and organization grant
on each operation. Appsmith CE local login or an authenticated reverse proxy
can gate the app, but the gateway still has to verify the individual actor.
Prototype token propagation before approving deployment. Do not use a common
Appsmith datasource credential as proof of an individual actor. Resolve
explicit organization and role grants server-side. Separate authentication,
membership and application entitlement.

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

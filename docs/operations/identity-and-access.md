# Identity and access

Authentication, application permission and mailbox access are separate decisions. Keep a protected independent administrator available while introducing SSO. Do not infer membership, board roles or mailbox entitlement from an email domain alone.

## Install and administer identity

Configure unique `ROOTEDOPS_AUTHENTIK_DB_PASSWORD` and `ROOTEDOPS_AUTHENTIK_SECRET_KEY`, the chosen image and proxy/TLS endpoint. Start the explicit identity services using the installation's normal Compose prefix/override:

```bash
"${core[@]}" --profile identity up -d authentik-postgres authentik-server authentik-worker
```

Complete initial administration at `/if/flow/initial-setup/` on the configured HTTPS endpoint, retaining the trailing slash. Protect the local recovery account and configure MFA/recovery before relying on it for other applications. RootedOps does not mount the Docker socket into the worker; outpost provisioning is not automatic.

Configure provider/source callbacks from the installed UI, use minimum identity scopes and restrict admission to approved identities/groups. Link an existing local account through its supported authenticated linking process before switching login. Verify that account identity and existing data remain the same. An OIDC issuer migration is not a simple hostname redirect.

## Grant and revoke application access

Use explicit organization/application groups and least-privilege roles. Test authorized access, denied access and recovery. Revocation must affect existing sessions and direct resources as well as future login; test each application's actual renewal/revocation mechanism. Preserve unrelated identity connections and audit history.

Board file delivery additionally requires curated roots, file/path guards and independently managed external sharing. Removing a menu item or changing a WordPress role alone is not comprehensive offboarding.

## MailFlow and mailbox access

Start MailFlow's mail profile only after configuring its database, session/encryption keys and HTTPS URL. Complete the installed version's initial administration through private access. Keep its emergency/local login until SSO is verified. Linking SSO must return to the intended existing user, not create an accidental duplicate.

A logged-in MailFlow user still needs separately authorized Gmail OAuth or IMAP/SMTP credentials. An organizational mailbox entitlement and a personal connection have different ownership/offboarding rules. Invitation-driven managed provisioning and custom multi-client work remain separately reviewed development; this guide does not assume those interfaces exist.

See [identity contracts](../engineering/specifications/identity.md). Source-specific historical policies are retained as engineering context and must be checked against the current installed version before reuse.

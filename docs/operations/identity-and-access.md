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

**Remove a director.** Do all four steps; no single one is enough:

1. Remove the person from the board group in authentik. Open browsers lose access at their next renewal, within five minutes.
2. In WordPress, remove the board director role and end all of that user's sessions. This takes effect at once. Keep the account, its managed marker and its approved identity link.
3. End Google Drive sharing and any other document sharing separately.
4. Open a saved document address in the person's former session, or a test account treated the same way, and confirm that it is refused.

While board sign-in is enabled, visitors without board access do not find board pages in search, feeds, sitemaps, page lists or the REST API, and see "Board Portal" instead of their titles. The Editor role alone gives no access to board pages: editors cannot list, open, edit or delete them, in the site or the dashboard, and keep their rights over other pages. XML-RPC's `wp.getPageList` is turned off on the board site because it reads the page table directly. People without board access are given hidden pages below the board only as numbered addresses. Board access comes from the board role (current, for a managed director) or a local administrator. If a director reports that the board is missing, have them sign in again through RootedOps Identity: a password sign-in does not open the board for a managed director.

## ERPNext integration identities

Every ERPNext user that a RootedOps integration authenticates as is created, checked and recovered with `scripts/provision_erpnext_integration_user.py` and a reviewed profile in `config/erpnext-integration-identities/`. Do not create integration users, roles, permissions or API keys by hand. A profile names the user pattern and user type, a dedicated role, the exact permission rows that role receives (Export is always off), roles the user must not hold, the permissions that must be allowed and denied, and the private `.env` key that stores the `token <api_key>:<api_secret>` value.

| Profile | Used by | `.env` key |
| --- | --- | --- |
| `catalog-metadata` | Catalog Item Group refresh (read Item Group only, Website User) | `COMMERCE_CATALOG_ERP_READ_AUTHORIZATION` |
| `catalog-requests` | Catalog request processing (reviewed creation, linking and publication checks) | `COMMERCE_CATALOG_ERP_AUTHORIZATION` |
| `order-worker` | Order admission, routine invoices and shipment acknowledgment | `COMMERCE_ORDER_ERP_AUTHORIZATION` |

The `catalog-requests` user is a Website User that holds only its own role, without desk access. The role creates and reads Item and Item Price, reads Price List, and creates, reads and writes Commerce External Receipt, Commercial Product Content and Commerce Channel Mapping. It never writes or deletes an existing Item or price, and it never submits, cancels or exports. Earlier installations also gave this user Sales Manager. The profile lists that role under `retired_roles`: `verify` reports it, and `reconcile` removes it without touching any other role or permission. Sales Manager is also refused if anything assigns it again, along with the other broad roles listed under `forbidden_roles`.

The `order-worker` user is also a Website User with only its own role. It creates and submits Sales Orders, Sales Invoices and Payment Entries; ERPNext requires write permission to submit. It cannot cancel, amend, delete or export anything, and it cannot read journals or change items, prices or customers. It also posts the recorded receipts of cash orders, to the approved cash account only; postage accounting does not accept this role. When its key is set, it replaces the shared `ERP_AUTHORIZATION` for the `worker` and `gift-worker` projections only. Install the `rootedops_commerce` version that recognizes the role before removing the earlier Sales Manager or Accounts Manager role; until then orders stop with a permission error.

**Check and repair the order worker.** After an ERPNext upgrade, a restore or a change to the profile, `commerce_release.py verify` shows under `erp_order_identity` whether the worker's own key can still post a paid order. If it reports `attention`, or a cash receipt shows `erp:permission:...`:

```bash
id_args=(--profile order-worker --user "$ORDER_WORKER_USER" --site "$ERP_SITE" --docker-container erpnext-backend --dotenv "$PWD/.env")
sudo python3 scripts/provision_erpnext_integration_user.py plan "${id_args[@]}"        # lists every difference; changes nothing
sudo python3 scripts/provision_erpnext_integration_user.py reconcile "${id_args[@]}"   # restores missing rows of this role only
sudo python3 scripts/provision_erpnext_integration_user.py verify "${id_args[@]}"
```

`reconcile` keeps the user and its key. Receipts that were refused then [post by themselves](commerce.md#when-a-cash-receipt-is-not-posted). Do not add a broader role to make a posting work.

A new integration needs a new reviewed profile with a rationale for each permission. Run the tool from the RootedOps checkout as root, so it can run Frappe as the bench user and keep the `.env` owner. It runs Frappe in the bench `sites` directory and sends secrets only on standard input. It never prints a secret, puts one in a command line or writes one to a receipt.

Set the bench and identity once:

```bash
id_args=(--profile catalog-metadata --user "catalog-metadata@$ERP_DOMAIN" --site "$ERP_SITE"
         --bench-user frappe --bench-root /home/frappe/frappe-bench --dotenv "$PWD/.env")
# Containerized bench: replace the two --bench-* options with --docker-container "$ERP_CONTAINER".
```

1. **Plan.** `sudo python3 scripts/provision_erpnext_integration_user.py plan "${id_args[@]}"` changes nothing. It reports the Frappe and ERPNext versions, the user, its effective (inherited) roles, the role's permission rows, whether an API key exists, whether the `.env` key is set (never its value) and every difference from the profile.
2. **Provision.** `sudo python3 scripts/provision_erpnext_integration_user.py provision "${id_args[@]}" --receipt-dir "$HOME/identity-receipts"` creates only what is missing. It adds the role's permission rows through Frappe's permission API, so standard and custom rows of every other role stay exactly as they were. Anything else rolls the whole change back. The user is created without a password or welcome email. A new key is written first to a private pending file next to `.env`, then stored in ERPNext, then placed in `.env` (the only line that changes), then the pending file is removed. An existing identity whose key already matches `.env` is reused unchanged; it is never recreated or given a new key. Keep the receipt; it lists the rows that were added.
3. **Verify.** `sudo python3 scripts/provision_erpnext_integration_user.py verify "${id_args[@]}" --origin "https://$ERP_DOMAIN"` checks effective roles, each allowed and denied permission, and that the `.env` value matches ERPNext. With `--origin` it also calls the profile's allowed and denied URLs over HTTPS with the same client the commerce integrations use. An allowed URL must answer 200 and a denied one must be refused by ERPNext itself (`frappe_denied`). `edge_denied` means a proxy or CDN in front of ERPNext refused the request before ERPNext saw it; `authentication_failed` means ERPNext rejected the key. Add `--ca-file` when the site uses a private certificate authority.

**Existing identities.** A user created earlier keeps its account and key. If its key is stored under another name, copy that value to the profile's `.env` key first; `provision` refuses to issue a second key. `plan` and `verify` list roles the profile does not name as `unreviewed_roles`, for example a role created earlier under another name. They are never removed on a guess. After reviewing what the role grants, name it: `reconcile "${id_args[@]}" --retire-role "Earlier role name"`. This removes it from this user only; the role and its permissions stay. The role you name cannot be one the profile assigns or forbids.

**Interrupted runs.** If a run stops partway, `verify` reports `pending_credential` and `reconcile` finishes it: a key that ERPNext already stored is copied into `.env`, and a first key that ERPNext never stored is stored. `reconcile` also restores missing or changed permission rows and role assignments. It never issues a replacement key.

**Mismatched keys and rotation.** When the `.env` value does not match ERPNext, `provision`, `verify` and `reconcile` exit with status 3 and `credential_mismatch` and print the rotation command; they change nothing. Rotate only when an administrator decides to, for example after exposure:

```bash
sudo python3 scripts/provision_erpnext_integration_user.py rotate "${id_args[@]}" \
  --confirm-rotate "catalog-metadata@$ERP_DOMAIN"
```

Rotation changes the projected environment of every endpoint using that key, so project and authorize those endpoints again as described in [Commerce integrations](commerce.md#install-and-enable-administrator-once-per-host). If a rotation was interrupted before ERPNext stored the new key, the old key keeps working: run the same `rotate` command again, or discard the unused key with `reconcile --discard-pending`.

**Rollback.** `rollback --receipt <file> --confirm-rollback <user>` removes only the permission rows that receipt recorded as added. The user, its roles, its key and every other role's permissions stay.

**After a restore.** Restored integration identities are verified, not provisioned: run `verify --after-restore` (without `--origin`, or with the isolated environment's own origin). It only reads. It never creates users, rotates keys or writes authorization markers, and it reports any `/run/rootedops/*-authorized` marker as a finding. Integrations stay unauthorized until an administrator authorizes each one again after reviewing its configuration. If the restored `.env` and ERPNext disagree, keep the integration disabled and decide deliberately whether to rotate in that environment.

## MailFlow and mailbox access

Start MailFlow's mail profile only after configuring its database, session/encryption keys and HTTPS URL. Complete the installed version's initial administration through private access. Keep its emergency/local login until SSO is verified. Linking SSO must return to the intended existing user, not create an accidental duplicate.

A logged-in MailFlow user still needs separately authorized Gmail OAuth or IMAP/SMTP credentials. An organizational mailbox entitlement and a personal connection have different ownership/offboarding rules. Invitation-driven managed provisioning and custom multi-client work remain separately reviewed development; this guide does not assume those interfaces exist.

See [identity contracts](../engineering/specifications/identity.md). Source-specific historical policies are retained as engineering context and must be checked against the current installed version before reuse.

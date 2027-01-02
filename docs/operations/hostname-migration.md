# Hostname migration

`dankmushrooms.net` replaces `danks.store` for Dank Mushrooms services; `rootedpsyche.org` stays the Rooted Psyche domain. Services move one at a time, usually together with other work on them. Each move needs operator approval for its DNS, certificate and configuration changes.

Use `dankmushrooms.net` for every new name, including tests. CI rejects a `danks.store` name that is not in the [inventory](../../config/hostnames/danks.store.json).

## See what remains

```bash
python3 scripts/legacy_hostnames.py report --dns
```

This lists each old name, its replacement, what its move needs and where this repository uses it. Replacement names are proposals until the service moves. A name being in DNS does not show that anything still uses it.

On the host, list the names in private and installed files. The output has file, line and setting name, never the value:

```bash
sudo python3 scripts/legacy_hostnames.py installed .env /etc/nginx/sites-enabled /etc/nginx/snippets /etc/rootedops
```

Some places need their own screens or exports: WordPress and WooCommerce addresses, n8n credentials and webhooks, Appsmith datasources, Authentik providers, ERPNext settings, the DNS provider, and the certificate list.

## What stays

- **Product labels:** `qr.danks.store` is printed on packages. Keep its DNS record, certificate and redirect permanently.
- **Identifiers:** `danks.store` and `shop-test.danks.store` are also site keys in stored orders, and `erp.danks.store` is the ERPNext site directory that recovery expects. Change addresses, never these keys.
- **Records:** archives, acceptance evidence and release notes keep the names that were true at the time.
- **Mail:** `sales@danks.net` is a separate decision. A hostname move does not change mail addresses or DNS mail records.

## Move one service

1. Run both commands above and note every use. Confirm a recent verified backup.
2. Make the code accept the old and the new address, with tests, and release that first. ERPNext needs this most: many commerce checks accept only `https://erp.danks.store`.
3. With approval, create the DNS record and certificate for the new name. Serve both names from the same service.
4. Change the service's own public address, then its clients one by one. Test each: sign-in and sign-out, callbacks, webhooks, links in email, API clients, and certificate renewal.
5. Redirect browser pages from the old name. Do not redirect APIs, webhooks or sign-in endpoints: many clients drop the request body or credentials, or refuse. Keep serving those on the old name.
6. Watch the old name's access log for at least one full billing, payroll and backup cycle. Move whatever still appears.
7. Retire the old name only after that review and separate approval. Update the inventory in the same change.

**Go back:** until step 7 the old name still works. Restore the previous public address and client settings; leave the new DNS record in place.

## Sign-in (Authentik)

Move this last and alone. The issuer address is part of every token, so a redirect does not work.

- Before the change, confirm that each client identifies users by a subject that does not depend on the address. Record a few subjects and compare them afterwards.
- Change issuer, authorization, token, user information and key addresses together for each client. The WordPress bridge has them fixed in `wordpress/mu-plugins/rootedops-wordpress-authentik.php`, so it needs a release.
- Everyone signs in again. Keep an administrator sign-in for each application that does not depend on Authentik.
- Rolling back means restoring the old issuer for every client already changed.

See [identity and access](identity-and-access.md) and the [identity contract](../engineering/specifications/identity.md).

## Storefront

`danks.store` already redirects to `dankmushrooms.net`. Keep the redirect while Google, Meta or Ecwid still link to it ([channel migration](google-meta-commerce-migration.md), [Ecwid retirement](ecwid-retirement-readiness.md)), and while its access log shows customers arriving.

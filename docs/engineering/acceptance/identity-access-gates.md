# Identity and access acceptance

What isolated tests establish for WordPress and Appsmith access, and what still needs an operator, an identity provider or private data. Tests use synthetic identities and documents. None of this is production acceptance.

## Rooted Psyche board sessions

`tests/test_wordpress_board_sessions.php` runs the real bridge and board library on WordPress stand-ins, one PHP process per request. `test_wordpress_authentik_pilot.php` starts it.

| Assertion | Result |
| --- | --- |
| The same cookie after group removal, a changed or unverified email, another subject, or a provider outage: page and every document handler refused, including when a copied document address is opened first | Established with stand-ins |
| Renewal and restored access in the same browser, with the rotated refresh token kept | Established with stand-ins |
| A password session of a managed director has no board access and does not disturb an approved session | Established with stand-ins |
| Logout or offboarding while a renewal waits for the provider stays in force; a sign-in elsewhere at that moment is kept | Established with stand-ins; failed before this record |
| Customers, members, staff and anonymous visitors: documents refused; board pages absent from search, feeds, sitemaps, page lists, REST, embeds and redirects, and their titles masked | Established with stand-ins |
| The Editor role alone: no listing, title, REST read, or edit, delete, publish, meta and revision capability on board pages, in the site or the dashboard; other pages unchanged; an editor who is also a director has access | Established with stand-ins |
| The bridge changes nothing on another site, such as the store | Established with stand-ins |
| The installed OpenID Connect and Members plugins, a real database, parallel requests and cache headers | Established natively; see below |

`tests/wordpress_identity/` repeats these on a real, disposable WordPress (6.8.3, the installed version in Compose, and 7.2) with MariaDB, the published OpenID Connect 3.13.0 and Members 3.3.8 plugins and a synthetic provider. It includes the Editor role through the dashboard, REST, XML-RPC and the classic link search. [Run at `3c9e1e42`](https://github.com/RayzorDuff/RootedOps/actions/runs/53243676969): 23 tests on the board site and 1 on another site pass on both versions. The first run found that a hidden page opened by number printed its address in canonical and embed links; that is fixed. It does not cover a real authentik, a proxy or page cache, or Google Drive sharing.

Known behavior: the board role belongs to the account, not the browser. When one browser's renewal is refused, the director's other browsers lose access until their own next renewal, at most five minutes later.

## Open gates

**Identity provider (operator).** On an isolated authentik and WordPress with test accounts:

- repeat the denied renewal and copied-address checks with the same cookie, for each document handler;
- check overlapping `groups` claims, the source-specific verified-email policy, and recovery sign-in while the provider is down;
- check that the proxy and any page cache never store board responses;
- end a Google Drive share separately from the WordPress role, because neither ends the other.

**Board roster and records (private data).** Reconcile directors who are not yet managed, confirm which people hold the board role or administrator role for editing board pages, confirm automatic registration is off in the retired social login, and confirm which curated files directors may see. Keep names and addresses out of Git.

**Store accounts (#149).** No customer or staff sign-on exists to accept. It needs a dedicated provider, a choice between customer and staff admission, explicit account linking, an inventory from the store, and checkout and order-history tests on a copy. Do not enable the board bridge there.

**Appsmith (#151).** SignatureGate and MushroomProcess keep their private Appsmith accounts. Moving them needs a disposable host restored with test data, and a decision to adopt the OrgWorks gateway pattern, which is still under review in #181.

**ERPNext integration identities (#302).** Production identities need `plan` and `verify` by an operator. A rehearsed rotation and rollback on a real site is still outstanding.

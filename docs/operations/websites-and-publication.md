# Websites and approved publication

WordPress sites use separate Compose projects and databases. Configure each site's credentials, public URL, loopback port and required mounts before startup. Retain existing project/volume identities on upgrades; do not replace a live site with an empty default installation.

## Start a new site

For the general website project, set `ROOTEDPSYCHE_WP_DB_PASSWORD`, `ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD`, port and the required board mount paths in private `.env`. For a new site without a remote library, use deliberate private local directories; do not pretend they are a validated remote mount. For the commerce website, configure `DANK_WP_*` and choose an explicitly reviewed image. Historical service names are configuration identifiers, not a requirement to use the original organizations' domains.

```bash
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml config --quiet
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml up -d
```

Claim the first administrator through private access and set the site's canonical HTTPS URL. The commerce site uses `docker/docker-compose.dank-wordpress.yml` instead; run `scripts/dank-wordpress-mu-preflight.sh --prepare` to check required tracked plugin files before its reviewed startup. Keep customer/order/payment activation switches off until accepted. Use the production verifier with its documented installation arguments to compare runtime plugins, configuration and image identity; that does not establish functional checkout acceptance.

### Preserved overrides

The commerce site should run from `docker/docker-compose.dank-wordpress.yml` and the private `.env` alone. A host may still use an extra Compose file from an earlier cutover. Such an override replaces the whole PHP configuration, so a setting added to this repository later is silently missing in WordPress, even though its environment variable is present.

Check before resuming order or notification workers, and after every change to `.env` or the Compose file. The check reads only, and prints names, never values. `deploy_wordpress.sh` runs it first and stops if it fails.

```bash
python3 scripts/dank_wordpress_config.py check
```

Run it as your usual account: it calls `sudo docker`, which can also read an override that only root can open. If your account has no `sudo`, run it as root with `--direct-docker`.

| Result | What to do |
|---|---|
| `HIDDEN by an override` | Reconcile as shown below |
| `PARTLY HIDDEN` | Correct that statement in the override by hand |
| `DIFFERS from .env` | The override pins an older value. Decide which is right, then correct `.env` or the override |
| `set only in an override` | Backups do not contain override files. Move the setting to the repository or `.env`, or keep a private copy |

To reconcile, write one more private override. It repeats the current configuration and adds only the hidden statements; existing files stay as they are.

```bash
OVERRIDE=/etc/rootedops/dank-wordpress-config-YYYYMMDD.json   # new name, outside the repository
sudo python3 scripts/dank_wordpress_config.py reconcile --direct-docker --output "$OVERRIDE"
```

It prints the full list of `-f` files. In an approved window, recreate only WordPress with that list, then verify:

```bash
FILES=(-f /path/printed/first.yml -f /path/printed/second.json -f "$OVERRIDE")
sudo docker compose --env-file .env -p dank-store-test "${FILES[@]}" up -d --force-recreate --no-deps --pull never dank-wordpress
python3 scripts/dank-wordpress-production.py
```

Docker records the files a container was created from, and later deployments and checks use that record. Leaving one out on a manual recreation drops it. To go back, recreate with the previous list.

To retire the overrides, wait until the check reports no setting that exists only in an override and no difference from `.env`. Then recreate with the repository file alone and run the verifier. Keep the old files until a new backup has completed.

## Publish BookWorks content

Select a specific approved immutable artifact, verify its receipts/checksums and first use the adapter's check mode. For the JSON artifact adapter:

```bash
bash scripts/deploy_bookworks_artifact.sh --release "$RELEASE" --mode check
bash scripts/deploy_bookworks_artifact.sh --release "$RELEASE" --mode stage
```

Set `RELEASE` to the reviewed artifact directory before running these commands. Staging is a draft operation. Select the original-HTML or native adapter only when its specific approval, asset and page-state contracts are satisfied. Activation or published-page promotion can be a separate operation; do not assume every adapter handles them automatically.

Review draft content, media roles, responsive rendering and intended visibility before explicit publication. Preserve the previous published state for rollback. Manual edits and conflicting managed identities require reconciliation rather than overwrite.

## Protect confidential documents

Serve curated board files only through the authenticated read-only provider. Mounts do not grant application roles, and WordPress login does not grant independent Drive sharing. Verify direct URLs, API/search/cache behavior, session revocation and remote-mount identity. Never expose the library through ordinary public media or web-server directory listing.

Current contracts are in [Publication](../engineering/specifications/publication.md) and [Identity](../engineering/specifications/identity.md). Earlier site-specific deployment identities remain in engineering records, not these generic operating steps.

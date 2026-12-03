# Websites and approved publication

WordPress sites use separate Compose projects and databases. Configure each site's credentials, public URL, loopback port and required mounts before startup. Retain existing project/volume identities on upgrades; do not replace a live site with an empty default installation.

## Start a new site

For the general website project, set `ROOTEDPSYCHE_WP_DB_PASSWORD`, `ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD`, port and the required board mount paths in private `.env`. For a new site without a remote library, use deliberate private local directories; do not pretend they are a validated remote mount. For the commerce website, configure `DANK_WP_*` and choose an explicitly reviewed image. Historical service names are configuration identifiers, not a requirement to use the original organizations' domains.

```bash
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml config --quiet
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml up -d
```

Claim the first administrator through private access and set the site's canonical HTTPS URL. The commerce site uses `docker/docker-compose.dank-wordpress.yml` instead; run `scripts/dank-wordpress-mu-preflight.sh --prepare` to check required tracked plugin files before its reviewed startup. Keep customer/order/payment activation switches off until accepted. Use the production verifier with its documented installation arguments to compare runtime plugins, configuration and image identity; that does not establish functional checkout acceptance.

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

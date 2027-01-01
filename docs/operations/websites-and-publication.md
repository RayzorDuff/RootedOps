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

BookWorks writes each approved release to its own directory, named by source commit. Set `BOOKWORKS_ARTIFACT_ROOT` in the private `.env` to the directory that holds all releases, then name the publication, profile and commit. `--release DIRECTORY` names one release directly instead. Always run `check` first.

There are two formats. Use the one the release was approved for:

| Format | What WordPress holds | Commands |
|---|---|---|
| Native | The text itself, as page content | `deploy_bookworks_artifact.sh`, then `promote_bookworks_native.sh` |
| Original HTML | A fixed page that displays the approved HTML file | The commands in the next section |

```bash
bash scripts/deploy_bookworks_artifact.sh --publication "$PUBLICATION" --profile "$PROFILE" --revision "$COMMIT" --mode check
bash scripts/deploy_bookworks_artifact.sh --publication "$PUBLICATION" --profile "$PROFILE" --revision "$COMMIT" --mode stage
```

Staging only creates or updates a draft.

### Original HTML pages

The page keeps its ID, address, title and status through every revision; only the HTML file behind it changes. `BOOKWORKS_WORDPRESS_CONTAINER` selects a container other than the default `docker-rootedpsyche-wordpress-1`.

```bash
RELEASE=(--publication "$PUBLICATION" --profile "$PROFILE" --revision "$COMMIT")
bash scripts/promote_bookworks_original_html.sh --mode check "${RELEASE[@]}"
```

`check` changes nothing. It validates the release and prints the page, the checksum being served, the versions you can return to and the `next` step, or the reason for a refusal.

**First publication.** `stage` installs and activates the renderer, and creates the draft. Repeat it with a newer commit to refresh the draft. Publish it in WordPress after review; no script publishes a page.

```bash
bash scripts/deploy_bookworks_original_html.sh --mode stage "${RELEASE[@]}"
```

**Update a published page.** `preview` prints an address where a signed-in editor sees the new revision in the real page. Check the cover, chapter navigation, a phone-sized window and printing. Visitors see the old version until `promote`.

```bash
bash scripts/promote_bookworks_original_html.sh --mode preview "${RELEASE[@]}"
bash scripts/promote_bookworks_original_html.sh --mode promote "${RELEASE[@]}"
```

**Go back.** Use a checksum from `rollback_to`. The second form works when the release directory is unavailable.

```bash
bash scripts/promote_bookworks_original_html.sh --mode rollback --to-sha "$SHA256" "${RELEASE[@]}"
bash scripts/promote_bookworks_original_html.sh --mode rollback --to-sha "$SHA256" --key "$PUBLICATION:$PROFILE" --slug "$SLUG"
```

**Take over an existing page.** A page that was published by hand must be adopted once. Name the page and the `live_sha256` that `check` printed, after confirming both are right. Adoption records them and changes nothing visitors see.

```bash
bash scripts/promote_bookworks_original_html.sh --mode adopt --page-id "$PAGE_ID" --live-sha "$SHA256" "${RELEASE[@]}"
```

| Refusal | What to do |
|---|---|
| The installed renderer differs from this checkout | It displays every original HTML page. Review the plugin change, then repeat `stage` or `preview` with `--update-plugin` |
| The live HTML was changed outside this tool | Roll back to a recorded version, or review the file and adopt it |
| The page was edited in WordPress | Restore the page content from its WordPress revisions |
| `interrupted` is `true` | Run the intended command again. It finishes or discards the interrupted change first |
| Another deployment is running | Wait for it to end |

Replaced versions stay in the WordPress volume, closed to web requests. They are in the same backup as the site, not a substitute for it.

### Before publishing either format

Review draft content, media roles, responsive rendering and intended visibility before explicit publication. Preserve the previous published state for rollback. Manual edits and conflicting managed identities require reconciliation rather than overwrite.

## Protect confidential documents

Serve curated board files only through the authenticated read-only provider. Mounts do not grant application roles, and WordPress login does not grant independent Drive sharing. Verify direct URLs, API/search/cache behavior, session revocation and remote-mount identity. Never expose the library through ordinary public media or web-server directory listing.

Current contracts are in [Publication](../engineering/specifications/publication.md) and [Identity](../engineering/specifications/identity.md). Earlier site-specific deployment identities remain in engineering records, not these generic operating steps.

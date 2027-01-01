# Websites and approved publication

WordPress sites use separate Compose projects and databases. Configure each site's credentials, public URL, loopback port and required mounts before startup. Retain existing project/volume identities on upgrades; do not replace a live site with an empty default installation.

## Start a new site

For the general website project, set `ROOTEDPSYCHE_WP_DB_PASSWORD`, `ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD`, port and the required board mount paths in private `.env`. A site with a remote document library uses the [dedicated document mount](#board-document-mount). For a new site without a remote library, use deliberate private local directories outside `/mnt`; do not pretend they are a validated remote mount. For the commerce website, configure `DANK_WP_*` and choose an explicitly reviewed image. Historical service names are configuration identifiers, not a requirement to use the original organizations' domains.

```bash
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml config --quiet
sudo docker compose --env-file .env -p YOUR_WEBSITE_PROJECT -f docker/docker-compose.wordpress.yml up -d
```

Claim the first administrator through private access and set the site's canonical HTTPS URL. The commerce site uses `docker/docker-compose.dank-wordpress.yml` instead; run `scripts/dank-wordpress-mu-preflight.sh --prepare` to check required tracked plugin files before its reviewed startup. Keep customer/order/payment activation switches off until accepted. Use the production verifier with its documented installation arguments to compare runtime plugins, configuration and image identity; that does not establish functional checkout acceptance.

## Board document mount

The Board Portal reads documents from `rclone-rootedpsyche-board.service`: a read-only mount of one Drive subtree at `/mnt/rootedpsyche-board`, readable by the operator and the WordPress service group only. The whole-Drive mounts stay owner-only, so Docker cannot and should not use them. The declaration and unit templates are in `config/external-mounts/`.

Root, Docker-privileged users and holders of the rclone credentials can still read the documents. The mount does not protect against them.

### Install or adopt the mount

Prerequisites: `rclone` and `fuse3`; the operator's private (`0600`) rclone configuration defining the remote; a non-root operator account; Docker without user-namespace remapping. Run from the operational checkout. Identities are resolved on the host: the consumer's user and group IDs come from the running WordPress container.

```bash
sudo python3 scripts/external_mounts.py install --operator OPERATOR_ACCOUNT --dry-run
sudo python3 scripts/external_mounts.py install --operator OPERATOR_ACCOUNT
```

Add `--enable-user-allow-other` if `/etc/fuse.conf` does not yet allow it, `--rclone-config PATH` for a non-default configuration, or `--remote REMOTE:PATH` for another subtree. The command is safe to repeat. An existing hand-made unit is saved under `/var/lib/rootedops/external-mounts/` before it is replaced. If a mount is already running with a different unit, the output says `RESTART_PENDING`; repeat with `--restart` in a maintenance window, which restarts the mount and then WordPress.

The installer refuses to proceed rather than weaken anything: a mountpoint holding local files, another filesystem or remote at that path, unrelated members of the consumer group, or an unrelated account able to read the mount.

### Move a site from the old paths

```bash
sudo python3 scripts/external_mounts.py migrate-env
sudo python3 scripts/external_mounts.py deploy
sudo python3 scripts/external_mounts.py verify
```

`migrate-env` changes only the two Board host paths and keeps a private copy of the previous `.env`. `deploy` recreates only `rootedpsyche-wordpress`, keeps its image, volumes, project name and database container, and refuses if Compose would use another image. An orphan-container warning is expected because other RootedOps services share the Compose project. Never add `--remove-orphans`, and never use `down` or delete volumes for this change.

### Restarts, mount loss and manual recovery

`rootedops-board-consumer.service` runs at boot and each time the mount starts. It starts WordPress if it failed for lack of this mount, restarts it if it holds a dead mount, and leaves a deliberately stopped container stopped. Docker and other services do not wait for Google Drive. There is no periodic watchdog: a mount that hangs without exiting is found by the next backup preflight or by `verify`.

To recover, check `systemctl status rclone-rootedpsyche-board.service rootedops-board-consumer.service`, then restart the mount unit and run `verify`. A legacy binding needs `deploy`, not a restart. If the mountpoint holds local files, preserve them elsewhere for review; do not delete them and do not use `--allow-non-empty`.

### Roll back

`sudo python3 scripts/external_mounts.py rollback` restores the units saved by the last install that changed them, or removes them if there were none. It does not restart anything: restart `rclone-rootedpsyche-board.service`, then restart the WordPress container. Keep the dedicated mount in use: the old whole-Drive paths are not a working fallback on a host where those mounts are owner-only.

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

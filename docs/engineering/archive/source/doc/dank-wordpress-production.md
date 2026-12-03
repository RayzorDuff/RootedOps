# Reproducible Dank Mushrooms WordPress production (#166)

Canonical storefront: https://dankmushrooms.net. Keep Compose project
`dank-store-test`, database and HTML volume identities, Woo customer/order IDs,
historical MP site key `danks.store`, and existing customer integration keys.
Those are identities, not new DNS names. Do not search-replace them.

## Adopt repository Compose and private environment

No automatic production changes. Start with a verified nightly recovery bundle
(see [nightly recovery](nightly-recovery-bundle.md)). Preserve the old private
runtime override as rollback evidence, not a long-term deployment dependency.
Keep `.env`, recovered wp-config.php, WordPress salts, plugin options, licenses,
SMTP/payment/API credentials and backups private.

On the existing host record the image ID and registry digest(s):

```bash
WP_CONTAINER=dank-store-test-dank-wordpress-1
sudo docker image inspect "$(sudo docker inspect -f '{{.Image}}' "$WP_CONTAINER")" \
  --format 'ID={{.Id}} Registry={{json .RepoDigests}}'
```

Set DANK_WP_IMAGE privately to a reviewed registry reference including its
manifest digest that resolves to the recorded platform image ID. A local
sha256 image ID is not a portable registry reference. If no matching registry
digest is available, use the verified image archive from the nightly bundle,
load and tag it locally, and set DANK_WP_IMAGE to that tag. Do not silently
upgrade the image. The example version tag is a default for new test installs,
not proof of exact production identity.

Operator-reported candidate on November 28: `wordpress@sha256:12ec50e21cb81a5ea964669d434578b7da4a101a45aef83f5f1c2227bcd1b058`, also reported as the local image ID. Local RepoDigests alone are not proof that the registry serves matching bytes. The nightly recovery bundle already verifies registry manifests against source identity/platform or archives unpublished images. Confirm the candidate remotely (for example `docker buildx imagetools inspect`), then verify a pull on an isolated host yields the expected image ID before adopting it in private .env. Retain the backup archive path if unpublished.

Set the existing DANK_WP_DB_PASSWORD and DANK_WP_DB_ROOT_PASSWORD, port,
DANK_WP_CUSTOMER_WEBHOOK_ENABLED, DANK_MP_WOO_ENABLED, DANK_MP_CASH_ENABLED
and DANK_MP_WOO_CUTOFF in private .env. At the accepted November 28 deployment,
customer and MP flags were 1, cash 0, cutoff 1795402930. Reconfirm current
values; never derive a new cutoff during restore. Isolated test flags stay off.

Compare the old override's WORDPRESS_CONFIG_EXTRA to the repository's rendered
configuration locally in a private editor. Preserve any required behavior
not covered by the repository before retiring it. Do not paste the full
override or rendered Compose JSON: both can contain passwords. The existing
wp-config.php may contain static definitions; changing container environment
does not necessarily change effective PHP constants.

```bash
cd ~/RootedOps
bash scripts/dank-wordpress-mu-preflight.sh --prepare
dc=(sudo docker compose --env-file .env -f docker/docker-compose.dank-wordpress.yml -p dank-store-test)
"${dc[@]}" config --quiet
python3 scripts/dank-wordpress-production.py
```

The verifier is read-only and emits mismatch labels rather than private values.
It checks the local image ID, health, effective configuration, canonical
home/siteurl, all four fulfillment REST routes and plugin readability/hashes.
All four managed plugins, including shipping, must match the checkout.
A mismatch is a stop condition, not permission to automatically change a site.

Only after the private comparison and backup pass, and during an approved
maintenance window, recreate only the web service using the repository
configuration:

```bash
"${dc[@]}" up -d --no-deps --force-recreate --pull never dank-wordpress
python3 scripts/dank-wordpress-production.py
```

Allow health to settle before verification. No database recreation, volume
deletion, DNS change or migration. Retain old override and exact image until
full acceptance. Rollback uses the reviewed old override, existing volumes,
and old image, not a database overwrite over newer orders.

## Shipping default plugin — adoption

The operator supplied the working PHP source. It is now tracked and mounted
read-only in both web and CLI services, with tests for tax-inclusive delivery
ordering and pickup alternatives. Preserve the original volume copy in the
verified HTML backup and compare it before recreation:

```bash
umask 077
mkdir -p "$HOME/wordpress-plugin-backups"
sudo docker cp "$WP_CONTAINER":/var/www/html/wp-content/mu-plugins/rootedops-shipping-default.php \
  "$HOME/wordpress-plugin-backups/rootedops-shipping-default.php"
sudo sha256sum "$HOME/wordpress-plugin-backups/rootedops-shipping-default.php"
sudo docker exec -u www-data "$WP_CONTAINER" php -l /var/www/html/wp-content/mu-plugins/rootedops-shipping-default.php
```

Compare with `sha256sum wordpress/dank-mu-plugins/rootedops-shipping-default.php`.
The pasted source was reconstructed with normalized whitespace (812 bytes versus
815 reported on the host); inspect any difference locally with diff before
recreation. Accept whitespace-only differences after review; stop on behavioral
differences. The preflight must pass for all four plugins after recreation.

## Fresh Linode rehearsal

Use [fresh host recovery](fresh-host-recovery.md) and
[nightly recovery bundle](nightly-recovery-bundle.md) for a separate isolated
host. Recover verified DB and HTML archives, exact images and required
configuration; test no outbound production payment, SMTP, webhooks, or stock
writers. Existing recovery scripts prepare tracked MU plugin permissions before
startup and stopped-volume restore. Full bundle restore may intentionally use
archived runtime bind payloads for evidence; review them against the current
checkout before promoting to repository mounts. Do not assume isolated restore
is production deployment; keep internal networks, test URLs and flags off.

Acceptance checklist:
- Verify backup manifest/checksums and image platform/ID, exact DB and HTML volumes.
- Review recovered wp-config.php, salts, extension versions, options and private keys.
- Verify managed MU plugins and local shipping plugin are readable by www-data.
- Verify test URL configuration and internal REST registration; do not point test
  traffic at production. Production verifier is intentionally canonical-host specific.
- Test shipping, pickup and delivery with carts, not actual charges; test customer
  sync only with isolated fixtures and inspect order-link behavior with a restored
  order through test integrations. Never replay live orders or assignments.
- Verify checkout stock safeguards and completion guards with synthetic isolated
  fixtures, and document reboot and backup round-trip.
- For approved production activation separately verify canonical HTTPS, NGINX,
  commerce constants, authenticated read-only order link and shipping methods.
  Reconcile any live intake gap before enabling writers.

Issue #166 stays open until shipping source comparison is accepted, private override
differences are resolved, and the clean-host and hosted acceptance evidence is
recorded. Neither code review nor successful CI establishes a successful restore.

For an isolated restore rehearsal, use the generated configuration explicitly:

```bash
sudo python3 scripts/dank-wordpress-production.py --direct-docker \
  --test-deployment "$PWD/.test-deployment"
```

This mode requires the full-test marker, matching receipt/environment origins,
internal networks and loopback ports in both Compose and the actual container.
It verifies the receipt-matched test canonical URL. Omitting this option retains
strict production `https://dankmushrooms.net` validation. Test3 domain generation
and its exact commerce-origin allowlist require the recovery fixes in PR #168.
No container startup, URL rewrite or feature activation is performed by the verifier.

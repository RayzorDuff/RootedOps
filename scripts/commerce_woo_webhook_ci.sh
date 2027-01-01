#!/usr/bin/env bash
# Disposable GitHub Actions fixture. Run only against synthetic CI services.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${COMMERCE_STAGING_ONLY:-}" == 1 ]]
fixture="$(mktemp -d)"
trap 'rm -rf "$fixture"' EXIT
curl -fsS --retry 2 https://wordpress.org/wordpress-7.1.4.tar.gz -o "$fixture/wp.tar.gz"
curl -fsS --retry 2 https://downloads.wordpress.org/plugin/woocommerce.11.2.3.zip -o "$fixture/woo.zip"
(
  cd "$fixture"
  sha256sum -c <<'SUM'
881e53a4681ff2cd911651b11cccdede5ae477ddf0765af5d6a1a8b219a1d835  wp.tar.gz
a09be039f2cc1d756610ce8ef6d7cff7e83825024e10a61d495ff0bee72d4985  woo.zip
SUM
  tar -xzf wp.tar.gz
)
export COMMERCE_WP_ROOT="$fixture"
export COMMERCE_WP_CLI="$fixture/wp-cli"
cat > "$COMMERCE_WP_CLI" <<'WRAPPER'
#!/usr/bin/env bash
set -euo pipefail
exec docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e COMMERCE_NATIVE_WOO_FIXTURE=1 -v "$COMMERCE_WP_ROOT:/fixture" \
  -v "$GITHUB_WORKSPACE:$GITHUB_WORKSPACE:ro" --workdir /fixture/wordpress \
  --entrypoint wp wordpress:cli-php8.3 "$@"
WRAPPER
chmod +x "$COMMERCE_WP_CLI"
"$COMMERCE_WP_CLI" config create --dbname=woo_fixture --dbuser=woo_fixture \
  --dbpass=synthetic-ci-only --dbhost=127.0.0.1:3306 --skip-salts
"$COMMERCE_WP_CLI" config set WP_HTTP_BLOCK_EXTERNAL true --raw
mkdir -p "$fixture/wordpress/wp-content/mu-plugins"
printf '<?php add_filter("pre_wp_mail", "__return_true");\n' > \
  "$fixture/wordpress/wp-content/mu-plugins/ci-mail-sink.php"
"$COMMERCE_WP_CLI" core install --url=http://127.0.0.1:8100 --title='Native Woo fixture' \
  --admin_user=synthetic_admin --admin_password=synthetic-ci-only \
  --admin_email=wp@example.invalid --skip-email
"$COMMERCE_WP_CLI" option update home http://127.0.0.1:8100
"$COMMERCE_WP_CLI" option update siteurl http://127.0.0.1:8100
"$COMMERCE_WP_CLI" plugin install /fixture/woo.zip --activate
cp wordpress/dank-mu-plugins/rootedops-ecwid-history.php "$fixture/wordpress/wp-content/mu-plugins/"
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_history_woo_ci.php" | tee "$fixture/history.log"
pair="$(sed -n 's/^HISTORY_PAIR=//p' "$fixture/history.log")"
[[ "$pair" =~ ^[A-Za-z0-9+/]+=*$ ]]
docker exec -e "SYNTHETIC_HISTORY_PAIR=$pair" -w /home/frappe/frappe-bench commerce-erp-http \
  bench --site erp-test.danks.store execute rootedops_commerce.tests.order_http_fixture.verify_history_pair
cp wordpress/dank-mu-plugins/rootedops-fulfillment.php "$fixture/wordpress/wp-content/mu-plugins/"
"$COMMERCE_WP_CLI" config set ROOTEDOPS_MP_WOO_ENABLED true --raw
"$COMMERCE_WP_CLI" config set ROOTEDOPS_MP_CASH_ENABLED true --raw
"$COMMERCE_WP_CLI" config set ROOTEDOPS_MP_WOO_CUTOFF 0 --raw
if [[ "${COMMERCE_APPSMITH_PUBLISH:-}" == 1 ]]; then
  source "$GITHUB_WORKSPACE/scripts/commerce_appsmith_publish_ci.sh"
  exit 0
fi
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_woo_publication_ci.php"
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname_ci.php" seed
mkdir -m 700 "$fixture/hostname-private"
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname.php" preview
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname_ci.php" before
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname.php" apply /fixture/hostname-private/journal.json
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname_ci.php" after
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname.php" restore /fixture/hostname-private/journal.json
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/scripts/commerce_wordpress_hostname_ci.php" before
python integrations/commerce/test_inbox_postgres.py -v
# Native variable product families, end to end, on a MushroomProcess database of their own.
psql -X -q -v ON_ERROR_STOP=1 -c 'CREATE DATABASE product_families'
while IFS= read -r rel; do
  PGDATABASE=product_families psql -X -q -v ON_ERROR_STOP=1 -f ".ci/mushroomprocess/$rel" >/dev/null
done < <(python3 .ci/mushroomprocess/scripts/migration_manifest.py plan rebuild)
"$COMMERCE_WP_CLI" option update woocommerce_hide_out_of_stock_items no
"$COMMERCE_WP_CLI" option update woocommerce_coming_soon no
PGDATABASE=product_families python scripts/commerce_product_family_ci.py --facts "$fixture/families.json"
cp -r wordpress/themes/dank-storefront "$fixture/wordpress/wp-content/themes/"
"$COMMERCE_WP_CLI" theme activate dank-storefront
# Several workers: WordPress requests itself, which stalls a single-threaded server.
docker run -d --name commerce-woo-http --network host --user "$(id -u):$(id -g)" -e HOME=/tmp -e PHP_CLI_SERVER_WORKERS=8 \
  -v "$fixture:/fixture" --workdir /fixture/wordpress --entrypoint wp wordpress:cli-php8.3 \
  server --host=127.0.0.1 --port=8100
trap 'docker rm -f commerce-woo-http >/dev/null 2>&1 || true; rm -rf "$fixture"' EXIT
for attempt in {1..30}; do curl -fsS -o /dev/null http://127.0.0.1:8100/ && break; sleep 2; done
# The pinned image carries its own browser; the runner OS is not supported by every Playwright release.
mkdir -p "$GITHUB_WORKSPACE/.ci/screenshots"
docker run --rm --network host --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$GITHUB_WORKSPACE:/work" -v "$fixture:/facts:ro" \
  mcr.microsoft.com/playwright/python:v1.55.0-noble bash -c \
  'pip install -q --target /tmp/pw playwright==1.55.0 && PYTHONPATH=/tmp/pw python /work/scripts/commerce_product_family_browser_ci.py --facts /facts/families.json --screenshots /work/.ci/screenshots'
# ERP search texts and hidden products, first with WordPress alone and then with Rank Math.
curl -fsS --retry 2 https://downloads.wordpress.org/plugin/seo-by-rank-math.1.0.285.zip -o "$fixture/rank-math.zip"
echo "ff732a4a30c3947122bbe83417573a5c48d39c26b6c627e46f955abba46dbbc4  $fixture/rank-math.zip" | sha256sum -c
cp wordpress/rootedops-commerce/rootedops-commerce.php "$fixture/wordpress/wp-content/mu-plugins/rootedops-commerce-seo.php"
python3 scripts/commerce_search_indexing_ci.py
rm "$fixture/wordpress/wp-content/mu-plugins/rootedops-commerce-seo.php"
cp wordpress/dank-mu-plugins/rootedops-jurisdiction.php "$fixture/wordpress/wp-content/mu-plugins/"
# A taxed variation order, booked in ERPNext and refunded. WordPress must trust the local tax verifier.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 -addext 'subjectAltName=IP:127.0.0.1' \
  -keyout "$fixture/tax.key" -out "$fixture/tax.pem" 2>/dev/null
cat "$fixture/tax.pem" >> "$fixture/wordpress/wp-includes/certificates/ca-bundle.crt"
# The taxed order runs on High-Performance Order Storage, as a current WooCommerce installation does.
echo "WooCommerce order tables before: $("$COMMERCE_WP_CLI" option get woocommerce_custom_orders_table_enabled 2>/dev/null || echo unset)"
"$COMMERCE_WP_CLI" wc hpos sync
"$COMMERCE_WP_CLI" wc hpos enable
PGDATABASE=product_families python scripts/commerce_taxed_order_ci.py --facts "$fixture/families.json" --private "$fixture"
docker rm -f commerce-woo-http >/dev/null
# The remaining checks were accepted on the storage that the fixture started with.
"$COMMERCE_WP_CLI" wc hpos sync
"$COMMERCE_WP_CLI" wc hpos disable
trap 'rm -rf "$fixture"' EXIT
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/tests/php/commerce-checkout-tax-native.php"
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/tests/php/commerce-dynamic-co-native.php"
"$COMMERCE_WP_CLI" eval-file "$GITHUB_WORKSPACE/tests/php/commerce-admin-orders-native.php"

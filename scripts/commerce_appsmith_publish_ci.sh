#!/usr/bin/env bash
# Publish & Activate clicked in the real Appsmith application, against the disposable store and ERPNext.
# Sourced environment comes from scripts/commerce_woo_webhook_ci.sh, which prepared WordPress and WooCommerce.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${COMMERCE_STAGING_ONLY:-}" == 1 ]]
docker exec -w /home/frappe/frappe-bench commerce-erp-http bench --site erp-test.danks.store \
  execute rootedops_commerce.tests.order_http_fixture.setup_publisher --kwargs "{'email': 'e2e-manager@example.com'}"
"$COMMERCE_WP_CLI" option update woocommerce_hide_out_of_stock_items no
out="$GITHUB_WORKSPACE/.ci/appsmith-publish"
ready="$out/worker-ready"
mkdir -p "$out"
PGDATABASE=e2e_publish python scripts/commerce_appsmith_publish/worker.py run "$ready" > "$out/worker.log" 2>&1 &
worker=$!
status=0
E2E_DATABASES=e2e_publish E2E_JOURNEYS='publish_to_store family_two_strains' E2E_OUT="$out" \
  E2E_EXTRA="$GITHUB_WORKSPACE/scripts/commerce_appsmith_publish/journeys.py" \
  E2E_BEFORE="psql -X -q -v ON_ERROR_STOP=1 -f '$GITHUB_WORKSPACE/scripts/commerce_appsmith_publish/fixtures.sql' && for i in {1..90}; do [[ -e '$ready' ]] && break; sleep 2; done; [[ -e '$ready' ]]" \
  .ci/mushroomprocess/e2e/appsmith/run.sh || status=$?
if (( status == 0 )); then
  PGDATABASE=e2e_publish python scripts/commerce_appsmith_publish/worker.py verify "$out/e2e_publish/published.json" || status=$?
fi
kill "$worker" 2>/dev/null || true
tail -60 "$out/worker.log"
(( status == 0 )) || exit "$status"

#!/usr/bin/env bash
# Run only inside the disposable CI image/network. No live site is accepted.
set -euo pipefail
cd /home/frappe/frappe-bench
[[ "${COMMERCE_NATIVE_CI:-}" == 1 ]]
[[ ! -e sites/erp-test.danks.store/site_config.json ]]
ln -s /opt/rootedops_commerce apps/rootedops_commerce
./env/bin/pip install --no-deps -e apps/rootedops_commerce
printf '\nrootedops_commerce\n' >> sites/apps.txt
bench set-config -g redis_cache redis://127.0.0.1:6379
bench set-config -g redis_queue redis://127.0.0.1:6379
bench new-site erp-test.danks.store --db-host 127.0.0.1 --db-port 3306 --db-root-username root \
  --db-root-password synthetic-ci-only --admin-password synthetic-ci-only --mariadb-user-host-login-scope='%'
bench --site erp-test.danks.store install-app erpnext
bench --site erp-test.danks.store install-app rootedops_commerce
bench --site erp-test.danks.store set-config allow_tests true
bench version
if [[ "${COMMERCE_HTTP_FIXTURE:-}" == 1 ]]; then
  bench --site erp-test.danks.store set-config --parse commerce_order_integration_enabled True
  bench --site erp-test.danks.store set-config --parse commerce_cash_accounting '{"enabled": True}'
  bench --site erp-test.danks.store set-config --parse commerce_mapped_zero_tax_fixture True
  bench --site erp-test.danks.store execute rootedops_commerce.tests.order_http_fixture.setup
  bench --site erp-test.danks.store execute rootedops_commerce.tests.order_http_fixture.verify_zero_balance
  exec bench serve --port 8099 --noreload
fi
# The read-only account lookup from docs/operations/commerce.md.
bench --site erp-test.danks.store execute frappe.get_all --kwargs "{'doctype': 'Account', 'filters': {'root_type': 'Asset', 'account_type': ['in', ['Cash', 'Bank']], 'account_currency': 'USD', 'is_group': 0, 'disabled': 0}, 'fields': ['company', 'name', 'account_type'], 'order_by': 'company, name'}"
# Job logs need a signed-in reader; an annotation with the failing tail does not. All data here is synthetic.
scope=(--app rootedops_commerce)
if [[ -n "${COMMERCE_TEST_MODULE:-}" ]]; then scope=(--module "$COMMERCE_TEST_MODULE"); fi
if ! bench --site erp-test.danks.store run-tests "${scope[@]}" > /tmp/native-tests.log 2>&1; then
  cat /tmp/native-tests.log
  printf '::error title=Native tests::%s\n' "$(tail -c 3500 /tmp/native-tests.log | sed 's/%/%25/g' | awk '{printf "%s%%0A", $0}')"
  exit 1
fi
cat /tmp/native-tests.log

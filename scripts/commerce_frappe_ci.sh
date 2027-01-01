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
if [[ "${COMMERCE_POSTING_HTTP:-}" == 1 ]]; then
  # The applications of production, in its order.
  bash /opt/fetch-frappe-app.sh apps/hrms https://github.com/frappe/hrms.git "$HRMS_COMMIT"
  bash /opt/fetch-frappe-app.sh apps/employee_self_service https://github.com/nesscale-com/employee_self_service.git "$ESS_COMMIT"
  cp -r /opt/rootedops_payroll apps/rootedops_payroll
  ./env/bin/pip install -q -e apps/hrms -e apps/employee_self_service -e apps/rootedops_payroll
  for app in hrms employee_self_service rootedops_payroll; do
    printf '%s\n' "$app" >> sites/apps.txt
    bench --site erp-test.danks.store install-app "$app"
  done
fi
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
if [[ "${COMMERCE_POSTING_HTTP:-}" == 1 ]]; then
  bench --site erp-test.danks.store run-tests --module rootedops_commerce.tests.test_routine_order --test test_paid_and_promotional_checkout
  test -s /tmp/posting-packet.json
  bench serve --port 8099 --noreload > /tmp/serve.log 2>&1 &
  for _ in {1..60}; do curl -fsS -H 'Host: erp-test.danks.store' http://127.0.0.1:8099/api/method/ping >/dev/null 2>&1 && break; sleep 1; done
  cd sites
  ../env/bin/python -m rootedops_commerce.tests.posting_http erp-test.danks.store 2>&1 | tee /tmp/posting.log || {
    text=$(tail -c 2500 /tmp/posting.log); text=${text//'%'/%25}; echo "::error::${text//$'\n'/%0A}"; tail -40 /tmp/serve.log; exit 1; }
  exit 0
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
[[ -z "${COMMERCE_TEST_MODULE:-}" ]] || exit 0
# Integration identities survive a real backup and restore, and a check of the restored site writes nothing (#302).
identity_restore() { (cd sites && ../env/bin/python -m rootedops_commerce.tests.identity_restore "$@") 2>&1 | tee /tmp/identity.log || {
  text=$(tail -c 2500 /tmp/identity.log); text=${text//'%'/%25}; echo "::error title=Identity restore::${text//$'\n'/%0A}"; exit 1; }; }
identity_restore issue erp-test.danks.store
bench --site erp-test.danks.store backup --backup-path /tmp/identity-backup > /dev/null
database=$(ls /tmp/identity-backup/*-database.sql.gz)
identity_restore dump "$database"
bench new-site restored.localhost --db-host 127.0.0.1 --db-port 3306 --db-root-username root \
  --db-root-password synthetic-ci-only --admin-password synthetic-ci-only --mariadb-user-host-login-scope='%'
bench --site restored.localhost --force restore "$database" --db-root-username root --db-root-password synthetic-ci-only
# set_key SITE [SOURCE]: the source site's encryption key, or a new one.
set_key() { ./env/bin/python - "$@" <<'PY'
import json, sys
from cryptography.fernet import Fernet
read = lambda site: json.load(open(f"sites/{site}/site_config.json"))
config = read(sys.argv[1])
config["encryption_key"] = read(sys.argv[2])["encryption_key"] if len(sys.argv) > 2 else Fernet.generate_key().decode()
json.dump(config, open(f"sites/{sys.argv[1]}/site_config.json", "w"), indent=1)
PY
}
# A restored database beside another key: refused, not repaired.
set_key restored.localhost
identity_restore restored restored.localhost another
set_key restored.localhost erp-test.danks.store
identity_restore restored restored.localhost original

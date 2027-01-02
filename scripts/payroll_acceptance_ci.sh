#!/usr/bin/env bash
# Run only inside the disposable CI container. Synthetic data; no live site.
#   /opt/pr    this revision's repository
#   /opt/base  the earlier release used for the upgrade and regression proof
set -euo pipefail
[[ "${PAYROLL_NATIVE_CI:-}" == 1 ]]
cd /home/frappe/frappe-bench
stage="${1:?stage}"
ACCEPTANCE=rootedops_payroll.tests.acceptance.lifecycle
RESULTS=/tmp/results
mkdir -p "$RESULTS"

use_app() {
  rm -rf apps/rootedops_payroll
  cp -r "$1/erpnext/apps/rootedops_payroll" apps/rootedops_payroll
  # The acceptance suite always comes from this revision.
  rm -rf apps/rootedops_payroll/rootedops_payroll/tests/acceptance
  cp -r /opt/pr/erpnext/apps/rootedops_payroll/rootedops_payroll/tests/acceptance \
    apps/rootedops_payroll/rootedops_payroll/tests/acceptance
  find apps/rootedops_payroll -name __pycache__ -prune -exec rm -rf {} +
}

configure() {
  bench --site "$1" set-config payroll_acceptance 1
  bench --site "$1" set-config host_name "http://$1:8099"
  bench --site "$1" set-config mail_server 127.0.0.1
  bench --site "$1" set-config mail_port 1025
  bench --site "$1" set-config auto_email_id payroll@example.com
  # Deliberate rather than inherited. Tests that depend on the date set it themselves.
  bench --site "$1" execute frappe.db.set_single_value --args "['System Settings', 'time_zone', 'Asia/Kolkata']"
}

new_site() {
  bench new-site "$1" --db-host 127.0.0.1 --db-port 3306 --db-root-username root \
    --db-root-password synthetic-ci-only --admin-password synthetic-ci-only --mariadb-user-host-login-scope='%'
}

install_site() {
  new_site "$1"
  for app in erpnext hrms rootedops_payroll; do bench --site "$1" install-app "$app"; done
  configure "$1"
}

run() {
  local site="$1"
  shift
  (cd sites && ../env/bin/python -m "$ACCEPTANCE" "$site" "$@")
}

# The revision deployed in production: the upgrade an installation will actually make.
PRODUCTION_REVISION=0b35b73af907af203ca55f18813070bf01216c86

production_upgrade() {
  local source=/tmp/production
  mkdir -p "$source"
  git -c safe.directory=/opt/pr -C /opt/pr archive "$PRODUCTION_REVISION" erpnext/apps/rootedops_payroll \
    | tar -x -C "$source"
  use_app "$source"
  install_site prod.localhost
  bench --site prod.localhost migrate
  run prod.localhost seed-baseline
  use_app /opt/pr
  bench --site prod.localhost migrate
  bench --site prod.localhost migrate
  run prod.localhost ProductionUpgrade 2>&1 | tee "$RESULTS/production-upgrade.log"
  if grep -q 'skipped' "$RESULTS/production-upgrade.log"; then
    echo '::error::The production upgrade scenario did not run.'
    exit 1
  fi
}

serve() {
  if ! curl -fsS -H 'Host: payroll.localhost' http://127.0.0.1:8099/api/method/ping >/dev/null 2>&1; then
    # Its own process group, so that a later stage can stop it and its children.
    nohup setsid bench serve --port 8099 --noreload > "$RESULTS/serve.log" 2>&1 &
    echo $! > "$RESULTS/serve.pid"
  fi
}

case "$stage" in
  prepare)
    test -e sites/assets || ln -s /home/frappe/frappe-bench/assets sites/assets
    bench set-config -g redis_cache redis://127.0.0.1:6379
    bench set-config -g redis_queue redis://127.0.0.1:6379
    bench set-config -g redis_socketio redis://127.0.0.1:6379
    env/bin/pip install --quiet freezegun==1.5.1   # tests set the date; never part of the image
    ;;
  earlier-release)
    use_app /opt/base
    install_site upgrade.localhost
    bench --site upgrade.localhost migrate
    serve
    run upgrade.localhost seed-incident
    bench --site upgrade.localhost backup --backup-path "$RESULTS/backup"
    # The regression tests must fail against the defective release.
    if run upgrade.localhost Regression > "$RESULTS/regression-before.log" 2>&1; then
      cat "$RESULTS/regression-before.log"
      echo '::error::The regression tests passed against the defective release.'
      exit 1
    fi
    grep -v '^::error' "$RESULTS/regression-before.log"
    for name in test_pay09 test_pay05 test_pay08; do
      grep -qE "^(FAIL|ERROR): ${name}" "$RESULTS/regression-before.log"
    done
    ;;
  clean-install)
    use_app /opt/pr
    install_site payroll.localhost
    serve
    run payroll.localhost 2>&1 | tee "$RESULTS/clean-install.log"
    # The operator's read-only check: ready for the fixtures' years, and reporting a year that does not exist.
    readiness() { (cd sites && ../env/bin/python /opt/pr/scripts/check_fiscal_year_readiness.py payroll.localhost "$@"); }
    readiness | tee "$RESULTS/fiscal-year-readiness.json"
    if readiness --as-of 2099-12-31 > "$RESULTS/fiscal-year-missing.json"; then
      echo '::error::A missing Fiscal Year was not reported.'
      exit 1
    fi
    grep -q '"ready": false' "$RESULTS/fiscal-year-missing.json"
    ;;
  production-upgrade)
    production_upgrade
    ;;
  restored-upgrade)
    use_app /opt/pr
    new_site restored.localhost
    database=$(ls "$RESULTS"/backup/*database.sql.gz)
    bench --site restored.localhost --force restore "$database" --db-root-username root \
      --db-root-password synthetic-ci-only
    configure restored.localhost
    bench --site restored.localhost migrate
    bench --site restored.localhost migrate
    serve
    run restored.localhost Upgraded 2>&1 | tee "$RESULTS/restored-upgrade.log"
    ;;
  unit)
    # The mocked tests still need a site context for translations and the database handle.
    cd sites
    ../env/bin/python - <<'PYTHON' 2>&1 | tee "$RESULTS/unit.log"
import sys, unittest
import frappe

frappe.init(site="payroll.localhost")
frappe.connect()
suite = unittest.defaultTestLoader.discover(
    "../apps/rootedops_payroll/rootedops_payroll/tests", top_level_dir="../apps/rootedops_payroll"
)
sys.exit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)
PYTHON
    ;;
  browser-seed)
    # An earlier stage's server may still hold the earlier release in memory.
    if [ -f "$RESULTS/serve.pid" ]; then
      kill -- "-$(cat "$RESULTS/serve.pid")" 2>/dev/null || true
      for _ in $(seq 30); do
        curl -fsS -H 'Host: payroll.localhost' http://127.0.0.1:8099/api/method/ping >/dev/null 2>&1 || break
        sleep 1
      done
    fi
    serve
    run payroll.localhost seed-browser /opt/base/erpnext/client_scripts/payroll_entry_rootedops_payroll.js \
      | sed -n 's/^SEED //p' > "$RESULTS/seed.json"
    test -s "$RESULTS/seed.json"
    nohup bench worker --queue short,default,long > "$RESULTS/worker.log" 2>&1 &
    ;;
  collect)
    cp logs/*.log "$RESULTS/" 2>/dev/null || true
    rm -rf "$RESULTS/backup" "$RESULTS/seed.json"
    ;;
  *) exit 2 ;;
esac

#!/usr/bin/env bash
# Payroll acceptance on the built image, run by the production Compose services and
# apps volume, after the containers are recreated. Disposable CI runner only; nothing
# is copied into a running container.
#   $1  the built image    $2  results directory
set -euo pipefail
[[ "${PAYROLL_NATIVE_CI:-}" == 1 ]]
image="${1:?image}"
results="${2:?results directory}"
mkdir -p "$results"
SITE=payroll.localhost
BENCH=/home/frappe/frappe-bench
ACCEPTANCE=rootedops_payroll.tests.acceptance
APP_SERVICES=(erpnext-backend erpnext-websocket erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-frontend)
WORKERS=(erpnext-queue-short erpnext-queue-long erpnext-scheduler)

environment=$(mktemp)
cp .env.example "$environment"
cat >> "$environment" <<SETTINGS

ERPNEXT_IMAGE_TAG=payroll-acceptance
ERPNEXT_DB_ROOT_PASSWORD=synthetic-ci-only
ERPNEXT_SITE_NAME=$SITE
ERPNEXT_HTTP_PORT=8099
SETTINGS
compose=(docker compose -p payroll-release --env-file "$environment" -f docker/docker-compose.yml)
docker tag "$image" rootedops-erpnext:payroll-acceptance

finish() {
  "${compose[@]}" logs --no-color "${APP_SERVICES[@]}" erpnext-configurator > "$results/services.log" 2>&1 || true
}
trap finish EXIT

backend() { "${compose[@]}" exec -T erpnext-backend "$@"; }
acceptance() { backend bash -c "cd $BENCH/sites && ../env/bin/python -m $ACCEPTANCE.$*"; }

"${compose[@]}" up -d --no-build erpnext-db erpnext-redis-cache erpnext-redis-queue "${APP_SERVICES[@]}"
[[ "$(docker wait erpnext-configurator)" == 0 ]]
for _ in $(seq 60); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' erpnext-db)" == healthy ]] && break
  sleep 2
done

backend bench new-site "$SITE" --db-root-username root --db-root-password synthetic-ci-only \
  --admin-password synthetic-ci-only --mariadb-user-host-login-scope='%'
for app in erpnext hrms rootedops_payroll; do backend bench --site "$SITE" install-app "$app"; done
for setting in "payroll_acceptance 1" "host_name http://erpnext-frontend:8080" "mail_server 127.0.0.1" \
  "mail_port 1025" "auto_email_id payroll@example.com"; do
  # shellcheck disable=SC2086
  backend bench --site "$SITE" set-config $setting
done

# Recreate every application container from the image; only the named volumes survive.
"${compose[@]}" up -d --no-build --no-deps --force-recreate "${APP_SERVICES[@]}"
backend bench --site "$SITE" migrate

expected=$(python3 erpnext/apps/rootedops_payroll/rootedops_payroll/tests/acceptance/identity.py \
  erpnext/apps/rootedops_payroll/rootedops_payroll)
{
  echo "checkout $expected"
  echo "image $(docker run --rm --entrypoint $BENCH/env/bin/python "$image" -m $ACCEPTANCE.identity)"
  for service in "${APP_SERVICES[@]}"; do
    [[ "$service" == erpnext-frontend || "$service" == erpnext-websocket ]] && continue
    echo "$service $("${compose[@]}" exec -T "$service" $BENCH/env/bin/python -m $ACCEPTANCE.identity)"
  done
} | tee "$results/identity.txt"
[[ "$(awk '{print $2}' "$results/identity.txt" | sort -u)" == "$expected" ]]
acceptance "identity $SITE $expected"

# The fault-injection suite drives notification jobs itself; no worker may take them.
"${compose[@]}" stop "${WORKERS[@]}"
# Tests set the date. Installed in this throwaway container only, after the image was verified.
backend $BENCH/env/bin/pip install --quiet freezegun==1.5.1
acceptance "lifecycle $SITE" 2>&1 | tee "$results/lifecycle.log"
# Without dependencies, as in erpnext/deploy.sh: `compose start` also runs the configurator again (#377).
"${compose[@]}" up -d --no-build --no-deps "${WORKERS[@]}"

acceptance "lifecycle $SITE seed-browser" | sed -n 's/^SEED //p' > "$environment.seed"
test -s "$environment.seed"
timeout 900 python3 -u tests/browser/payroll_lifecycle.py "http://$SITE:8099" "$environment.seed" "$results"

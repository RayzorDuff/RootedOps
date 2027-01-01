#!/usr/bin/env bash
set -euo pipefail

cd /home/frappe/frappe-bench

wait_for_file() {
  local path="$1"
  local seconds="${2:-300}"
  local waited=0
  # An optional third argument checks the content: a file can exist before it is complete.
  while [ ! -e "$path" ] || { [ -n "${3:-}" ] && ! "$3" "$path" 2>/dev/null; }; do
    if [ "$waited" -ge "$seconds" ]; then
      echo "Timed out waiting for $path" >&2
      return 1
    fi
    sleep 2
    waited=$((waited + 2))
  done
}

valid_json() { python3 -m json.tool "$1" >/dev/null; }

ensure_common_site_config_value() {
  local key="$1"
  local raw_value="$2"
  local json_path="sites/common_site_config.json"

  python3 - "$json_path" "$key" "$raw_value" <<'PY'
import json, os, pathlib, sys
path = pathlib.Path(sys.argv[1])
key = sys.argv[2]
raw = sys.argv[3]
obj = {}
if path.exists():
    obj = json.loads(path.read_text())
try:
    value = int(raw)
except ValueError:
    value = raw
if obj.get(key) != value:
    obj[key] = value
    # Replaced whole: running services read this file.
    partial = path.with_name(f".{path.name}.{os.getpid()}")
    partial.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(partial, path)
    print(f"Set {key} in {path} to {value!r}")
else:
    print(f"{key} already present in {path}: {value!r}")
PY
}

echo "Waiting for MariaDB and Redis..."
wait-for-it -t 180 "${ERPNEXT_DB_HOST}:${ERPNEXT_DB_PORT}"
wait-for-it -t 180 "${ERPNEXT_REDIS_CACHE_HOST}:${ERPNEXT_REDIS_CACHE_PORT}"
wait-for-it -t 180 "${ERPNEXT_REDIS_QUEUE_HOST}:${ERPNEXT_REDIS_QUEUE_PORT}"

echo "Waiting for apps volume to be initialized..."
wait_for_file "apps/frappe"
wait_for_file "apps/erpnext"

echo "Waiting for common_site_config.json from configurator..."
wait_for_file "sites/common_site_config.json" 300 valid_json

echo "Ensuring required Frappe settings exist in common_site_config.json..."
ensure_common_site_config_value db_host "${ERPNEXT_DB_HOST}"
ensure_common_site_config_value db_port "${ERPNEXT_DB_PORT}"
ensure_common_site_config_value redis_cache "redis://${ERPNEXT_REDIS_CACHE_HOST}:${ERPNEXT_REDIS_CACHE_PORT}"
ensure_common_site_config_value redis_queue "redis://${ERPNEXT_REDIS_QUEUE_HOST}:${ERPNEXT_REDIS_QUEUE_PORT}"
ensure_common_site_config_value redis_socketio "redis://${ERPNEXT_REDIS_QUEUE_HOST}:${ERPNEXT_REDIS_QUEUE_PORT}"
ensure_common_site_config_value socketio_port "${ERPNEXT_SOCKETIO_PORT:-9000}"
ensure_common_site_config_value webserver_host "${ERPNEXT_BACKEND_HOST:-erpnext-backend}"
ensure_common_site_config_value webserver_port "${ERPNEXT_BACKEND_PORT:-8000}"

echo "Writing canonical sites/apps.txt..."
cat > sites/.apps.txt.new <<'EOF'
frappe
erpnext
hrms
employee_self_service
rootedops_payroll
rootedops_commerce
EOF
mv sites/.apps.txt.new sites/apps.txt

if [ ! -f "sites/${ERPNEXT_SITE_NAME}/site_config.json" ]; then
  echo "Creating ERPNext site ${ERPNEXT_SITE_NAME}..."
  bench new-site "${ERPNEXT_SITE_NAME}" \
    --mariadb-user-host-login-scope='%' \
    --db-root-password "${ERPNEXT_DB_ROOT_PASSWORD}" \
    --admin-password "${ERPNEXT_ADMIN_PASSWORD}" \
    --install-app erpnext
else
  echo "Site ${ERPNEXT_SITE_NAME} already exists."
fi

if [ ! -d "apps/hrms" ]; then
  echo "ERROR: apps/hrms is missing from the built ERPNext image." >&2
  exit 1
fi

if [ -f "sites/apps.txt" ] && ! grep -qx 'hrms' sites/apps.txt; then
  echo "Registering hrms in sites/apps.txt..."
  printf 'hrms\n' >> sites/apps.txt
fi

ensure_common_site_config_value socketio_port "${ERPNEXT_SOCKETIO_PORT:-9000}"

echo "Installing HRMS on site ${ERPNEXT_SITE_NAME}..."
bench --site "${ERPNEXT_SITE_NAME}" install-app hrms || true

echo "Verifying HRMS install..."
bench --site "${ERPNEXT_SITE_NAME}" list-apps | grep -q "hrms" && echo "HRMS installed." \
  || { echo "HRMS install did not complete cleanly."; exit 1; }

echo "Installing Employee Self Service on site ${ERPNEXT_SITE_NAME}..."
bench --site "${ERPNEXT_SITE_NAME}" install-app employee_self_service && echo "ESS installed." \
  || { echo "ESS install did not complete cleanly."; exit 1; }

if [ ! -d "apps/rootedops_payroll" ]; then
  echo "ERROR: apps/rootedops_payroll is missing from the built ERPNext image." >&2
  exit 1
fi

if [ -f "sites/apps.txt" ] && ! grep -qx 'rootedops_payroll' sites/apps.txt; then
  echo "Registering rootedops_payroll in sites/apps.txt..."
  printf 'rootedops_payroll\n' >> sites/apps.txt
fi

echo "Installing RootedOps Payroll on site ${ERPNEXT_SITE_NAME}..."
bench --site "${ERPNEXT_SITE_NAME}" install-app rootedops_payroll || true

echo "Verifying RootedOps Payroll install..."
bench --site "${ERPNEXT_SITE_NAME}" list-apps | grep -q "rootedops_payroll" && echo "RootedOps Payroll installed." \
  || { echo "RootedOps Payroll install did not complete cleanly."; exit 1; }

if [ "${ERPNEXT_INSTALL_COMMERCE:-0}" = "1" ]; then
  if [ ! -d "apps/rootedops_commerce" ]; then
    echo "ERROR: apps/rootedops_commerce is missing from the built ERPNext image." >&2
    exit 1
  fi
  if ! bench --site "${ERPNEXT_SITE_NAME}" list-apps | grep -Eq '^rootedops_commerce([[:space:]]|$)'; then
    echo "Installing RootedOps Commerce on site ${ERPNEXT_SITE_NAME}..."
    bench --site "${ERPNEXT_SITE_NAME}" install-app rootedops_commerce
  fi
  bench --site "${ERPNEXT_SITE_NAME}" list-apps | grep -Eq '^rootedops_commerce([[:space:]]|$)' && echo "RootedOps Commerce installed." \
    || { echo "RootedOps Commerce install did not complete cleanly." >&2; exit 1; }
fi

echo "Ensuring custom app asset links exist in sites/assets..."
if [ -d /home/frappe/frappe-bench/assets ]; then
  if [ ! -L sites/assets ]; then
    rm -rf sites/assets
    ln -s /home/frappe/frappe-bench/assets sites/assets
  fi
else
  mkdir -p sites/assets
  ln -sfn ../../apps/rootedops_payroll/rootedops_payroll/public sites/assets/rootedops_payroll
  ln -sfn ../../apps/rootedops_commerce/rootedops_commerce/public sites/assets/rootedops_commerce
fi
test -d sites/assets/rootedops_payroll/js && test -d sites/assets/rootedops_commerce/js || {
  echo "ERROR: Required custom app public asset links are missing or broken." >&2
  exit 1
}

echo "Verifying installed apps and Python package imports..."
installed_apps="$(bench --site "${ERPNEXT_SITE_NAME}" list-apps)"
printf '%s\n' "$installed_apps"
required_apps=(frappe erpnext hrms employee_self_service rootedops_payroll)
if [ "${ERPNEXT_INSTALL_COMMERCE:-0}" = "1" ]; then
  required_apps+=(rootedops_commerce)
fi
for app in "${required_apps[@]}"; do
  printf '%s\n' "$installed_apps" | grep -Eq "^${app}([[:space:]]|$)" || {
    echo "ERROR: Required app not installed on ${ERPNEXT_SITE_NAME}: ${app}" >&2
    exit 1
  }
done
./env/bin/python - "${required_apps[@]}" <<'PY'
import importlib
from pathlib import Path
import sys

apps_root = Path("/home/frappe/frappe-bench/apps")
for app in sys.argv[1:]:
    mod = importlib.import_module(app)
    path = Path(mod.__file__).resolve()
    if not path.is_relative_to(apps_root / app):
        raise SystemExit(f"Unexpected import location for {app}: {path}")
if "rootedops_commerce" in sys.argv[1:]:
    importlib.import_module("rootedops_commerce.live_order")
    importlib.import_module("rootedops_commerce.routine_order")
importlib.import_module("rootedops_payroll.hooks")
print("Verified ERPNext Python imports:", ", ".join(sys.argv[1:]))
PY

echo "Setting ERPNext host_name..."
# The published port is always explicit: developer mode appends the internal webserver port
# to a host_name without one. Same rule as scripts/erpnext_public_url.py.
public_origin="$(python3 - "${ERPNEXT_PUBLIC_URL}" <<'PY'
import re, sys
from urllib.parse import urlsplit
p = urlsplit(sys.argv[1].strip().strip('"\''))
try:
    port = p.port or {'http': 80, 'https': 443}.get(p.scheme)
except ValueError:
    port = None
host = p.hostname or ''
if (p.scheme not in ('http', 'https') or not port or not re.fullmatch(r'[a-z0-9.-]+|[0-9a-f:]+', host)
        or p.username or p.password or p.path not in ('', '/') or p.query or p.fragment):
    sys.exit('ERPNEXT_PUBLIC_URL must be an http(s) origin without a path')
print(f'{p.scheme}://{f"[{host}]" if ":" in host else host}:{port}')
PY
)"
bench --site "${ERPNEXT_SITE_NAME}" set-config host_name "$public_origin"

echo "Running migrate..."
bench --site "${ERPNEXT_SITE_NAME}" migrate

echo "ERPNext bootstrap completed successfully."

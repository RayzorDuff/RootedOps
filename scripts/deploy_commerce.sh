#!/usr/bin/env bash
# Repeatable operator deployment for Commerce Release B host services, inbox schema,
# restricted grants, systemd units, and role-scoped runtime projections.
#
# Uses actual production defaults (rootedops-customer-pilot-db / commerce_test,
# /etc/rootedops/commerce-order-operator.json, /run/rootedops/commerce-order-operator.env).
# Preserves already-active authorized services (operator API, legacy :8102 receiver,
# permanently authorized USPS label worker) and NEVER activates fenced writers.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${COMMERCE_ENV_FILE:-$ROOT/.env}"
PYTHON_BIN="${COMMERCE_PYTHON:-$ROOT/.commerce-venv/bin/python}"
RUNTIME_USER="${COMMERCE_RUNTIME_USER:-$(id -un)}"
INBOX_CONTAINER="${COMMERCE_INBOX_CONTAINER:-rootedops-customer-pilot-db}"
INBOX_DB="${COMMERCE_INBOX_DB:-commerce_test}"
MP_CONTAINER="${COMMERCE_MP_CONTAINER:-mushroomprocess-bridge-postgres}"
MP_DB="${COMMERCE_MP_DB:-mushroomprocess_bridge}"
RECEIVER_CONFIG="${COMMERCE_RECEIVER_CONFIG:-/etc/rootedops/commerce-order-operator.json}"
OPERATOR_ENV="${COMMERCE_OPERATOR_ENV:-/run/rootedops/commerce-order-operator.env}"
SYSTEMD_DIR="${COMMERCE_SYSTEMD_DIR:-/etc/systemd/system}"
RUN_DIR="${COMMERCE_RUN_DIR:-/run/rootedops}"
ETC_DIR="${COMMERCE_ETC_DIR:-/etc/rootedops}"
ROLES=("operator")
CUSTOM_ROLES=0
BACKUP_DIR=""
APPLY_POSTAGE_GRANTS=0
SKIP_INBOX_SCHEMA=0
SKIP_SYSTEMD=0
DRY_RUN=0
DRAIN_SECONDS=300

usage() {
  cat <<'EOF' >&2
Usage: bash scripts/deploy_commerce.sh [options]

Options:
  --dotenv PATH               Canonical RootedOps .env file (default: <repo>/.env)
  --python PATH               Commerce virtualenv Python (default: <repo>/.commerce-venv/bin/python)
  --runtime-user USER         Execution user for systemd units (default: current user)
  --inbox-container NAME      Commerce inbox PostgreSQL container (default: rootedops-customer-pilot-db)
  --inbox-db NAME             Commerce inbox database name (default: commerce_test)
  --mp-container NAME         MushroomProcess PostgreSQL container (default: mushroomprocess-bridge-postgres)
  --mp-db NAME                MushroomProcess database name (default: mushroomprocess_bridge)
  --receiver-config PATH      Reviewed receiver/operator JSON config (default: /etc/rootedops/commerce-order-operator.json)
  --operator-env PATH         Restricted operator env projection (default: /run/rootedops/commerce-order-operator.env)
  --systemd-dir PATH          Systemd unit directory (default: /etc/systemd/system)
  --run-dir PATH              Volatile runtime projection directory (default: /run/rootedops)
  --etc-dir PATH              Persistent /etc/rootedops directory (default: /etc/rootedops)
  --role ROLE                 Role to project via deploy_commerce_release_b.py (repeatable; default: operator)
  --backup-dir PATH           Write and verify private pre-upgrade backups (0700) before mutating
  --apply-postage-grants      Also apply idempotent config/commerce-postage-grants.sql to MP DB
  --skip-inbox-schema         Skip additive commerce_inbox_schema.py step
  --skip-systemd              Skip systemd unit install/reload/restart and acceptance steps
  --drain-seconds N           Maximum shared wait for scheduled workers (default: 300)
  --dry-run                   Run read-only host, database and authorization checks
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dotenv) ENV_FILE="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    --runtime-user) RUNTIME_USER="$2"; shift 2 ;;
    --inbox-container) INBOX_CONTAINER="$2"; shift 2 ;;
    --inbox-db) INBOX_DB="$2"; shift 2 ;;
    --mp-container) MP_CONTAINER="$2"; shift 2 ;;
    --mp-db) MP_DB="$2"; shift 2 ;;
    --receiver-config) RECEIVER_CONFIG="$2"; shift 2 ;;
    --operator-env) OPERATOR_ENV="$2"; shift 2 ;;
    --systemd-dir) SYSTEMD_DIR="$2"; shift 2 ;;
    --run-dir) RUN_DIR="$2"; shift 2 ;;
    --etc-dir) ETC_DIR="$2"; shift 2 ;;
    --role)
      if (( ! CUSTOM_ROLES )); then
        ROLES=()
        CUSTOM_ROLES=1
      fi
      ROLES+=("$2")
      shift 2
      ;;
    --backup-dir) BACKUP_DIR="$2"; shift 2 ;;
    --apply-postage-grants) APPLY_POSTAGE_GRANTS=1; shift ;;
    --skip-inbox-schema) SKIP_INBOX_SCHEMA=1; shift ;;
    --skip-systemd) SKIP_SYSTEMD=1; shift ;;
    --drain-seconds) DRAIN_SECONDS="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

DOCKER=(sudo docker)
SUDO=(sudo)
if [[ "${COMMERCE_DOCKER_DIRECT:-0}" == "1" ]]; then
  DOCKER=(docker)
fi
if [[ "${COMMERCE_NO_SUDO:-0}" == "1" ]]; then
  SUDO=(env)
fi

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Commerce Python executable not found: $PYTHON_BIN" >&2
  exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "Environment file not found: $ENV_FILE" >&2
  exit 1
fi

# Fail before backup/DDL if a requested postage grant has no reviewed role.
POSTAGE_ROLE=""
if (( APPLY_POSTAGE_GRANTS )); then
  POSTAGE_ROLE="$("${SUDO[@]}" "$PYTHON_BIN" -B "$ROOT/scripts/commerce_postage_role.py" \
    --dotenv "$ENV_FILE" --database "$MP_DB")"
  if [[ "$POSTAGE_ROLE" != mp_shipping_accounting ]]; then
    echo "POSTAGE GRANTS FAILED: invalid dedicated role" >&2
    exit 1
  fi
fi

REV="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
echo "==> [1/6] Commerce upgrade preflight (root=$ROOT rev=$REV user=$RUNTIME_USER)"
for forbidden in /opt/rootedops /opt/rootedops-order-operator /opt/mushroomprocess; do
  if [[ -e "$forbidden" ]]; then
    echo "WARNING: deprecated path exists: $forbidden (do not use /opt installations in production)" >&2
  fi
done

[[ "$DRAIN_SECONDS" =~ ^[1-9][0-9]*$ ]] || { echo "Invalid drain timeout" >&2; exit 1; }
if [[ -n "$BACKUP_DIR" ]]; then
  [[ ! -e "$BACKUP_DIR" && ! -L "$BACKUP_DIR" ]] || { echo "BACKUP FAILED: use a fresh directory" >&2; exit 1; }
  "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" | grep -qx true
fi

# Match backup-stack's caller override, then canonical dotenv, then default.
# Parse a literal path only. Never source deployment credentials as shell code.
lock_dir="${LOCAL_STAGING_PARENT:-}"
if [[ -z "$lock_dir" ]]; then
  lock_dir=$(python3 -B - "$ENV_FILE" <<'PY'
import re
import shlex
import sys

path = ""
with open(sys.argv[1]) as source:
    for line in source:
        match = re.match(r"^\s*(?:export\s+)?LOCAL_STAGING_PARENT=(.*)$", line)
        if not match:
            continue
        raw = match[1].strip()
        try:
            values = shlex.split(raw, comments=True)
        except ValueError:
            sys.exit("Malformed LOCAL_STAGING_PARENT")
        if len(values) > 1 or any(c in raw for c in ("$", chr(96), "\\", ";", "|", "&", "<", ">")):
            sys.exit("Use a literal absolute LOCAL_STAGING_PARENT")
        path = values[0] if values else ""
print(path or "/var/tmp/rootedops-backups")
PY
)
fi
[[ "$lock_dir" == /* ]] || { echo "Absolute LOCAL_STAGING_PARENT required" >&2; exit 1; }
lock="$lock_dir/.rootedops-backup.lock"
if (( ! DRY_RUN )); then
  mkdir -p "$lock_dir"
  exec 9>>"$lock"
  flock -n 9 || { echo "Backup or deployment in progress" >&2; exit 1; }
elif [[ -f "$lock" ]]; then
  exec 9<"$lock"
  flock -n 9 || { echo "Backup or deployment in progress" >&2; exit 1; }
fi

host=("${SUDO[@]}" "$PYTHON_BIN" -B "$ROOT/scripts/deploy_commerce_release_b.py"
      --repo "$ROOT" --runtime-root "$ROOT" --runtime-user "$RUNTIME_USER"
      --systemd-dir "$SYSTEMD_DIR" --run-dir "$RUN_DIR" --etc-dir "$ETC_DIR")
install_cmd=("${host[@]}" install --dotenv "$ENV_FILE" --in-place-upgrade --roles "${ROLES[@]}")
if (( ! SKIP_SYSTEMD )); then
  if ! plan=$("${install_cmd[@]}" --dry-run --caller-drains-workers); then
    echo "$plan" >&2
    # The reason last, where it is read.
    "$PYTHON_BIN" -B -c 'import json,sys; print("BLOCKED:", ", ".join(json.load(sys.stdin)["blockers"]))' <<<"$plan" >&2 || true
    exit 1
  fi
  echo "$plan"
  active=$("$PYTHON_BIN" -B -c 'import json,sys; print("\n".join(json.load(sys.stdin)["active_services"]))' <<<"$plan")
  "${SUDO[@]}" test -f "$RECEIVER_CONFIG"
fi
if (( ! SKIP_INBOX_SCHEMA )); then
  schema_cmd=("${SUDO[@]}" "$PYTHON_BIN" -B "$ROOT/scripts/commerce_inbox_schema.py"
              --dotenv "$ENV_FILE" --receiver-config "$RECEIVER_CONFIG" --database "$INBOX_DB"
              --operator-env "$OPERATOR_ENV")
  "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" | grep -qx true
  "${schema_cmd[@]}" --check-only
fi

postage_grants() {
  "${DOCKER[@]}" exec -i "$MP_CONTAINER" sh -c '
    psql -X -v ON_ERROR_STOP=1 -v "accounting_role=$2" ${3:+-v check_only=1} -U "${POSTGRES_USER:-postgres}" -d "$1"
  ' _ "$MP_DB" "$POSTAGE_ROLE" ${1:+"$1"} < "$ROOT/config/commerce-postage-grants.sql"
}
if (( APPLY_POSTAGE_GRANTS )); then
  postage_grants check
fi
if (( DRY_RUN )); then
  echo "DEPLOY_COMMERCE_PREFLIGHT_OK"
  exit 0
fi

mutating=0
paused=()
# Timers that this script stopped and has not started again. A failed upgrade keeps the list, so the next
# successful run restores them. On an enrolled host the list is also kept outside /run before the first change, so
# that a reboot in the middle of an upgrade does not start these timers either.
PAUSED_FILE="$RUN_DIR/commerce-deploy-paused-timers"
keep_paused() {
  if [[ "$SYSTEMD_DIR" == /etc/systemd/system ]] && (( ! SKIP_SYSTEMD )) && [[ -n "${host[*]:-}" ]]; then
    "${host[@]}" deployment-timers --set "$@" >/dev/null
  fi
}
held=()
resume_timers() {
  local timer failed=0
  for timer in ${paused[@]+"${paused[@]}"}; do
    # An operator may have held or revoked a component meanwhile: that removed it from the list.
    if "${SUDO[@]}" test -f "$PAUSED_FILE" && ! "${SUDO[@]}" grep -Fxq "$timer" "$PAUSED_FILE"; then
      held+=("$timer"); continue
    fi
    "${SUDO[@]}" systemctl start "$timer" && systemctl is-active --quiet "$timer" || failed=1
  done
  return "$failed"
}
cleanup() {
  local rc=$?
  trap - EXIT
  if (( ! mutating )); then
    { resume_timers && "${SUDO[@]}" rm -f "$PAUSED_FILE"; } || rc=1
  elif (( rc != 0 )); then
    # A late verification failure may follow a partially successful resume.
    for timer in ${paused[@]+"${paused[@]}"}; do
      "${SUDO[@]}" systemctl stop "$timer" || echo "URGENT: verify timer stopped: $timer" >&2
    done
    echo "PARTIAL INSTALL: keep workers fenced. Previously active timers: ${paused[*]:-none}" >&2
    echo "Inspect schema, grants, units and projections against the verified backup. Repair or roll back, then run the upgrade again: it starts the listed timers when it succeeds. Customer emails stay paused until then." >&2
  fi
  exit "$rc"
}
if (( ! SKIP_SYSTEMD )) && [[ "$SYSTEMD_DIR" == /etc/systemd/system ]]; then
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  workers=(rootedops-order-admission rootedops-stock-publisher rootedops-commerce-notifications rootedops-woo-scheduler dank-usps-label@production dank-usps-tracking@production)
  waiting=$("${SUDO[@]}" cat "$PAUSED_FILE" 2>/dev/null || true)
  if [[ -n "${host[*]:-}" ]]; then
    waiting+=$'\n'$("${host[@]}" deployment-timers | "$PYTHON_BIN" -B -c 'import json,sys; print("\n".join(json.load(sys.stdin)["timers"]))')
  fi
  for base in "${workers[@]}"; do
    if grep -Fxq "$base.timer" <<<"$active" || grep -Fxq "$base.timer" <<<"$waiting"; then
      paused+=("$base.timer")
    fi
  done
  if (( ${#paused[@]} )); then
    # Not install(1): newer versions cannot replace an existing file from standard input.
    printf '%s\n' "${paused[@]}" | "${SUDO[@]}" tee "$PAUSED_FILE" >/dev/null
  fi
  for base in "${workers[@]}"; do
    if grep -Fxq "$base.timer" <<<"$active"; then
      "${SUDO[@]}" systemctl stop "$base.timer"
    fi
  done
  deadline=$((SECONDS + DRAIN_SECONDS))
  for base in "${workers[@]}"; do
    while :; do
      state=$(systemctl show "$base.service" -p ActiveState --value)
      case "$state" in
        inactive) break ;;
        active|activating|deactivating)
          (( SECONDS < deadline )) || { echo "Worker drain timeout: $base" >&2; exit 1; }
          sleep 1 ;;
        *) echo "Worker failed or unknown: $base" >&2; exit 1 ;;
      esac
    done
    [[ $(systemctl show "$base.service" -p Result --value) == success ]] || exit 1
  done
  echo "SCHEDULED_WORKERS_DRAINED"
fi
if [[ -n "$BACKUP_DIR" ]]; then
  echo "==> [2/6] Creating verified private backup"
    if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" 2>/dev/null | grep -qx true; then
      echo "BACKUP FAILED: inbox PostgreSQL container is not running: $INBOX_CONTAINER" >&2
      exit 1
    fi
    umask 077
    mkdir -p "$(dirname "$BACKUP_DIR")"
    mkdir -m 0700 "$BACKUP_DIR"
    chmod 0700 "$BACKUP_DIR"
    dump_path="$BACKUP_DIR/${INBOX_DB}.dump"
    "${DOCKER[@]}" exec "$INBOX_CONTAINER" sh -c 'pg_dump -Fc -U "${POSTGRES_USER:-postgres}" -d "$1"' _ "$INBOX_DB" </dev/null > "$dump_path"
    if [[ ! -s "$dump_path" ]]; then
      echo "BACKUP FAILED: empty database dump at $dump_path" >&2
      exit 1
    fi
    "${DOCKER[@]}" exec -i "$INBOX_CONTAINER" pg_restore --list < "$dump_path" >/dev/null
    echo "  BACKED_UP_AND_VERIFIED: $dump_path ($(wc -c < "$dump_path") bytes)"
    cp -a "$ENV_FILE" "$BACKUP_DIR/rootedops.env"
    chmod 0600 "$BACKUP_DIR/rootedops.env"
    if "${SUDO[@]}" test -f "$RECEIVER_CONFIG"; then
      "${SUDO[@]}" cat "$RECEIVER_CONFIG" > "$BACKUP_DIR/$(basename "$RECEIVER_CONFIG")"
      chmod 0600 "$BACKUP_DIR/$(basename "$RECEIVER_CONFIG")"
    fi
    (
      cd "$BACKUP_DIR"
      rm -f SHA256SUMS
      sha256sum * > SHA256SUMS
      sha256sum -c SHA256SUMS >/dev/null
    )
    echo "  BACKUP_CHECKSUMS_OK: $BACKUP_DIR/SHA256SUMS"
fi
if (( ! SKIP_INBOX_SCHEMA )); then
  echo "==> [3/6] Preparing inbox"
  keep_paused ${paused[@]+"${paused[@]}"}
  mutating=1
  "${schema_cmd[@]}"
    if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" 2>/dev/null | grep -qx true; then
      echo "GRANT VERIFICATION FAILED: inbox container not running: $INBOX_CONTAINER" >&2
      exit 1
    fi
    grant_check="$("${DOCKER[@]}" exec "$INBOX_CONTAINER" sh -c '
      psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "$1" -Atc "
        SELECT
          (to_regclass('\''public.commerce_delivery'\'') IS NOT NULL)
          AND (NOT has_table_privilege('\''commerce_status_reader'\'', '\''public.commerce_delivery'\'', '\''INSERT, UPDATE, DELETE, TRUNCATE'\''))
          AND has_function_privilege('\''commerce_status_reader'\'', '\''public.commerce_operator_record_decision(jsonb)'\'', '\''EXECUTE'\'')
          AND has_function_privilege('\''commerce_status_reader'\'', '\''public.commerce_operator_requeue_delivery(text,text,text,text,text)'\'', '\''EXECUTE'\'');
      "
    ' _ "$INBOX_DB" </dev/null)"
    if [[ "$grant_check" != "t" ]]; then
      echo "SECURITY ERROR: restricted grant verification failed on $INBOX_DB/public.commerce_delivery (result=$grant_check)" >&2
      exit 1
    fi
    echo "  INBOX_SCHEMA_AND_GRANTS_OK: public.commerce_delivery write_restricted=true decision_rpc_execute=true"
fi
if (( APPLY_POSTAGE_GRANTS )); then
  echo "==> [4/6] Applying postage grants"
  keep_paused ${paused[@]+"${paused[@]}"}
  mutating=1
  postage_grants
  echo "POSTAGE_GRANTS_OK"
fi
if (( ! SKIP_SYSTEMD )); then
  echo "==> [5/6] Installing commerce units and projections"
  keep_paused ${paused[@]+"${paused[@]}"}
  mutating=1
  "${install_cmd[@]}"
  if [[ "$SYSTEMD_DIR" == /etc/systemd/system ]]; then
    "${SUDO[@]}" systemctl daemon-reload
    for unit in rootedops-order-operator.service rootedops-order-receiver.service rootedops-checkout-tax.service; do
      if grep -Fxq "$unit" <<<"$active"; then
        "${SUDO[@]}" systemctl try-restart "$unit"
        systemctl is-active --quiet "$unit"
      fi
    done
  fi
  echo "==> [6/6] Checking installation before restoring schedules"
  "${host[@]}" accept --config "$RECEIVER_CONFIG"
  resume_timers
  if [[ "$SYSTEMD_DIR" == /etc/systemd/system ]]; then
    after=$("${install_cmd[@]}" --dry-run --caller-drains-workers)
    "$PYTHON_BIN" -B -c '
import json,sys
before, after = map(json.loads, sys.argv[1:3])
resumed, held = set(sys.argv[3].split()), set(sys.argv[4].split())
def state(plan):
    return {u for u in plan["active_services"] if u.endswith((".timer", ".socket")) or u in
            ("rootedops-order-operator.service", "rootedops-order-receiver.service", "rootedops-checkout-tax.service")}
# An endpoint that an interrupted upgrade had stopped is running again now.
resumed |= set((before.get("runtime_settings") or {}).get("endpoints_to_start", []))
if (state(before) | resumed) - held != state(after) or not held and before["authorization_markers"] != after["authorization_markers"]:
    sys.exit("Deployment changed service or authorization state")
' "$plan" "$after" "${paused[*]:-}" "${held[*]:-}"
  fi
  # Only now is the upgrade complete: until here a failure or a reboot leaves these timers off, and a repeat starts them.
  "${SUDO[@]}" rm -f "$PAUSED_FILE"
  keep_paused
fi
echo "DEPLOY_COMMERCE_OK: root=$ROOT rev=${REV:0:12}"

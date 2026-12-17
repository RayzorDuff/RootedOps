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
  --dry-run                   Preview steps without mutating database or systemd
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
  SUDO=()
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
  POSTAGE_ROLE="$("${SUDO[@]}" "$PYTHON_BIN" "$ROOT/scripts/commerce_postage_role.py" \
    --dotenv "$ENV_FILE" --database "$MP_DB")"
  if [[ ! "$POSTAGE_ROLE" =~ ^[a-z_][a-z0-9_]{0,62}$ ]]; then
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

if [[ -n "$BACKUP_DIR" ]]; then
  echo "==> [2/6] Creating and verifying private pre-upgrade backup in $BACKUP_DIR"
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would dump $INBOX_CONTAINER/$INBOX_DB (verified via pg_restore --list), copy dotenv & operator config, and verify SHA256SUMS"
  else
    if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" 2>/dev/null | grep -qx true; then
      echo "BACKUP FAILED: inbox PostgreSQL container is not running: $INBOX_CONTAINER" >&2
      exit 1
    fi
    umask 077
    mkdir -p "$BACKUP_DIR"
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
else
  echo "==> [2/6] Backup skipped (pass --backup-dir PATH to capture verified pre-upgrade dumps)"
fi

if (( SKIP_INBOX_SCHEMA )); then
  echo "==> [3/6] Additive commerce inbox schema skipped (--skip-inbox-schema)"
else
  echo "==> [3/6] Applying additive commerce inbox schema and verifying restricted grants"
  if ! "${SUDO[@]}" test -f "$RECEIVER_CONFIG"; then
    echo "Receiver/operator config not found: $RECEIVER_CONFIG" >&2
    exit 1
  fi
  schema_cmd=(
    "$PYTHON_BIN" "$ROOT/scripts/commerce_inbox_schema.py"
    --dotenv "$ENV_FILE"
    --receiver-config "$RECEIVER_CONFIG"
  )
  if [[ -n "$OPERATOR_ENV" ]] && "${SUDO[@]}" test -f "$OPERATOR_ENV"; then
    schema_cmd+=(--operator-env "$OPERATOR_ENV")
  fi
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would run ${schema_cmd[*]}"
    echo "  DRY_RUN: would verify commerce_status_reader has zero write grants on public.commerce_delivery and EXECUTE on commerce_operator_record_decision(jsonb)"
  else
    "${SUDO[@]}" "${schema_cmd[@]}"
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
fi

if (( APPLY_POSTAGE_GRANTS )); then
  echo "==> [4/6] Applying idempotent postage accounting grants to $MP_CONTAINER/$MP_DB"
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would apply $ROOT/config/commerce-postage-grants.sql for role $POSTAGE_ROLE"
  else
    if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$MP_CONTAINER" 2>/dev/null | grep -qx true; then
      echo "POSTAGE GRANTS FAILED: MP container not running: $MP_CONTAINER" >&2
      exit 1
    fi
    "${DOCKER[@]}" exec -i "$MP_CONTAINER" sh -c \
      'psql -X -v ON_ERROR_STOP=1 -v "accounting_role=$2" -U "${POSTGRES_USER:-postgres}" -d "$1"' _ "$MP_DB" "$POSTAGE_ROLE" \
      < "$ROOT/config/commerce-postage-grants.sql"
    echo "  POSTAGE_GRANTS_OK"
  fi
else
  echo "==> [4/6] Postage accounting grants skipped (pass --apply-postage-grants when updating MP postage role)"
fi

if (( SKIP_SYSTEMD )); then
  echo "==> [5/6] Systemd installation skipped (--skip-systemd)"
  echo "==> [6/6] Systemd acceptance verification skipped (--skip-systemd)"
else
  echo "==> [5/6] Staging canonical systemd units and refreshing role-scoped runtime projections"
  ACTIVE_BEFORE=()
  if [[ "$SYSTEMD_DIR" == "/etc/systemd/system" ]]; then
    for unit in rootedops-order-operator.service rootedops-order-receiver.service rootedops-checkout-tax.service; do
      if systemctl is-active --quiet "$unit" 2>/dev/null; then
        ACTIVE_BEFORE+=("$unit")
      fi
    done
  fi
  install_cmd=(
    "$PYTHON_BIN" "$ROOT/scripts/deploy_commerce_release_b.py"
    --repo "$ROOT"
    --runtime-root "$ROOT"
    --runtime-user "$RUNTIME_USER"
    --systemd-dir "$SYSTEMD_DIR"
    --run-dir "$RUN_DIR"
    --etc-dir "$ETC_DIR"
    install
    --dotenv "$ENV_FILE"
    --in-place-upgrade
    --roles "${ROLES[@]}"
  )
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would run ${install_cmd[*]}"
    echo "  DRY_RUN: already-active services to restart after reload: ${ACTIVE_BEFORE[*]:-<none>}"
  else
    "${SUDO[@]}" "${install_cmd[@]}"
    if [[ "$SYSTEMD_DIR" == "/etc/systemd/system" ]]; then
      "${SUDO[@]}" systemctl daemon-reload
      for unit in "${ACTIVE_BEFORE[@]}"; do
        echo "  Restarting previously active service: $unit"
        "${SUDO[@]}" systemctl restart "$unit"
        systemctl is-active --quiet "$unit"
      done
    fi
  fi

  echo "==> [6/6] Running fail-closed deployment acceptance verification"
  accept_cmd=(
    "$PYTHON_BIN" "$ROOT/scripts/deploy_commerce_release_b.py"
    --repo "$ROOT"
    --runtime-root "$ROOT"
    --runtime-user "$RUNTIME_USER"
    --systemd-dir "$SYSTEMD_DIR"
    --run-dir "$RUN_DIR"
    --etc-dir "$ETC_DIR"
    accept
    --config "$RECEIVER_CONFIG"
  )
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would run ${accept_cmd[*]}"
  else
    "${SUDO[@]}" "${accept_cmd[@]}"
  fi
fi

echo "DEPLOY_COMMERCE_OK: root=$ROOT rev=${REV:0:12}"

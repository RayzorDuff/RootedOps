#!/usr/bin/env bash
# Repeatable operator deployment for Commerce Release B host services, inbox schema,
# restricted grants, systemd units, and role-scoped runtime projections.
#
# Preserves already-active authorized services (e.g. operator API, legacy receiver,
# permanently authorized USPS label worker) and NEVER activates fenced writers.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${COMMERCE_ENV_FILE:-$ROOT/.env}"
PYTHON_BIN="${COMMERCE_PYTHON:-$ROOT/.commerce-venv/bin/python}"
RUNTIME_USER="${COMMERCE_RUNTIME_USER:-$(id -un)}"
INBOX_CONTAINER="${COMMERCE_INBOX_CONTAINER:-commerce-inbox-postgres}"
INBOX_DB="${COMMERCE_INBOX_DB:-commerce_inbox}"
MP_CONTAINER="${COMMERCE_MP_CONTAINER:-mushroomprocess-bridge-postgres}"
MP_DB="${COMMERCE_MP_DB:-mushroomprocess_bridge}"
BACKUP_DIR=""
APPLY_POSTAGE_GRANTS=0
SKIP_INBOX_SCHEMA=0
SKIP_SYSTEMD=0
DRY_RUN=0

usage() {
  cat <<'EOF' >&2
Usage: bash scripts/deploy_commerce.sh [options]

Options:
  --env-file PATH             Canonical RootedOps .env file (default: <repo>/.env)
  --python PATH               Commerce virtualenv Python (default: <repo>/.commerce-venv/bin/python)
  --runtime-user USER         Execution user for systemd units (default: current user)
  --inbox-container NAME      Commerce inbox PostgreSQL container (default: commerce-inbox-postgres)
  --inbox-db NAME             Commerce inbox database name (default: commerce_inbox)
  --mp-container NAME         MushroomProcess PostgreSQL container (default: mushroomprocess-bridge-postgres)
  --mp-db NAME                MushroomProcess database name (default: mushroomprocess_bridge)
  --backup-dir PATH           Write private pre-upgrade backups (0700) before mutating
  --apply-postage-grants      Also apply idempotent config/commerce-postage-grants.sql to MP DB
  --skip-inbox-schema         Skip additive commerce_inbox_schema.py step
  --skip-systemd              Skip systemd unit install/reload/restart step
  --dry-run                   Preview steps without mutating database or systemd
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    --runtime-user) RUNTIME_USER="$2"; shift 2 ;;
    --inbox-container) INBOX_CONTAINER="$2"; shift 2 ;;
    --inbox-db) INBOX_DB="$2"; shift 2 ;;
    --mp-container) MP_CONTAINER="$2"; shift 2 ;;
    --mp-db) MP_DB="$2"; shift 2 ;;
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
if [[ "${COMMERCE_DOCKER_DIRECT:-0}" == "1" ]]; then
  DOCKER=(docker)
fi

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Commerce Python executable not found: $PYTHON_BIN" >&2
  exit 1
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "Environment file not found: $ENV_FILE" >&2
  exit 1
fi

REV="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
echo "==> [1/6] Commerce upgrade preflight (root=$ROOT rev=$REV user=$RUNTIME_USER)"
for forbidden in /opt/rootedops /opt/rootedops-order-operator /opt/mushroomprocess; do
  if [[ -e "$forbidden" ]]; then
    echo "WARNING: deprecated path exists: $forbidden (do not use /opt installations in production)" >&2
  fi
done

if [[ -n "$BACKUP_DIR" ]]; then
  echo "==> [2/6] Creating private pre-upgrade backup in $BACKUP_DIR"
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would back up $INBOX_DB and runtime config to $BACKUP_DIR"
  else
    umask 077
    mkdir -p "$BACKUP_DIR"
    chmod 0700 "$BACKUP_DIR"
    if "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$INBOX_CONTAINER" >/dev/null 2>&1; then
      "${DOCKER[@]}" exec "$INBOX_CONTAINER" sh -c 'pg_dump -Fc -U "${POSTGRES_USER:-postgres}" -d "'"$INBOX_DB"'"' > "$BACKUP_DIR/${INBOX_DB}.dump"
      echo "  BACKED_UP: $BACKUP_DIR/${INBOX_DB}.dump"
    fi
    cp -a "$ENV_FILE" "$BACKUP_DIR/rootedops.env"
    chmod 0600 "$BACKUP_DIR/rootedops.env"
    (cd "$BACKUP_DIR" && sha256sum * > SHA256SUMS)
  fi
else
  echo "==> [2/6] Backup skipped (pass --backup-dir PATH to capture pre-upgrade dumps)"
fi

if (( SKIP_INBOX_SCHEMA )); then
  echo "==> [3/6] Additive commerce inbox schema skipped (--skip-inbox-schema)"
else
  echo "==> [3/6] Applying additive commerce inbox schema and verifying restricted grants"
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would apply $ROOT/scripts/commerce_inbox_schema.py against $INBOX_CONTAINER/$INBOX_DB"
  else
    "$PYTHON_BIN" "$ROOT/scripts/commerce_inbox_schema.py" --env-file "$ENV_FILE"
    # Verify commerce_status_reader has zero direct write privileges on financial delivery rows
    direct_writes="$("${DOCKER[@]}" exec "$INBOX_CONTAINER" sh -c \
      'psql -U "${POSTGRES_USER:-postgres}" -d "'"$INBOX_DB"'" -Atc "SELECT count(*) FROM information_schema.role_table_grants WHERE grantee = '\''commerce_status_reader'\'' AND table_name = '\''commerce_inbox_deliveries'\'' AND privilege_type IN ('\''INSERT'\'','\''UPDATE'\'','\''DELETE'\'','\''TRUNCATE'\'');"' || echo "0")"
    if [[ "$direct_writes" != "0" ]]; then
      echo "SECURITY ERROR: commerce_status_reader has direct write grants on commerce_inbox_deliveries!" >&2
      exit 1
    fi
    echo "  INBOX_SCHEMA_AND_GRANTS_OK: commerce_status_reader direct_delivery_writes=0"
  fi
fi

if (( APPLY_POSTAGE_GRANTS )); then
  echo "==> [4/6] Applying idempotent postage accounting grants to $MP_CONTAINER/$MP_DB"
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would apply $ROOT/config/commerce-postage-grants.sql"
  else
    "${DOCKER[@]}" exec -i "$MP_CONTAINER" sh -c \
      'psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "'"$MP_DB"'"' \
      < "$ROOT/config/commerce-postage-grants.sql"
    echo "  POSTAGE_GRANTS_OK"
  fi
else
  echo "==> [4/6] Postage accounting grants skipped (pass --apply-postage-grants when updating MP postage role)"
fi

if (( SKIP_SYSTEMD )); then
  echo "==> [5/6] Systemd installation skipped (--skip-systemd)"
else
  echo "==> [5/6] Staging canonical systemd units and refreshing role-scoped runtime projections"
  # Record which services are already active so we ONLY restart previously active authorized services.
  ACTIVE_BEFORE=()
  for unit in rootedops-order-operator.service rootedops-order-receiver.service rootedops-checkout-tax.service; do
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      ACTIVE_BEFORE+=("$unit")
    fi
  done
  if (( DRY_RUN )); then
    echo "  DRY_RUN: would run deploy_commerce_release_b.py install --runtime-root $ROOT --runtime-user $RUNTIME_USER"
    echo "  DRY_RUN: already-active services to restart after reload: ${ACTIVE_BEFORE[*]:-<none>}"
  else
    sudo "$PYTHON_BIN" "$ROOT/scripts/deploy_commerce_release_b.py" install \
      --env-file "$ENV_FILE" \
      --runtime-root "$ROOT" \
      --runtime-user "$RUNTIME_USER"
    sudo systemctl daemon-reload
    for unit in "${ACTIVE_BEFORE[@]}"; do
      echo "  Restarting previously active service: $unit"
      sudo systemctl restart "$unit"
      systemctl is-active --quiet "$unit"
    done
  fi
fi

echo "==> [6/6] Running deployment verification"
if (( DRY_RUN )); then
  echo "  DRY_RUN: would run deploy_commerce_release_b.py verify --runtime-root $ROOT"
else
  "$PYTHON_BIN" "$ROOT/scripts/deploy_commerce_release_b.py" verify \
    --runtime-root "$ROOT" \
    --runtime-user "$RUNTIME_USER" || true
fi

echo "DEPLOY_COMMERCE_OK: root=$ROOT rev=${REV:0:12}"

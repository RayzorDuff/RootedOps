#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck source=volume-tools.sh
source "$SCRIPT_DIR/volume-tools.sh"
COMPOSE_FILE="$REPO_ROOT/docker/docker-compose.yml"
ENV_FILE="$REPO_ROOT/.env"

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 /path/to/backup-directory" >&2
  exit 1
fi

BACKUP_DIR="$(cd "$1" && pwd)"

if [[ ! -d "$BACKUP_DIR" ]]; then
  echo "Backup directory not found: $BACKUP_DIR" >&2
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a

DOCKER_BIN="${DOCKER_BIN:-sudo docker}"
COMPOSE_SH=(sudo docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

log() {
  printf '[%s] %s\n' "$(date '+%F %T')" "$*"
}

restore_volume() {
  local volume_name="$1" archive_name="$2"
  local archive="$BACKUP_DIR/volumes/$archive_name"
  if [[ ! -f "$archive" ]]; then
    log "Skipping missing archive $archive"
    return 0
  fi
  validate_managed_volume_archive "$archive"
  # Targets must already exist and be selected from actual container mounts.
  $DOCKER_BIN volume inspect "$volume_name" >/dev/null
  log "Restoring volume $volume_name from $archive_name"
  $DOCKER_BIN run --rm \
    -v "$volume_name:/volume" \
    -v "$BACKUP_DIR/volumes:/backup:ro" \
    alpine:3.20 \
    sh -lc "rm -rf /volume/* /volume/.[!.]* /volume/..?* 2>/dev/null || true; cd /volume && tar -xzf /backup/$archive_name"
}

restore_mounted_volume() {
  local container="$1" destination="$2" archive_name="$3" actual_volume
  local archive="$BACKUP_DIR/volumes/$archive_name"
  [[ -f "$archive" ]] || { log "Skipping missing archive $archive"; return 0; }
  validate_managed_volume_archive "$archive"
  actual_volume="$(resolve_mounted_volume "$container" "$destination")"
  restore_volume "$actual_volume" "$archive_name"
}

restore_bind_archive() {
  local archive_name="$1" target_parent="$2"
  local archive="$BACKUP_DIR/bind_mounts/$archive_name"
  if [[ ! -f "$archive" ]]; then
    log "Skipping missing archive $archive"
    return 0
  fi
  mkdir -p "$target_parent"
  log "Restoring bind archive $archive_name"
  tar -xzf "$archive" -C "$target_parent"
}

restore_postgres_dump() {
  local dump_file="$1" container="$2" user="$3" db="$4"
  local dump_path="$BACKUP_DIR/db/$dump_file"
  if [[ ! -f "$dump_path" ]]; then
    log "Skipping missing dump $dump_path"
    return 0
  fi
  log "Restoring Postgres dump $dump_file into $container/$db"
  gunzip -c "$dump_path" | $DOCKER_BIN exec -i -e PGPASSWORD="${5:-}" "$container" psql -v ON_ERROR_STOP=1 -U "$user" -d "$db"
}

log "Validating checksums if present"
if [[ -f "$BACKUP_DIR/SHA256SUMS" ]]; then
  (cd "$BACKUP_DIR" && sha256sum -c SHA256SUMS)
fi

# Validate all archives before the first mutation, including empty/malicious tars.
for archive in "$BACKUP_DIR"/volumes/*.tgz; do
  [[ -f "$archive" ]] || continue
  validate_managed_volume_archive "$archive"
done

# Restored data must never meet running commerce workers. This stops them, waits for work in progress and keeps them off,
# also after a reboot, until an operator reviews the data and releases the fence.
log "Fencing commerce workers"
sudo python3 -B "$REPO_ROOT/scripts/deploy_commerce_release_b.py" fence --reason "restore of $(basename "$BACKUP_DIR")"

log "Restoring non-database volumes"
# Optional authentik volumes must be mounted before restoring the database.
# Refuse existing containers: volume restore is destructive, even if stopped.
if [[ -f "$BACKUP_DIR/volumes/authentik_data.tgz" || -f "$BACKUP_DIR/volumes/authentik_certs.tgz" ]]; then
  if [[ ! -f "$BACKUP_DIR/volumes/authentik_data.tgz" || ! -f "$BACKUP_DIR/volumes/authentik_certs.tgz" ]]; then
    echo "Incomplete authentik state archive; refusing partial restore" >&2
    exit 1
  fi
  for container in authentik-server authentik-worker authentik-postgres; do
    if $DOCKER_BIN inspect "$container" >/dev/null 2>&1; then
      echo "Refusing authentik restore over an existing container: $container" >&2
      exit 1
    fi
  done
  "${COMPOSE_SH[@]}" --profile identity up --no-start --no-deps authentik-server authentik-worker
  restore_mounted_volume authentik-server /data authentik_data.tgz
  restore_mounted_volume authentik-worker /certs authentik_certs.tgz
fi
# Optional Omnigent /data volume must be restored onto a clean host without starting the server.
if [[ -f "$BACKUP_DIR/volumes/omnigent_data.tgz" ]]; then
  for container in omnigent omnigent-postgres; do
    if $DOCKER_BIN inspect "$container" >/dev/null 2>&1; then
      echo "Refusing Omnigent restore over an existing container: $container" >&2
      exit 1
    fi
  done
  "${COMPOSE_SH[@]}" --profile omnigent up --no-start --no-deps omnigent
  restore_mounted_volume omnigent /data omnigent_data.tgz
fi
restore_mounted_volume nocodb /usr/app/data nocodb_data.tgz
restore_mounted_volume n8n /home/node/.n8n n8n_data.tgz
restore_mounted_volume appsmith /appsmith-stacks appsmith_stacks.tgz
restore_mounted_volume erpnext-backend /home/frappe/frappe-bench/sites erpnext_sites.tgz
restore_mounted_volume erpnext-backend /home/frappe/frappe-bench/apps erpnext_apps.tgz
restore_mounted_volume erpnext-backend /home/frappe/frappe-bench/logs erpnext_logs.tgz
restore_mounted_volume docker-rootedpsyche-wordpress-1 /var/www/html rootedpsyche-wordpress-html.tgz
restore_mounted_volume erpnext-redis-cache /data erpnext_redis_cache_data.tgz
restore_mounted_volume erpnext-redis-queue /data erpnext_redis_queue_data.tgz


# Scheduling restore is destructive. Run only against a maintenance-window host
# where the appropriate scheduling containers may be stopped. Never start
# services while underlying Postgres/Garage files are being replaced.
restore_scheduling() {
  local -a archives=(
    rootedops-scheduling_tymeslot_data
    rootedops-scheduling_tymeslot_pg
    rallly-selfhosted_db-data
    rallly-selfhosted_garage-meta
    rallly-selfhosted_garage-data
  )
  local volume present=0
  for volume in "${archives[@]}"; do
    if [[ -f "$BACKUP_DIR/volumes/$volume.tgz" ]]; then
      present=$((present+1))
    fi
  done
  if [[ "$present" -eq 0 ]]; then
    log "No scheduling volumes in this backup; skipping scheduling restore"
    return 0
  fi
  if [[ "$present" -ne "${#archives[@]}" || ! -f "$BACKUP_DIR/bind_mounts/rallly-selfhosted-env.tgz" ]]; then
    echo "Incomplete scheduling archive; refusing partial restore" >&2
    return 1
  fi
  log "Stopping scheduling applications for cold restore"
  local container
  for container in rootedops-tymeslot rallly-selfhosted-web-1 rallly-selfhosted-db-1 rallly-selfhosted-garage-1; do
    if $DOCKER_BIN inspect "$container" >/dev/null 2>&1; then
      $DOCKER_BIN stop "$container" >/dev/null
    fi
  done
  for volume in "${archives[@]}"; do
    restore_volume "$volume" "$volume.tgz"
  done
  local rallly_dir="$REPO_ROOT/docker/scheduling/rallly-selfhosted"
  mkdir -p "$rallly_dir"
  restore_bind_archive rallly-selfhosted-env.tgz "$rallly_dir"
  chmod 600 "$rallly_dir/.env"
  log "Scheduling data restored, services intentionally stopped."
  log "Verify .env and the upstream Rallly checkout, then start with:"
  log "  cd $rallly_dir && sudo ./rallly.sh start"
  log "  cd $REPO_ROOT && sudo docker compose --env-file .env -p rootedops-scheduling -f docker/scheduling/tymeslot.compose.yml up -d"
}

restore_scheduling

log "Restoring bind-mounted content"
restore_bind_archive documenso-certs.tgz "$REPO_ROOT/documenso"
restore_bind_archive listmonk.tgz "$REPO_ROOT"
restore_bind_archive nginx.tgz "$REPO_ROOT"
restore_bind_archive minecraft-bedrock.tgz "$REPO_ROOT/minecraft"

log "Starting database containers only"
"${COMPOSE_SH[@]}" up -d signaturegate-postgres mushroomprocess-bridge-postgres listmonk-postgres nocodb-meta-postgres documenso-postgres erpnext-db

log "Waiting briefly for databases to become ready"
sleep 20

restore_postgres_dump signaturegate-postgres.sql.gz signaturegate-postgres "$SIG_DB_USER" "$SIG_DB_NAME" "$SIG_DB_PASSWORD"
restore_postgres_dump mushroomprocess-bridge-postgres.sql.gz mushroomprocess-bridge-postgres "$MP_BRIDGE_DB_USER" "$MP_BRIDGE_DB_NAME" "$MP_BRIDGE_DB_PASSWORD"
restore_postgres_dump listmonk-postgres.sql.gz listmonk-postgres "$LISTMONK_DB_USER" "$LISTMONK_DB_NAME" "$LISTMONK_DB_PASSWORD"
restore_postgres_dump nocodb-meta-postgres.sql.gz nocodb-meta-postgres "$NC_DB_USER" "$NC_DB_NAME" "$NC_DB_PASSWORD"
restore_postgres_dump documenso-postgres.sql.gz documenso-postgres "$DOCUMENSO_DB_USER" "$DOCUMENSO_DB_NAME" "$DOCUMENSO_DB_PASSWORD"

# Restore authentik only on a clean identity installation; never overwrite
# a running identity provider. Restore its SQL BEFORE starting server/worker.
# The matching /data and /certs volumes are restored above via the manifest.
if [[ -f "$BACKUP_DIR/db/authentik-postgres.sql.gz" ]]; then
  : "${ROOTEDOPS_AUTHENTIK_SECRET_KEY:?authentik signing key required for restore}"
  : "${ROOTEDOPS_AUTHENTIK_DB_PASSWORD:?authentik database password required for restore}"
  if $DOCKER_BIN inspect authentik-postgres >/dev/null 2>&1; then
    echo "Refusing authentik restore onto an existing container; use a clean restore host" >&2
    exit 1
  fi
  "${COMPOSE_SH[@]}" --profile identity up -d --no-deps authentik-postgres
  for i in $(seq 1 60); do
    if $DOCKER_BIN exec -e PGPASSWORD="$ROOTEDOPS_AUTHENTIK_DB_PASSWORD" authentik-postgres pg_isready -U authentik -d authentik >/dev/null 2>&1; then
      break
    fi
    if [[ "$i" == 60 ]]; then echo "authentik database did not become ready" >&2; exit 1; fi
    sleep 2
  done
  restore_postgres_dump authentik-postgres.sql.gz authentik-postgres authentik authentik "$ROOTEDOPS_AUTHENTIK_DB_PASSWORD"
  log "authentik restored; start identity profile after validating restored secret key and certificates"
fi

# Restore MailFlow only on a new host; this dump contains user accounts,
# OAuth tokens, email credentials and rules. Never import over live mailflow.
if [[ -f "$BACKUP_DIR/db/mailflow-postgres.sql.gz" ]]; then
  : "${MAILFLOW_ENCRYPTION_KEY:?MailFlow encryption key needed for restored credentials}"
  : "${MAILFLOW_DB_PASSWORD:?MailFlow DB password required}"
  if $DOCKER_BIN inspect mailflow-postgres >/dev/null 2>&1; then
    echo "Refusing MailFlow database restore onto an existing container; use a fresh restore host" >&2
    exit 1
  fi
  "${COMPOSE_SH[@]}" --profile mail up -d --no-deps mailflow-postgres
  for i in $(seq 1 60); do
    if $DOCKER_BIN exec -e PGPASSWORD="$MAILFLOW_DB_PASSWORD" mailflow-postgres pg_isready -U mailflow -d mailflow >/dev/null 2>&1; then
      break
    fi
    if [[ "$i" == 60 ]]; then echo "MailFlow PostgreSQL did not become ready" >&2; exit 1; fi
    sleep 2
  done
  restore_postgres_dump mailflow-postgres.sql.gz mailflow-postgres mailflow mailflow "$MAILFLOW_DB_PASSWORD"
  $DOCKER_BIN exec -i -e PGPASSWORD="$MAILFLOW_DB_PASSWORD" mailflow-postgres \
    psql -v ON_ERROR_STOP=1 -U mailflow -d mailflow < "$REPO_ROOT/scripts/mailflow_restore_transient.sql"
  log "MailFlow database restored; transient sessions/state cleared; start with --profile mail after verifying secrets"
fi

# Restore Omnigent only on a clean host; never overwrite a live Omnigent database
# or automatically start the server/runners.
if [[ -f "$BACKUP_DIR/db/omnigent-postgres.sql.gz" ]]; then
  : "${OMNIGENT_DB_PASSWORD:?Omnigent DB password required for restore}"
  if $DOCKER_BIN inspect omnigent-postgres >/dev/null 2>&1; then
    echo "Refusing Omnigent database restore onto an existing container; use a fresh restore host" >&2
    exit 1
  fi
  "${COMPOSE_SH[@]}" --profile omnigent up -d --no-deps omnigent-postgres
  for i in $(seq 1 60); do
    if $DOCKER_BIN exec -e PGPASSWORD="$OMNIGENT_DB_PASSWORD" omnigent-postgres pg_isready -U omnigent -d omnigent >/dev/null 2>&1; then
      break
    fi
    if [[ "$i" == 60 ]]; then echo "Omnigent PostgreSQL did not become ready" >&2; exit 1; fi
    sleep 2
  done
  restore_postgres_dump omnigent-postgres.sql.gz omnigent-postgres omnigent omnigent "$OMNIGENT_DB_PASSWORD"
  $DOCKER_BIN stop omnigent-postgres >/dev/null
  log "Omnigent database restored and stopped; configure isolated identities before starting --profile omnigent"
fi

if [[ -f "$BACKUP_DIR/db/erpnext-all-databases.sql.gz" ]]; then
  log "Restoring MariaDB dump into erpnext-db"
  gunzip -c "$BACKUP_DIR/db/erpnext-all-databases.sql.gz" | \
    $DOCKER_BIN exec -i -e MARIADB_ROOT_PASSWORD="$ERPNEXT_DB_ROOT_PASSWORD" erpnext-db \
      sh -lc 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"'
fi

if [[ -f "$BACKUP_DIR/db/rootedpsyche-wordpress-all-databases.sql.gz" ]]; then
  log "Starting WordPress MariaDB for restore"
  sudo docker compose --env-file "$ENV_FILE" -f "$REPO_ROOT/docker/docker-compose.wordpress.yml" up -d rootedpsyche-wordpress-db
  log "Waiting for WordPress MariaDB readiness"
  for i in $(seq 1 60); do
    if $DOCKER_BIN exec -e MARIADB_ROOT_PASSWORD="$ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD" docker-rootedpsyche-wordpress-db-1 \
      sh -lc 'mariadb-admin ping -uroot -p"$MARIADB_ROOT_PASSWORD" --silent' >/dev/null 2>&1; then
      break
    fi
    if [[ "$i" == 60 ]]; then echo "WordPress MariaDB did not become ready" >&2; exit 1; fi
    sleep 2
  done
  log "Restoring WordPress MariaDB dump"
  gunzip -c "$BACKUP_DIR/db/rootedpsyche-wordpress-all-databases.sql.gz" | \
    $DOCKER_BIN exec -i -e MARIADB_ROOT_PASSWORD="$ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD" docker-rootedpsyche-wordpress-db-1 \
      sh -lc 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"'
fi

if [[ -f "$BACKUP_DIR/db/erpnext-all-databases.sql.gz" ]]; then
  # A restored site_config may hold another or an incomplete public URL.
  if [[ -n "${ERPNEXT_PUBLIC_URL:-}" && -n "${ERPNEXT_SITE_NAME:-}" ]]; then
    log "Normalizing the restored ERPNext public URL"
    public_origin="$(python3 -B "$REPO_ROOT/scripts/erpnext_public_url.py" origin --env-file "$ENV_FILE")"
    public_code="$(python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import erpnext_public_url as u; print(u.SET_IN_FILE)' "$REPO_ROOT/scripts")"
    "${COMPOSE_SH[@]}" run --rm --no-deps -T --entrypoint python3 erpnext-backend -c "$public_code" "$ERPNEXT_SITE_NAME" "$public_origin"
  else
    echo "WARNING: ERPNEXT_PUBLIC_URL or ERPNEXT_SITE_NAME is unset; check host_name before use." >&2
  fi
fi

log "Restore complete. Start the full stack with:"
echo "sudo docker compose --env-file $ENV_FILE -f $COMPOSE_FILE up -d"

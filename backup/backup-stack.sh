#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# When executing reviewed code from a separate checkout, read operational host
# payloads from the production source tree rather than staging placeholders.
BACKUP_SOURCE_ROOT="${BACKUP_SOURCE_ROOT:-$REPO_ROOT}"
# Command-line staging controls must retain priority over the sourced private
# .env. This matters for both SKIP_BACKUP_PRUNE and safe image-only preflight.
REQUESTED_BACKUP_QUIESCE_MODE="${BACKUP_QUIESCE_MODE-}"
REQUESTED_SKIP_BACKUP_PRUNE="${SKIP_BACKUP_PRUNE-}"
REQUESTED_BACKUP_IMAGE_PLAN_ONLY="${BACKUP_IMAGE_PLAN_ONLY-}"
REQUESTED_BACKUP_PREFLIGHT_ONLY="${BACKUP_PREFLIGHT_ONLY-}"
REQUESTED_REMOTE_OVERRIDE="${BACKUP_REMOTE_ROOT_OVERRIDE-}"
REQUESTED_PREFIX_OVERRIDE="${BACKUP_PREFIX_OVERRIDE-}"
REQUESTED_STAGING_PARENT="${LOCAL_STAGING_PARENT-}"
[[ -d "$BACKUP_SOURCE_ROOT" ]] || { echo "Missing BACKUP_SOURCE_ROOT" >&2; exit 1; }
# shellcheck source=volume-tools.sh
source "$SCRIPT_DIR/volume-tools.sh"
COMPOSE_FILE="$REPO_ROOT/docker/docker-compose.yml"
ENV_FILE="$REPO_ROOT/.env"
TEST_DEPLOYMENT="${BACKUP_TEST_DEPLOYMENT:-}"
if [[ -n "${BACKUP_TEST_FAIL_GROUP:-}" && -z "$TEST_DEPLOYMENT" ]]; then
  echo "Failure injection requires an isolated test deployment" >&2; exit 1
fi
CAPTURE_ARGS=()
RALLLY_ENV="$BACKUP_SOURCE_ROOT/docker/scheduling/rallly-selfhosted/.env"
TYMESLOT_COMPOSE="$REPO_ROOT/docker/scheduling/tymeslot.compose.yml"
if [[ -n "$TEST_DEPLOYMENT" ]]; then
  [[ "$TEST_DEPLOYMENT" == /* ]] || { echo "Test deployment must be absolute" >&2; exit 1; }
  python3 "$REPO_ROOT/scripts/recovery_bundle.py" test-profile "$TEST_DEPLOYMENT"
  ENV_FILE="$TEST_DEPLOYMENT/.env"
  COMPOSE_FILE="$TEST_DEPLOYMENT/core.yml"
  RALLLY_ENV="$TEST_DEPLOYMENT/rallly/.env"
  TYMESLOT_COMPOSE="$TEST_DEPLOYMENT/tymeslot.yml"
  CAPTURE_ARGS=(--test-deployment "$TEST_DEPLOYMENT")
  [[ "${SKIP_BACKUP_PRUNE:-}" == true ]] || { echo "Test capture requires SKIP_BACKUP_PRUNE=true" >&2; exit 1; }
  [[ "${BACKUP_PREFIX_OVERRIDE:-}" =~ ^test3-(global|grouped)(-[a-z0-9-]+)?$ ]] || { echo "Explicit test3 backup prefix required" >&2; exit 1; }
  python3 - "$BACKUP_REMOTE_ROOT_OVERRIDE" <<'PYDEST'
import pathlib,sys
value=sys.argv[1]
if not value.startswith(':local:/'):
    raise SystemExit('Test capture supports only an explicit local destination')
path=pathlib.Path(value[len(':local:'):])
if 'test3-backups' not in path.parts or str(path.resolve()) != str(path):
    raise SystemExit('Canonical dedicated test3-backups destination required')
PYDEST
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing $ENV_FILE" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
[[ -z "$REQUESTED_BACKUP_QUIESCE_MODE" ]] || BACKUP_QUIESCE_MODE="$REQUESTED_BACKUP_QUIESCE_MODE"
[[ -z "$REQUESTED_SKIP_BACKUP_PRUNE" ]] || SKIP_BACKUP_PRUNE="$REQUESTED_SKIP_BACKUP_PRUNE"
[[ -z "$REQUESTED_BACKUP_IMAGE_PLAN_ONLY" ]] || BACKUP_IMAGE_PLAN_ONLY="$REQUESTED_BACKUP_IMAGE_PLAN_ONLY"
# Command line only: a value left in .env would turn every scheduled backup into a no-op
# that exits 0, or cancel a requested check and interrupt services.
BACKUP_PREFLIGHT_ONLY="$REQUESTED_BACKUP_PREFLIGHT_ONLY"

[[ -z "$REQUESTED_REMOTE_OVERRIDE" ]] || BACKUP_REMOTE_ROOT_OVERRIDE="$REQUESTED_REMOTE_OVERRIDE"
[[ -z "$REQUESTED_PREFIX_OVERRIDE" ]] || BACKUP_PREFIX_OVERRIDE="$REQUESTED_PREFIX_OVERRIDE"
[[ -z "$REQUESTED_STAGING_PARENT" ]] || LOCAL_STAGING_PARENT="$REQUESTED_STAGING_PARENT"
TIMESTAMP="$(date +%Y%m%d-%H%M%S)"
PRODUCTION_BACKUP_PREFIX="${BACKUP_PREFIX:-rootedops}"
BACKUP_PREFIX="${BACKUP_PREFIX_OVERRIDE:-$PRODUCTION_BACKUP_PREFIX}"
LOCAL_STAGING_PARENT="${LOCAL_STAGING_PARENT:-/var/tmp/rootedops-backups}"
RCLONE_REMOTE="${RCLONE_REMOTE:-signaturegate-gdrive-free}"
PRODUCTION_REMOTE_BACKUP_ROOT="${REMOTE_BACKUP_ROOT:-${RCLONE_REMOTE}:SignatureGateBackups}"
REMOTE_BACKUP_ROOT="${BACKUP_REMOTE_ROOT_OVERRIDE:-$PRODUCTION_REMOTE_BACKUP_ROOT}"
REMOTE_PREFIX_PATH="${REMOTE_BACKUP_ROOT%/}/${BACKUP_PREFIX}"
DOCKER_BIN="${DOCKER_BIN:-sudo docker}"
# Optional explicit path to the rclone config used by unattended backups.
# Rclone may otherwise select a different config for each Unix user.
RCLONE_CONFIG_FILE="${RCLONE_CONFIG_FILE:-}"
MINECRAFT_BEDROCK_DATA_PATH="${MINECRAFT_BEDROCK_DATA_PATH:-$BACKUP_SOURCE_ROOT/minecraft/bedrock}"
if [[ "$MINECRAFT_BEDROCK_DATA_PATH" != /* ]]; then
  MINECRAFT_BEDROCK_DATA_PATH="$BACKUP_SOURCE_ROOT/${MINECRAFT_BEDROCK_DATA_PATH#./}"
fi
MINECRAFT_BACKUP_STOP_CONTAINER="${MINECRAFT_BACKUP_STOP_CONTAINER:-true}"
KEEP_DAILY_DAYS="${KEEP_DAILY_DAYS:-7}"
# Staged code may operate on the live Docker host, but it MUST use a distinct
# remote prefix and must not run retention. Preserve the shared host lock.
if [[ "$BACKUP_SOURCE_ROOT" != "$REPO_ROOT" ]]; then
  [[ "$BACKUP_SOURCE_ROOT" == /* ]] || { echo "Staged BACKUP_SOURCE_ROOT must be absolute" >&2; exit 1; }
  [[ -n "${BACKUP_REMOTE_ROOT_OVERRIDE:-}" ]] || { echo "Staged backup requires BACKUP_REMOTE_ROOT_OVERRIDE" >&2; exit 1; }
  [[ "${SKIP_BACKUP_PRUNE:-false}" == true ]] || { echo "Staged backups require SKIP_BACKUP_PRUNE=true" >&2; exit 1; }
  # A staging destination must not nest under the production published prefix,
  # including when the production remote root is custom.
  production_prefix="${PRODUCTION_REMOTE_BACKUP_ROOT%/}/$PRODUCTION_BACKUP_PREFIX"
  case "${REMOTE_PREFIX_PATH%/}/" in
    "${production_prefix%/}/"*) echo "Refusing staging backup inside production prefix" >&2; exit 1 ;;
  esac
fi

mkdir -p "$LOCAL_STAGING_PARENT"
# Cron and manual runs must never overlap while applications are quiesced.
exec 9>"$LOCAL_STAGING_PARENT/.rootedops-backup.lock"
flock -n 9 || { echo "Another RootedOps backup is running" >&2; exit 1; }
LOCAL_STAGE_ROOT="$(mktemp -d "$LOCAL_STAGING_PARENT/${BACKUP_PREFIX}-${TIMESTAMP}-XXXXXX")"
BACKUP_DIR="$LOCAL_STAGE_ROOT/$TIMESTAMP"
LATEST_LINK="$LOCAL_STAGE_ROOT/latest"
# Redacted operational evidence outlives staging, including after a failure.
DIAGNOSTICS_ROOT="${BACKUP_DIAGNOSTICS_DIR:-$LOCAL_STAGING_PARENT/diagnostics}"
BACKUP_DIAGNOSTICS_RUN="$DIAGNOSTICS_ROOT/${LOCAL_STAGE_ROOT##*/}"
mkdir -p "$BACKUP_DIAGNOSTICS_RUN"
export BACKUP_DIAGNOSTICS_RUN DOCKER_BIN
# Set when applications did not verifiably recover: no success marker, no pruning.
RECOVERY_FAILED=0
# Set for runs that capture nothing, and once the successful status is recorded.
NOT_A_BACKUP=0
FINAL_REPORTED=0
health() {
  local action="$1"; shift
  python3 "$REPO_ROOT/scripts/backup_health.py" "$action" "$BACKUP_DIR" "$@"
}

cleanup() {
  if [[ -n "${LOCAL_STAGE_ROOT:-}" && -d "$LOCAL_STAGE_ROOT" ]]; then
    rm -rf "$LOCAL_STAGE_ROOT"
  fi
}
# Application writers and raw database containers are paused for the snapshot.
# If archiving fails, resume them before removing the temporary staging directory.
PAUSED_CONTAINERS=()
source "$SCRIPT_DIR/commerce-timer-fence.sh"
resume_paused_containers() {
  local container index failed=0
  local -a remaining=()
  # Raw databases/cache were stopped last, so resume them before applications.
  for ((index=${#PAUSED_CONTAINERS[@]}-1; index>=0; index--)); do
    container="${PAUSED_CONTAINERS[index]}"
    log "Restarting paused container $container"
    printf '%s\tstart_begin\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
    if ! $DOCKER_BIN start "$container" >/dev/null; then
      echo "Failed to restart $container; backup is not complete" >&2
      remaining+=("$container")
      failed=1
    else
      printf '%s\tstart_end\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
    fi
  done
  PAUSED_CONTAINERS=("${remaining[@]}")
  return "$failed"
}
cleanup_and_resume() {
  local status=$?
  trap - EXIT
  resume_paused_containers || status=1
  resume_commerce_timers || status=1
  if (( ! FINAL_REPORTED || status )); then
    local -a report_args=(--status "$status")
    if (( NOT_A_BACKUP )); then report_args+=(--not-a-backup); fi
    health report "${report_args[@]}" || status=1
  fi
  if [[ "$status" -ne 0 ]]; then
    log "Backup FAILED (exit $status); no verified completion. Review the error above."
    echo "Redacted diagnostics: $BACKUP_DIAGNOSTICS_RUN" >&2
    if [[ -n "${BACKUP_ALERT_COMMAND:-}" ]]; then
      # One executable, given the diagnostics directory. Its failure never hides the backup's.
      timeout 60 "$BACKUP_ALERT_COMMAND" "$BACKUP_DIAGNOSTICS_RUN" || echo "Backup alert command failed" >&2
    fi
  fi
  cleanup
  exit "$status"
}
trap cleanup_and_resume EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

log() {
  printf '[%s] %s\n' "$(date '+%F %T')" "$*"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

require_cmd bash
require_cmd date
require_cmd find
require_cmd flock
require_cmd gzip
require_cmd mktemp
require_cmd python3
require_cmd rclone
require_cmd sha256sum
require_cmd tar

if [[ -n "$RCLONE_CONFIG_FILE" ]]; then
  if [[ ! -r "$RCLONE_CONFIG_FILE" ]]; then
    echo "Rclone configuration is not readable: $RCLONE_CONFIG_FILE" >&2
    exit 1
  fi
  export RCLONE_CONFIG="$RCLONE_CONFIG_FILE"
fi
REMOTE_NAME="${REMOTE_BACKUP_ROOT%%:*}"
if [[ -z "$TEST_DEPLOYMENT" ]] && ! rclone listremotes | grep -Fxq "${REMOTE_NAME}:"; then
  echo "rclone remote ${REMOTE_NAME}: not found for user $(id -un)." >&2
  echo "Check: rclone config file; rclone listremotes; RCLONE_CONFIG_FILE in .env" >&2
  exit 1
fi

mkdir -p "$BACKUP_DIR"/{db,volumes,bind_mounts,meta,images}

# Discover the actual deployed services/mounts before stopping anything. No raw
# container environment or credentials are written to the inventory.
python3 "$REPO_ROOT/scripts/recovery_bundle.py" capture "$BACKUP_DIR" --docker-command "$DOCKER_BIN" "${CAPTURE_ARGS[@]}" --quiesce-mode "${BACKUP_QUIESCE_MODE:-global}"
if [[ "${BACKUP_IMAGE_PLAN_ONLY:-false}" == true ]]; then
  log "Image plan only: no image exports, application pauses, SQL dumps or uploads performed"
  NOT_A_BACKUP=1
  exit 0
fi

# Refuse to interrupt anything while a dependency, the destination or an application
# is already broken. Nothing has been stopped yet.
health preflight || exit 1
if ! timeout "${BACKUP_REMOTE_CHECK_SECONDS:-120}" rclone mkdir "$REMOTE_PREFIX_PATH"; then
  echo "Backup destination is not available" >&2
  exit 1
fi
if [[ "${BACKUP_PREFLIGHT_ONLY:-false}" == true ]]; then
  log "Preflight only: passed; nothing stopped, captured, uploaded or pruned"
  NOT_A_BACKUP=1
  exit 0
fi

# Inventory/image-only planning stays read-only. Fence writers before SQL/files,
# and keep timers stopped through capture and remote verification. They must be
# restored and verified before this backup is published or anything is pruned.
fence_commerce_timers

container_for() {
  python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind container --service "$1"
}
log "Writing metadata"
printf '%s\n' "${BACKUP_QUIESCE_MODE:-global}" > "$BACKUP_DIR/meta/backup-mode.txt"
printf 'epoch_ns\tevent\tcontainer\n' > "$BACKUP_DIR/meta/quiescence.tsv"
git -C "$REPO_ROOT" rev-parse HEAD > "$BACKUP_DIR/meta/git_commit.txt" 2>/dev/null || true
$DOCKER_BIN version > "$BACKUP_DIR/meta/docker-version.txt"
$DOCKER_BIN volume ls > "$BACKUP_DIR/meta/docker-volumes.txt"
$DOCKER_BIN ps -a > "$BACKUP_DIR/meta/docker-ps.txt"
$DOCKER_BIN image ls --digests --no-trunc > "$BACKUP_DIR/meta/docker-images.txt"
$DOCKER_BIN exec "$(container_for erpnext-backend)" bench version > "$BACKUP_DIR/meta/frappe-app-versions.txt"
cp "$COMPOSE_FILE" "$BACKUP_DIR/meta/docker-compose.yml"
cp "$ENV_FILE" "$BACKUP_DIR/meta/.env"
# Non-secret record of the dedicated application mount, for rebuilding a host.
if [[ -z "$TEST_DEPLOYMENT" ]]; then
  for unit_file in /etc/systemd/system/rclone-rootedpsyche-board.service \
                   /etc/systemd/system/rootedops-board-consumer.service \
                   /usr/local/lib/rootedops/external-mounts/rootedpsyche-board.state; do
    if [[ -r "$unit_file" ]]; then cp "$unit_file" "$BACKUP_DIR/meta/"; fi
  done
fi

# Export only local/custom images without a recoverable repository digest.
# Public images use verified immutable registry references, without image bytes.
# This happens before the maintenance pause and never retags production images.
mapfile -t runtime_images < <(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind images)
if [[ ${#runtime_images[@]} -gt 0 ]]; then
  log "Saving local/custom runtime images only (${#runtime_images[@]} unique images)"
  $DOCKER_BIN image save "${runtime_images[@]}" | gzip -1 > "$BACKUP_DIR/images/runtime-images.tar.gz"
  log "Custom image archive compressed bytes: $(stat -c %s "$BACKUP_DIR/images/runtime-images.tar.gz")"
else
  log "All runtime images recover from verified registry digests; no image archive needed"
fi

# The producer seals OrgWorks separately while its own writers are fenced.
# Carry the encrypted payload through the shared inventory and checksum path.
if [[ -n "${BACKUP_ORGWORKS_PACKAGE:-}" ]]; then
  python3 "$REPO_ROOT/scripts/recovery_bundle.py" stage-orgworks "$BACKUP_DIR" \
    --orgworks-package "$BACKUP_ORGWORKS_PACKAGE"
fi

python3 "$REPO_ROOT/scripts/recovery_bundle.py" finalize-images "$BACKUP_DIR"

pg_dump_container() {
  local container="$1" user="$2" db="$3" password="$4" outfile="$5"
  log "Dumping Postgres database $db from $container"
  $DOCKER_BIN exec -e PGPASSWORD="$password" "$container" \
    pg_dump -U "$user" -d "$db" --clean --if-exists --no-owner --no-privileges \
    | gzip -c > "$outfile"
}

mariadb_dump_all() {
  local container="$1" root_password="$2" outfile="$3"
  log "Dumping MariaDB databases from $container"
  $DOCKER_BIN exec -e MARIADB_ROOT_PASSWORD="$root_password" "$container" \
    sh -lc 'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --all-databases --single-transaction --quick --routines --triggers --events' \
    | gzip -c > "$outfile"
}

backup_volume() {
  local volume_name="$1" archive_name="$2"
  # Refuse missing sources: docker run -v would silently create an empty volume.
  $DOCKER_BIN volume inspect "$volume_name" >/dev/null
  log "Archiving volume $volume_name"
  mkdir -p "$BACKUP_DIR/volumes"
  $DOCKER_BIN run --rm --network none \
    -v "$volume_name:/volume:ro" \
    -v "$BACKUP_DIR/volumes:/backup" \
    alpine:3.20 \
    sh -lc "cd /volume && tar -czf /backup/$archive_name --numeric-owner ."
  validate_managed_volume_archive "$BACKUP_DIR/volumes/$archive_name"
}


backup_bind_path() {
  local src="$1" archive_name="$2"
  log "Archiving bind path $src"
  mkdir -p "$BACKUP_DIR/bind_mounts"
  if [[ -e "$src" ]]; then
    tar -czf "$BACKUP_DIR/bind_mounts/$archive_name" -C "$(dirname "$src")" "$(basename "$src")"
  else
    log "Skipping missing path $src"
  fi
}

container_is_running() {
  local container="$1"
  [[ "$($DOCKER_BIN inspect -f '{{.State.Running}}' "$container" 2>/dev/null || true)" == "true" ]]
}

backup_minecraft_bedrock() {
  local src="$1" archive_name="$2"

  if [[ ! -e "$src" ]]; then
    log "Skipping missing Minecraft Bedrock data path $src"
    return 0
  fi

  if [[ "$MINECRAFT_BACKUP_STOP_CONTAINER" == "true" ]] && container_is_running minecraft-bedwars; then
    # The shared ledger restarts it from the EXIT path if the archive fails.
    PAUSED_CONTAINERS+=(minecraft-bedwars)
    log "Stopping minecraft-bedwars for a consistent Bedrock world backup"
    $DOCKER_BIN stop minecraft-bedwars >/dev/null
  fi

  backup_bind_path "$src" "$archive_name"
  local -a resumed=(${PAUSED_CONTAINERS[@]+"${PAUSED_CONTAINERS[@]}"})
  resume_paused_containers
  if [[ ${#resumed[@]} -gt 0 ]]; then
    health verify --containers "${resumed[@]}" || RECOVERY_FAILED=1
  fi
}

# The default global mode remains unchanged until isolated grouped-mode
# acceptance is complete. The grouped mode preserves the same manifest and
# required payloads, but shortens each independent group's maintenance window.
# Do not enable it in the production .env or nightly cron before restore testing.
BACKUP_QUIESCE_MODE="${BACKUP_QUIESCE_MODE:-global}"
case "$BACKUP_QUIESCE_MODE" in global|grouped) ;; *)
  echo "Unsupported BACKUP_QUIESCE_MODE: $BACKUP_QUIESCE_MODE" >&2; exit 1 ;;
esac

if [[ "$BACKUP_QUIESCE_MODE" == grouped ]]; then
  log "Grouped quiescence enabled (operator opt-in; non-atomic across groups)"
  for group in operations documents communications identity chat scheduling; do
    log "Beginning snapshot group: $group"
    # Refuse external changes before interrupting additional applications.
    python3 "$REPO_ROOT/scripts/recovery_bundle.py" verify-sources "$BACKUP_DIR" --docker-command "$DOCKER_BIN"
    health confirm --phase "before stopping group $group"
    mapfile -t group_containers < <(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind cold --group "$group")
    for container in "${group_containers[@]}"; do
      [[ -n "$container" ]] || continue
      PAUSED_CONTAINERS+=("$container")
      log "Stopping $container in group $group"
      printf '%s\tstop_begin\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
      $DOCKER_BIN stop "$container" >/dev/null
      printf '%s\tstop_end\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
    done
    if [[ -n "$TEST_DEPLOYMENT" && "${BACKUP_TEST_FAIL_GROUP:-}" == "$group" ]]; then
      log "Injected test-only group failure before capture: $group"
      exit 42
    fi
    case "$group" in
      operations)
        pg_dump_container "$(container_for signaturegate-postgres)" "$SIG_DB_USER" "$SIG_DB_NAME" "$SIG_DB_PASSWORD" "$BACKUP_DIR/db/signaturegate-postgres.sql.gz"
        pg_dump_container "$(container_for mushroomprocess-bridge-postgres)" "$MP_BRIDGE_DB_USER" "$MP_BRIDGE_DB_NAME" "$MP_BRIDGE_DB_PASSWORD" "$BACKUP_DIR/db/mushroomprocess-bridge-postgres.sql.gz"
        pg_dump_container "$(container_for nocodb-meta-postgres)" "$NC_DB_USER" "$NC_DB_NAME" "$NC_DB_PASSWORD" "$BACKUP_DIR/db/nocodb-meta-postgres.sql.gz"
        mariadb_dump_all "$(container_for erpnext-db)" "$ERPNEXT_DB_ROOT_PASSWORD" "$BACKUP_DIR/db/erpnext-all-databases.sql.gz"
        rootedpsyche_db="$(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind rootedpsyche)"
        mariadb_dump_all "$rootedpsyche_db" "$ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD" "$BACKUP_DIR/db/rootedpsyche-wordpress-all-databases.sql.gz"
        dank_db="$(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind dank)"
        if [[ -n "$dank_db" ]]; then
          mariadb_dump_all "$dank_db" "${DANK_WP_DB_ROOT_PASSWORD:?Dank WordPress root password required}" "$BACKUP_DIR/db/dank-wordpress-all-databases.sql.gz"
        fi
        ;;
      documents)
        pg_dump_container "$(container_for documenso-postgres)" "$DOCUMENSO_DB_USER" "$DOCUMENSO_DB_NAME" "$DOCUMENSO_DB_PASSWORD" "$BACKUP_DIR/db/documenso-postgres.sql.gz"
        ;;
      communications)
        pg_dump_container "$(container_for listmonk-postgres)" "$LISTMONK_DB_USER" "$LISTMONK_DB_NAME" "$LISTMONK_DB_PASSWORD" "$BACKUP_DIR/db/listmonk-postgres.sql.gz"
        if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"mailflow": "installed"'; then
          : "${MAILFLOW_ENCRYPTION_KEY:?MailFlow encryption key required for recoverable backup}"
          : "${MAILFLOW_SESSION_SECRET:?MailFlow session secret required for recoverable backup}"
          : "${MAILFLOW_DB_PASSWORD:?MailFlow DB password required for recoverable backup}"
          pg_dump_container "$(container_for mailflow-postgres)" mailflow mailflow "$MAILFLOW_DB_PASSWORD" "$BACKUP_DIR/db/mailflow-postgres.sql.gz"
        fi
        ;;
      identity)
        if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"authentik": "installed"'; then
          : "${ROOTEDOPS_AUTHENTIK_SECRET_KEY:?authentik signing key is required for recoverable backup}"
          : "${ROOTEDOPS_AUTHENTIK_DB_PASSWORD:?authentik DB password is required for recoverable backup}"
          pg_dump_container "$(container_for authentik-postgres)" authentik authentik "$ROOTEDOPS_AUTHENTIK_DB_PASSWORD" "$BACKUP_DIR/db/authentik-postgres.sql.gz"
        fi
        ;;
      chat)
        if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"omnigent": "installed"'; then
          : "${OMNIGENT_DB_PASSWORD:?Omnigent DB password required for recoverable backup}"
          : "${OMNIGENT_OIDC_COOKIE_SECRET:?Omnigent OIDC cookie secret required for recoverable backup}"
          pg_dump_container "$(container_for omnigent-postgres)" omnigent omnigent "$OMNIGENT_DB_PASSWORD" "$BACKUP_DIR/db/omnigent-postgres.sql.gz"
        fi
        ;;
      scheduling) ;;
    esac
    # All named volumes and runtime binds are captured only while their
    # particular writer group is down; retain the same archive names.
    python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind volumes --group "$group" > "$LOCAL_STAGE_ROOT/volume-plan.tsv"
    while IFS=$'\t' read -r volume archive; do
      [[ -n "$volume" ]] || continue
      backup_volume "$volume" "$archive"
    done < "$LOCAL_STAGE_ROOT/volume-plan.tsv"
    rm "$LOCAL_STAGE_ROOT/volume-plan.tsv"
    health confirm --phase "before archiving group $group"
    python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind binds --group "$group" > "$LOCAL_STAGE_ROOT/bind-plan.tsv"
    while IFS=$'\t' read -r src archive project service destination; do
      [[ -n "$src" ]] || continue
      log "Archiving runtime bind $archive ($project/$service -> $destination)"
      $DOCKER_BIN run --rm --network none \
        --mount "type=bind,source=$src,target=/source/payload,readonly" -v "$BACKUP_DIR/bind_mounts:/backup" \
        alpine:3.20 sh -ec 'tar -czf "/backup/$1" --numeric-owner -C /source payload' archive "$archive"
      validate_volume_archive "$BACKUP_DIR/bind_mounts/$archive" allow-empty
    done < "$LOCAL_STAGE_ROOT/bind-plan.tsv"
    rm "$LOCAL_STAGE_ROOT/bind-plan.tsv"
    if [[ "$group" == scheduling ]] && [[ -f "$BACKUP_DIR/volumes/rallly-selfhosted_db-data.tgz" ]]; then
      rallly_env="$RALLLY_ENV"
      [[ -f "$rallly_env" ]] || { echo "Rallly .env missing; incomplete backup" >&2; exit 1; }
      $DOCKER_BIN run --rm --network none \
        -v "$rallly_env:/source/.env:ro" -v "$BACKUP_DIR/bind_mounts:/backup" \
        alpine:3.20 sh -ec 'cd /source && tar -czf /backup/rallly-selfhosted-env.tgz .env'
      cp "$TYMESLOT_COMPOSE" "$BACKUP_DIR/meta/tymeslot.compose.yml"
    fi
    python3 "$REPO_ROOT/scripts/recovery_bundle.py" verify-sources "$BACKUP_DIR" --docker-command "$DOCKER_BIN" --allow-stopped
    health confirm --phase "after archiving group $group"
    resumed=(${PAUSED_CONTAINERS[@]+"${PAUSED_CONTAINERS[@]}"})
    resume_paused_containers
    python3 "$REPO_ROOT/scripts/recovery_bundle.py" verify-sources "$BACKUP_DIR" --docker-command "$DOCKER_BIN"
    # Do not interrupt another group while this one has not recovered.
    if [[ ${#resumed[@]} -gt 0 ]]; then health verify --containers "${resumed[@]}"; fi
    log "Snapshot group complete; services restarted: $group"
  done
  # Non-runtime repository configuration is archived after all writers resume.
  backup_bind_path "$BACKUP_SOURCE_ROOT/documenso/certs" documenso-certs.tgz
  backup_bind_path "$BACKUP_SOURCE_ROOT/listmonk" listmonk.tgz
  backup_bind_path "$BACKUP_SOURCE_ROOT/nginx" nginx.tgz
  backup_bind_path "$BACKUP_SOURCE_ROOT/LINODE_SETUP.md" linode-setup-md.tgz
else
# Quiesce all managed application writers, then raw cluster/cache containers.
# Logical PostgreSQL/MariaDB servers remain up for their transactional dumps.
# Keep a list before stop, so EXIT can recover even if stop reports an error.
python3 "$REPO_ROOT/scripts/recovery_bundle.py" verify-sources "$BACKUP_DIR" --docker-command "$DOCKER_BIN"
health confirm --phase "before stopping services"
mapfile -t cold_containers < <(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind cold)
for container in "${cold_containers[@]}"; do
  [[ -n "$container" ]] || continue
  PAUSED_CONTAINERS+=("$container")
  log "Stopping $container for coordinated SQL/file snapshot"
  printf '%s\tstop_begin\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
  $DOCKER_BIN stop "$container" >/dev/null
  printf '%s\tstop_end\t%s\n' "$(date +%s%N)" "$container" >> "$BACKUP_DIR/meta/quiescence.tsv"
done

pg_dump_container "$(container_for signaturegate-postgres)" "$SIG_DB_USER" "$SIG_DB_NAME" "$SIG_DB_PASSWORD" \
  "$BACKUP_DIR/db/signaturegate-postgres.sql.gz"
pg_dump_container "$(container_for mushroomprocess-bridge-postgres)" "$MP_BRIDGE_DB_USER" "$MP_BRIDGE_DB_NAME" "$MP_BRIDGE_DB_PASSWORD" \
  "$BACKUP_DIR/db/mushroomprocess-bridge-postgres.sql.gz"
pg_dump_container "$(container_for listmonk-postgres)" "$LISTMONK_DB_USER" "$LISTMONK_DB_NAME" "$LISTMONK_DB_PASSWORD" \
  "$BACKUP_DIR/db/listmonk-postgres.sql.gz"
pg_dump_container "$(container_for nocodb-meta-postgres)" "$NC_DB_USER" "$NC_DB_NAME" "$NC_DB_PASSWORD" \
  "$BACKUP_DIR/db/nocodb-meta-postgres.sql.gz"
pg_dump_container "$(container_for documenso-postgres)" "$DOCUMENSO_DB_USER" "$DOCUMENSO_DB_NAME" "$DOCUMENSO_DB_PASSWORD" \
  "$BACKUP_DIR/db/documenso-postgres.sql.gz"
# authentik's login flows, users and signing keys are mission-critical.
# The server/worker are paused above. Database stays up for a logical dump.
if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"authentik": "installed"'; then
  : "${ROOTEDOPS_AUTHENTIK_SECRET_KEY:?authentik signing key is required for recoverable backup}"
  : "${ROOTEDOPS_AUTHENTIK_DB_PASSWORD:?authentik DB password is required for recoverable backup}"
  pg_dump_container "$(container_for authentik-postgres)" authentik authentik "$ROOTEDOPS_AUTHENTIK_DB_PASSWORD" \
    "$BACKUP_DIR/db/authentik-postgres.sql.gz"
fi

# MailFlow credentials and tokens are encrypted with MAILFLOW_ENCRYPTION_KEY in the private meta/.env.
# Its frontend/backend are paused above; PostgreSQL stays running for a consistent logical dump.
if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"mailflow": "installed"'; then
  : "${MAILFLOW_ENCRYPTION_KEY:?MailFlow encryption key required for recoverable backup}"
  : "${MAILFLOW_SESSION_SECRET:?MailFlow session secret required for recoverable backup}"
  : "${MAILFLOW_DB_PASSWORD:?MailFlow DB password required for recoverable backup}"
  pg_dump_container "$(container_for mailflow-postgres)" mailflow mailflow "$MAILFLOW_DB_PASSWORD" \
    "$BACKUP_DIR/db/mailflow-postgres.sql.gz"
fi

# Omnigent session history lives in PostgreSQL and artifacts/config live in /data.
# The server container is paused above; PostgreSQL stays up for a consistent logical dump.
if python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind groups | grep -q '"omnigent": "installed"'; then
  : "${OMNIGENT_DB_PASSWORD:?Omnigent DB password required for recoverable backup}"
  : "${OMNIGENT_OIDC_COOKIE_SECRET:?Omnigent OIDC cookie secret required for recoverable backup}"
  pg_dump_container "$(container_for omnigent-postgres)" omnigent omnigent "$OMNIGENT_DB_PASSWORD" \
    "$BACKUP_DIR/db/omnigent-postgres.sql.gz"
fi
mariadb_dump_all "$(container_for erpnext-db)" "$ERPNEXT_DB_ROOT_PASSWORD" "$BACKUP_DIR/db/erpnext-all-databases.sql.gz"
# WordPress is deployed with a separate Compose file but shares the default docker project.
rootedpsyche_db="$(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind rootedpsyche)"
mariadb_dump_all "$rootedpsyche_db" "$ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD" "$BACKUP_DIR/db/rootedpsyche-wordpress-all-databases.sql.gz"

# Independent Dank WordPress deployment: use the actual Compose-labelled DB.
dank_db="$(python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind dank)"
if [[ -n "$dank_db" ]]; then
  mariadb_dump_all "$dank_db" "${DANK_WP_DB_ROOT_PASSWORD:?Dank WordPress root password required}" "$BACKUP_DIR/db/dank-wordpress-all-databases.sql.gz"
fi

# Inventory includes both LibreChat MongoDB clusters, uploads/data/logs, both
# WordPress sites, and all five cold scheduling volumes. Missing mounts fail.
python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind volumes > "$LOCAL_STAGE_ROOT/volume-plan.tsv"
while IFS=$'\t' read -r volume archive; do
  backup_volume "$volume" "$archive"
done < "$LOCAL_STAGE_ROOT/volume-plan.tsv"
rm "$LOCAL_STAGE_ROOT/volume-plan.tsv"

# Capture all actual runtime bind mounts (including Board supplements and
# LibreChat/Rallly configuration) privately, without assuming host paths.
health confirm --phase "before archiving mounted files"
python3 "$REPO_ROOT/scripts/recovery_bundle.py" records "$BACKUP_DIR" --kind binds > "$LOCAL_STAGE_ROOT/bind-plan.tsv"
while IFS=$'\t' read -r src archive project service destination; do
  log "Archiving runtime bind $archive ($project/$service -> $destination)"
  $DOCKER_BIN run --rm --network none \
    --mount "type=bind,source=$src,target=/source/payload,readonly" -v "$BACKUP_DIR/bind_mounts:/backup" \
    alpine:3.20 sh -ec 'tar -czf "/backup/$1" --numeric-owner -C /source payload' archive "$archive"
  validate_volume_archive "$BACKUP_DIR/bind_mounts/$archive" allow-empty
done < "$LOCAL_STAGE_ROOT/bind-plan.tsv"
rm "$LOCAL_STAGE_ROOT/bind-plan.tsv"

# Rallly credentials are required separately from the host's root .env.
if [[ -f "$BACKUP_DIR/volumes/rallly-selfhosted_db-data.tgz" ]]; then
  rallly_env="$RALLLY_ENV"
  [[ -f "$rallly_env" ]] || { echo "Rallly .env missing; incomplete backup" >&2; exit 1; }
  $DOCKER_BIN run --rm --network none \
    -v "$rallly_env:/source/.env:ro" -v "$BACKUP_DIR/bind_mounts:/backup" \
    alpine:3.20 sh -ec 'cd /source && tar -czf /backup/rallly-selfhosted-env.tgz .env'
  cp "$TYMESLOT_COMPOSE" "$BACKUP_DIR/meta/tymeslot.compose.yml"
fi

# Repo bind mounts and config required for a full restore.
backup_bind_path "$BACKUP_SOURCE_ROOT/documenso/certs" documenso-certs.tgz
backup_bind_path "$BACKUP_SOURCE_ROOT/listmonk" listmonk.tgz
backup_bind_path "$BACKUP_SOURCE_ROOT/nginx" nginx.tgz
backup_bind_path "$BACKUP_SOURCE_ROOT/LINODE_SETUP.md" linode-setup-md.tgz

# Optional GitHub App broker (#317) non-secret configuration and repository policy.
# Private key material, runtime installation tokens, and active assignments are
# strictly excluded and rejected by validate-backup.
BROKER_CFG="${GITHUB_BROKER_CONFIG_OVERRIDE:-/etc/rootedops/github-broker/config.json}"
BROKER_STATE="${GITHUB_BROKER_STATE_DIR_OVERRIDE:-/var/lib/rootedops-github-broker}"
if [[ -d "$(dirname "$BROKER_CFG")" && ! -x "$(dirname "$BROKER_CFG")" ]]; then
  log "WARNING: GitHub App broker configuration exists but is unreadable; its policy is NOT in this backup (run as root)"
fi
if [[ -f "$BROKER_CFG" && ( -z "$TEST_DEPLOYMENT" || -n "${GITHUB_BROKER_CONFIG_OVERRIDE:-}" ) ]]; then
  log "Capturing non-secret GitHub App broker config and repository policy (key/tokens/assignments excluded)"
  broker_cap_args=(--config "$BROKER_CFG" --state-dir "$BROKER_STATE" --output "$BACKUP_DIR/meta/github-broker-backup.json")
  [[ -n "${GITHUB_BROKER_CONFIG_OVERRIDE:-}" ]] && broker_cap_args+=(--allow-non-root)
  [[ -f "${ROOTEDOPS_ORCHESTRATION_DB:-}" ]] && broker_cap_args+=(--orchestration-db "$ROOTEDOPS_ORCHESTRATION_DB")
  python3 "$REPO_ROOT/scripts/github_broker_recovery.py" capture-backup "${broker_cap_args[@]}" >/dev/null
  python3 "$REPO_ROOT/scripts/github_broker_recovery.py" validate-backup "$BACKUP_DIR/meta/github-broker-backup.json" >/dev/null
fi

# Writers can resume before image validation, upload and retention. Any restart
# failure is fatal; the EXIT trap retries, and no successful backup is published.
python3 "$REPO_ROOT/scripts/recovery_bundle.py" verify-sources "$BACKUP_DIR" --docker-command "$DOCKER_BIN" --allow-stopped
health confirm --phase "after archiving mounted files"
resume_paused_containers
# The capture is still worth publishing, but it is not a successful backup.
health verify --endpoints || RECOVERY_FAILED=1
fi

if [[ -z "$TEST_DEPLOYMENT" ]]; then
  backup_minecraft_bedrock "$MINECRAFT_BEDROCK_DATA_PATH" minecraft-bedrock.tgz
fi

# Match the consumer's archive checks before declaring the snapshot usable.
for archive in "$BACKUP_DIR"/bind_mounts/*.tgz; do
  [[ -f "$archive" ]] || continue
  case "${archive##*/}" in
    runtime-bind-*) validate_volume_archive "$archive" allow-empty ;;
    *) validate_volume_archive "$archive" ;;
  esac
done
for dump in "$BACKUP_DIR"/db/*.gz; do
  gzip -t "$dump"
done

(
  cd "$BACKUP_DIR"
  find . -type f ! -name 'SHA256SUMS' -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)

# A checksummed but incomplete snapshot must never be uploaded as successful.
python3 "$REPO_ROOT/scripts/recovery_bundle.py" validate "$BACKUP_DIR"
(cd "$BACKUP_DIR" && sha256sum --check --quiet SHA256SUMS)
log "Syncing staged backup to $REMOTE_PREFIX_PATH"
rclone mkdir "$REMOTE_PREFIX_PATH"
rclone copy --links "$LOCAL_STAGE_ROOT/" "$REMOTE_PREFIX_PATH/"

prune_remote_backups() {
  local remote_prefix="$1"
  local keep_daily_days="$2"

  log "Applying retention policy to $remote_prefix"

  local now_epoch daily_cutoff current_month_start
  now_epoch="$(date +%s)"
  daily_cutoff="$((now_epoch - keep_daily_days * 86400))"
  current_month_start="$(date -d "$(date +%Y-%m-01) 00:00:00" +%s)"

  local -a entries=()
  while IFS= read -r entry; do
    entry="${entry%/}"
    [[ "$entry" =~ ^[0-9]{8}-[0-9]{6}$ ]] || continue
    entries+=("$entry")
  done < <(rclone lsf "$remote_prefix/" --dirs-only)

  if [[ ${#entries[@]} -eq 0 ]]; then
    log "No remote backup directories found for pruning"
    return 0
  fi

  mapfile -t to_delete < <(
    printf '%s\n' "${entries[@]}" | python3 -c '
import datetime as dt
import sys

daily_cutoff = int(sys.argv[1])
current_month_start = int(sys.argv[2])
entries = [line.strip() for line in sys.stdin if line.strip()]
parsed = []
for name in entries:
    ts = dt.datetime.strptime(name, "%Y%m%d-%H%M%S")
    parsed.append((name, int(ts.timestamp()), ts))
parsed.sort(key=lambda x: x[1])
keep = set()
weekly = {}
monthly = {}
for name, epoch, ts in parsed:
    if epoch >= daily_cutoff:
        keep.add(name)
    elif epoch >= current_month_start:
        weekly[(ts.isocalendar().year, ts.isocalendar().week)] = name
    else:
        monthly[(ts.year, ts.month)] = name
keep.update(weekly.values())
keep.update(monthly.values())
for name, _, _ in parsed:
    if name not in keep:
        print(name)
' "$daily_cutoff" "$current_month_start"
  )

  if [[ ${#to_delete[@]} -eq 0 ]]; then
    log "No remote backups eligible for pruning"
    return 0
  fi

  for dir_name in "${to_delete[@]}"; do
    log "Pruning remote backup $dir_name"
    # Only expired snapshots in our own backup prefix are deleted permanently.
    # Never use rclone cleanup here: it empties unrelated Drive trash.
    rclone purge "$remote_prefix/$dir_name" --drive-use-trash=false
  done
}

# Verify the uploaded snapshot before applying any retention policy.
rclone check "$BACKUP_DIR/" "$REMOTE_PREFIX_PATH/$TIMESTAMP/" --one-way

# Applications and writers must work after the transfer, before anything claims success.
health verify --endpoints --final || RECOVERY_FAILED=1
resume_commerce_timers || RECOVERY_FAILED=1
health gate || RECOVERY_FAILED=1
if (( RECOVERY_FAILED )); then
  echo "Snapshot $REMOTE_PREFIX_PATH/$TIMESTAMP is uploaded and verified, but service recovery failed:" \
    "latest was not advanced and nothing was pruned" >&2
  exit 1
fi
ln -sfn "$TIMESTAMP" "$LATEST_LINK"
rclone copy --links "$LOCAL_STAGE_ROOT/" "$REMOTE_PREFIX_PATH/"
if [[ "${SKIP_BACKUP_PRUNE:-false}" != true ]]; then
  prune_remote_backups "$REMOTE_PREFIX_PATH" "$KEEP_DAILY_DAYS"
fi

# Records success only if nothing went down since the gate.
health report --status 0
printf '%s\n' "$TIMESTAMP" > "$DIAGNOSTICS_ROOT/last-success"
FINAL_REPORTED=1
log "Backup complete: $REMOTE_PREFIX_PATH/$TIMESTAMP"

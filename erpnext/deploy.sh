#!/usr/bin/env bash
set -Eeuo pipefail

# Deploy the RootedOps ERPNext apps from the persistent image built from the
# committed source. The image is the only source of app code: the shared
# erpnext_apps volume is mirrored from it, then services are recreated on it,
# migrated and verified by hash. Nothing is copied from a checkout into a
# volume or a running container, so recreation cannot revert a deployment.
#
# Build and promote the image first:
#   scripts/erpnext_image_candidate.sh, scripts/erpnext_promote_persistent_image.sh
#
# Deploy an exact reviewed commit without pulling:
#   ./erpnext/deploy.sh erp.danks.store commerce --revision <40-hex-sha>
# Without --revision the checkout must be main and is fast-forwarded first.

usage() {
  cat <<'USAGE'
Usage: erpnext/deploy.sh [site] [payroll|commerce|all] [--revision SHA]
       erpnext/deploy.sh [payroll|commerce|all]
       erpnext/deploy.sh [--site SITE] [--app payroll|commerce|all]
       erpnext/deploy.sh prepare|plan|apply|status|rollback ...   (complete upgrade; see --help of each)
       erpnext/deploy.sh --help
Aliases: rootedops_payroll, rootedops_commerce
Defaults: site=erp.danks.store, app=payroll
USAGE
}
# Full upgrade with backup, holds, acceptance, recovery and rollback: scripts/erpnext_lifecycle.py
case "${1:-}" in
  prepare|plan|apply|status|rollback)
    exec python3 -B "$(dirname -- "${BASH_SOURCE[0]}")/../scripts/erpnext_lifecycle.py" "$@" ;;
esac
normalize_app() {
  case "$1" in
    payroll|rootedops_payroll) echo payroll ;;
    commerce|rootedops_commerce) echo commerce ;;
    all) echo all ;;
    both) echo all ;; # backward-compatible alias; use 'all'
    *) return 1 ;;
  esac
}
SITE=erp.danks.store
SELECTION=payroll
site_set=false
app_set=false
REVISION=""
while (($#)); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --revision)
      (($# >= 2)) && [[ "$2" =~ ^[0-9a-f]{40}$ ]] || { usage >&2; exit 2; }
      REVISION="$2"; shift 2 ;;
    --site)
      (($# >= 2)) && [[ -n "$2" ]] || { usage >&2; exit 2; }
      "$site_set" && { echo "ERROR: site specified twice." >&2; exit 2; }
      SITE="$2"; site_set=true; shift 2 ;;
    --app)
      (($# >= 2)) && [[ -n "$2" ]] || { usage >&2; exit 2; }
      "$app_set" && { echo "ERROR: app specified twice." >&2; exit 2; }
      SELECTION="$(normalize_app "$2")" || { usage >&2; exit 2; }
      app_set=true; shift 2 ;;
    -*) echo "ERROR: Unknown option: $1" >&2; usage >&2; exit 2 ;;
    *)
      if normalized="$(normalize_app "$1")"; then
        "$app_set" && { echo "ERROR: app specified twice." >&2; exit 2; }
        SELECTION="$normalized"; app_set=true
      else
        "$site_set" && { echo "ERROR: site specified twice." >&2; exit 2; }
        SITE="$1"; site_set=true
      fi
      shift ;;
  esac
done
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
COMPOSE=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)
BACKEND=erpnext-backend

log() {
  printf '\n=== %s ===\n' "$1"
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

trap 'echo "ERROR: deployment failed at line $LINENO." >&2' ERR

[[ -f .env ]] || die "Missing .env in $REPO_ROOT."
[[ -f docker/docker-compose.yml ]] || die "Missing docker/docker-compose.yml."

log "Repository"
echo "Repository: $REPO_ROOT"
echo "Before:    $(git rev-parse --short HEAD)"

if [[ -n "$REVISION" ]]; then
  [[ "$(git rev-parse HEAD)" == "$REVISION" ]] ||
    die "Checkout is not at the reviewed revision $REVISION."
else
  [[ "$(git branch --show-current)" == "main" ]] || die "Deployment must run from the main branch."
  log "Update repository"
  git pull --ff-only origin main
  [[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/main)" ]] ||
    die "Local main is not identical to origin/main."
fi
LOCAL_HEAD="$(git rev-parse HEAD)"

# Resolve 'all' only after pulling main so new committed RootedOps apps are
# included automatically. Never deploy arbitrary untracked local directories.
case "$SELECTION" in
  payroll) APPS=(rootedops_payroll) ;;
  commerce) APPS=(rootedops_commerce) ;;
  all)
    mapfile -t APPS < <(
      git ls-tree -r --name-only HEAD -- erpnext/apps |
        sed -n 's@^erpnext/apps/\(rootedops_[^/]*\)/pyproject\.toml$@\1@p' |
        sort -u
    )
    (("${#APPS[@]}" > 0)) || die "No committed RootedOps application packages found."
    ;;
esac

echo "Commit:    $(git rev-parse --short HEAD)"
echo "Message:   $(git log -1 --pretty=%s)"

if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "WARNING: tracked local modifications are present."
  echo "         They will NOT be deployed; deployment uses committed HEAD."
fi

if [[ -n "$(git ls-files --others --exclude-standard)" ]]; then
  echo "WARNING: untracked files are present."
  echo "         They are ignored by this deployment."
fi

log "Validate Docker Compose"
"${COMPOSE[@]}" config >/dev/null

log "Check ERPNext backend"
sudo docker inspect "$BACKEND" --format '{{if .State.Running}}running{{else}}not-running{{end}}' |
  grep -qx running ||
  die "$BACKEND is not running."

commerce_selected=false
for app in "${APPS[@]}"; do
  if [[ "$app" == rootedops_commerce ]]; then commerce_selected=true; fi
done

IMAGE_TAG="$(awk -F= '/^ERPNEXT_IMAGE_TAG=/{print $2; exit}' .env | tr -d '[:space:]"'"'")"
IMAGE="rootedops-erpnext:${IMAGE_TAG:-version-16}"
APP_ARGS=()
for app in "${APPS[@]}"; do APP_ARGS+=(--app "$app"); done
PARITY=(python3 -B scripts/erpnext_image_parity.py)

log "Check the persistent image matches the committed source"
"${PARITY[@]}" report --image "$IMAGE" --revision "$LOCAL_HEAD" --image-only "${APP_ARGS[@]}" ||
  die "$IMAGE does not contain this revision's app code. Build and promote a candidate first; nothing was changed."

log "Check selected installed apps and package availability"
for APP_NAME in "${APPS[@]}"; do
  APP_SOURCE="$REPO_ROOT/erpnext/apps/$APP_NAME"
  [[ -d "$APP_SOURCE" ]] || die "Missing source: $APP_SOURCE"
  installed_apps="$("${COMPOSE[@]}" exec -T "$BACKEND" bench --site "$SITE" list-apps)" ||
    die "Cannot list installed apps on site $SITE."
  printf '%s\n' "$installed_apps" | grep -Eq "^$APP_NAME([[:space:]]|$)" ||
    die "$APP_NAME is not installed on $SITE; this script updates only installed apps."
done

SERVICES=("$BACKEND" erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-websocket erpnext-frontend)
log "Mirror app sources from the persistent image into the apps volume"
"${PARITY[@]}" sync --image "$IMAGE" "${APP_ARGS[@]}"

log "Recreate services that do not run the persistent image"
"${COMPOSE[@]}" up -d --no-deps --no-build "${SERVICES[@]}"

log "Run ERPNext migration"
"${COMPOSE[@]}" exec -T "$BACKEND" \
  bench --site "$SITE" migrate

log "Set the public URL from ERPNEXT_PUBLIC_URL"
python3 -B scripts/erpnext_public_url.py apply --site "$SITE"

log "Clear Frappe cache"
"${COMPOSE[@]}" exec -T "$BACKEND" \
  bench --site "$SITE" clear-cache

log "Restart ERPNext application services"
"${COMPOSE[@]}" restart \
  "$BACKEND" \
  erpnext-queue-short \
  erpnext-queue-long \
  erpnext-scheduler \
  erpnext-websocket

# Restart the frontend after backend/websocket so nginx resolves live upstreams
# after an application deployment. This avoids transient/stale 502s when the
# backend or Socket.IO service has just been restarted.
"${COMPOSE[@]}" restart erpnext-frontend

log "Verify services"
for service in \
  "$BACKEND" \
  erpnext-queue-short \
  erpnext-queue-long \
  erpnext-scheduler \
  erpnext-websocket \
  erpnext-frontend
do
  state="$(sudo docker inspect "$service" --format '{{if .State.Running}}running{{else}}not-running{{end}}')"
  [[ "$state" == "running" ]] || die "$service is not running after restart."
  echo "$service: $state"
done

log "Verify image, apps volume and every service against the committed source"
"${PARITY[@]}" report --image "$IMAGE" --revision "$LOCAL_HEAD" "${APP_ARGS[@]}" ||
  die "ERPNext does not match the committed source after deployment."

if "$commerce_selected"; then
  log "Verify commerce imports after restart"
  bash scripts/erpnext-repair-commerce-imports.sh --verify-only
fi

log "Render PDFs from the backend and workers"
python3 -B scripts/erpnext_public_url.py pdf --site "$SITE"

log "Deployment complete"
echo "Commit: $LOCAL_HEAD"
echo "Site:   $SITE"
echo "Apps:   ${APPS[*]}"

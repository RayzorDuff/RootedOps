#!/usr/bin/env bash
# Repeatable operator deployment for Dank WordPress MU plugins and runtime verification.
# Auto-discovers the complete running Docker Compose configuration (including
# docker/docker-compose.dank-wordpress.yml and preserved runtime JSON overlays) so
# container recreation preserves volumes, networks, environment, mailer settings, and
# checkout tax enforcement flags.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="${DANK_WP_CONTAINER:-dank-store-test-dank-wordpress-1}"
COMPOSE_PROJECT="${DANK_WP_COMPOSE_PROJECT:-}"
COMPOSE_WORKDIR="${DANK_WP_COMPOSE_WORKDIR:-}"
COMPOSE_FILES=()
ENV_FILE="${DANK_WP_ENV_FILE:-$ROOT/.env}"
SITE_URL="${DANK_WP_SITE_URL:-https://dankmushrooms.net/}"
DRY_RUN=0
SKIP_HTTP=0

usage() {
  cat <<'EOF' >&2
Usage: bash scripts/deploy_wordpress.sh [options]

Options:
  --container NAME        WordPress container name (default: dank-store-test-dank-wordpress-1)
  --compose-file PATH     Compose file override (repeatable; defaults to running container's full config_files label)
  --project NAME          Docker Compose project name (defaults to running container's project label)
  --workdir PATH          Docker Compose working directory (defaults to running container's working_dir label)
  --env-file PATH         Compose .env file (default: <repo>/.env)
  --url URL               Public/local health check URL (default: https://dankmushrooms.net/)
  --skip-http             Skip external HTTP health check
  --dry-run               Validate syntax and inspect bind mounts without recreating container
EOF
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --container) CONTAINER="$2"; shift 2 ;;
    --compose-file) COMPOSE_FILES+=("$2"); shift 2 ;;
    --project) COMPOSE_PROJECT="$2"; shift 2 ;;
    --workdir) COMPOSE_WORKDIR="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --url) SITE_URL="$2"; shift 2 ;;
    --skip-http) SKIP_HTTP=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

DOCKER=(sudo docker)
# Compose reads its files with the Docker privilege, so existence is checked with it
# too: a root-only override (mode 0600) is present, not missing. Nothing is chmodded.
PRIVILEGE=(sudo)
if [[ "${DANK_WP_DOCKER_DIRECT:-0}" == "1" ]]; then
  DOCKER=(docker)
  PRIVILEGE=()
fi

PLUGINS=(
  rootedops-customer-webhook.php
  rootedops-fulfillment.php
  rootedops-ecwid-history.php
  rootedops-shipping-default.php
  rootedops-jurisdiction.php
)

echo "==> [1/5] Verifying WordPress container, Compose config, and MU plugin syntax"
if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -qx true; then
  echo "WordPress container is not running: $CONTAINER" >&2
  exit 1
fi

if [[ -z "$COMPOSE_PROJECT" ]]; then
  COMPOSE_PROJECT="$("${DOCKER[@]}" inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$CONTAINER")"
fi
if [[ -z "$COMPOSE_WORKDIR" ]]; then
  COMPOSE_WORKDIR="$("${DOCKER[@]}" inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$CONTAINER")"
fi
if (( ${#COMPOSE_FILES[@]} == 0 )); then
  label_files="$("${DOCKER[@]}" inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$CONTAINER")"
  if [[ -n "$label_files" ]]; then
    IFS=',' read -r -a COMPOSE_FILES <<< "$label_files"
  else
    COMPOSE_FILES=("$ROOT/docker/docker-compose.dank-wordpress.yml")
  fi
fi

echo "  COMPOSE_PROJECT=${COMPOSE_PROJECT:-<unset>} WORKDIR=${COMPOSE_WORKDIR:-<unset>}"
# Every selected file is checked before anything changes, including in a dry run.
for cf in "${COMPOSE_FILES[@]}"; do
  echo "  COMPOSE_FILE=$cf"
  [[ "$cf" == /* ]] || cf="${COMPOSE_WORKDIR:-$PWD}/$cf"
  if ! "${PRIVILEGE[@]}" test -f "$cf" || ! "${PRIVILEGE[@]}" test -s "$cf"; then
    echo "Required Compose file missing or empty (refusing partial recreation): $cf" >&2
    exit 1
  fi
done

# An older override can hide settings added to this checkout since; find out before anything changes.
config_args=(check --container "$CONTAINER")
for cf in "${COMPOSE_FILES[@]}"; do config_args+=(--compose-file "$cf"); done
if [[ -f "$ENV_FILE" ]]; then config_args+=(--env-file "$ENV_FILE"); fi
if [[ "${DANK_WP_DOCKER_DIRECT:-0}" == "1" ]]; then config_args+=(--direct-docker); fi
if ! python3 "$ROOT/scripts/dank_wordpress_config.py" "${config_args[@]}"; then
  echo "WordPress configuration preflight failed; nothing was changed." >&2
  exit 1
fi

TAX_ENFORCEMENT_BEFORE="$("${DOCKER[@]}" exec "$CONTAINER" sh -c 'printf "%s" "${WP_TAX_ENFORCEMENT_ACTIVE:-<unset>}"' </dev/null)"
echo "  WP_TAX_ENFORCEMENT_ACTIVE_BEFORE=$TAX_ENFORCEMENT_BEFORE"

for name in "${PLUGINS[@]}"; do
  src="$ROOT/wordpress/dank-mu-plugins/$name"
  if [[ ! -f "$src" || ! -s "$src" || -L "$src" ]]; then
    echo "Missing or invalid MU plugin source: $src" >&2
    exit 1
  fi
  "${DOCKER[@]}" exec -i "$CONTAINER" php -l < "$src" >/dev/null
  echo "  PHP_LINT_OK: $name"
done

echo "==> [2/5] Preparing MU plugin host permissions"
if (( DRY_RUN )); then
  echo "  DRY_RUN: would run bash scripts/dank-wordpress-mu-preflight.sh --prepare"
else
  bash "$ROOT/scripts/dank-wordpress-mu-preflight.sh" --prepare
fi

echo "==> [3/5] Checking container bind mounts and inode freshness"
if bash "$ROOT/scripts/dank-wordpress-mu-preflight.sh" --check "$CONTAINER"; then
  echo "  All MU plugin bind mounts match current Git checkout."
else
  if (( DRY_RUN )); then
    echo "  DRY_RUN: bind-mount refresh would recreate only dank-wordpress using: ${COMPOSE_FILES[*]}" >&2
    exit 1
  fi
  if [[ -z "$COMPOSE_PROJECT" ]]; then
    echo "Cannot refresh bind mounts without a Compose project name (--project)." >&2
    exit 1
  fi
  compose_args=()
  if [[ -f "$ENV_FILE" ]]; then
    compose_args+=(--env-file "$ENV_FILE")
  fi
  compose_args+=(-p "$COMPOSE_PROJECT")
  for cf in "${COMPOSE_FILES[@]}"; do
    compose_args+=(-f "$cf")
  done
  if [[ -n "$COMPOSE_WORKDIR" && -d "$COMPOSE_WORKDIR" ]]; then
    cd "$COMPOSE_WORKDIR"
  fi
  # A plugin refresh must not also change WordPress itself: same image, never pulled.
  image_before="$("${DOCKER[@]}" inspect --format '{{.Image}}' "$CONTAINER")"
  image_name="$("${DOCKER[@]}" compose "${compose_args[@]}" config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["dank-wordpress"]["image"])')"
  image_next="$("${DOCKER[@]}" image inspect --format '{{.Id}}' "$image_name")"
  if [[ -z "$image_before" || "$image_next" != "$image_before" ]]; then
    echo "The Compose configuration names another WordPress image ($image_name) than the running one. Restore the runtime override or review the image change separately." >&2
    exit 1
  fi
  echo "==> Refreshing dank-wordpress container with complete Compose configuration"
  "${DOCKER[@]}" compose "${compose_args[@]}" up -d --force-recreate --no-deps --pull never dank-wordpress
  if [[ "$("${DOCKER[@]}" inspect --format '{{.Image}}' "$CONTAINER")" != "$image_before" ]]; then
    echo "ERROR: the WordPress image changed during the refresh" >&2
    exit 1
  fi
  echo "  IMAGE_UNCHANGED: $image_before"
  sleep 3
  bash "$ROOT/scripts/dank-wordpress-mu-preflight.sh" --check "$CONTAINER"
fi

echo "==> [4/5] Verifying WordPress runtime configuration and preserved enforcement state"
TAX_ENFORCEMENT_AFTER="$("${DOCKER[@]}" exec "$CONTAINER" sh -c 'printf "%s" "${WP_TAX_ENFORCEMENT_ACTIVE:-<unset>}"' </dev/null)"
echo "  WP_TAX_ENFORCEMENT_ACTIVE_AFTER=$TAX_ENFORCEMENT_AFTER"
if [[ "$TAX_ENFORCEMENT_AFTER" != "$TAX_ENFORCEMENT_BEFORE" ]]; then
  echo "ERROR: WP_TAX_ENFORCEMENT_ACTIVE changed unexpectedly ($TAX_ENFORCEMENT_BEFORE -> $TAX_ENFORCEMENT_AFTER)" >&2
  exit 1
fi
"${DOCKER[@]}" exec "$CONTAINER" php -r '
  require "/var/www/html/wp-load.php";
  if (function_exists("WC")) {
    $emails = WC()->mailer()->get_emails();
    $ro = array_values(array_filter(array_keys($emails), function($k) { return strpos($k, "WC_Email_RootedOps_") === 0; }));
    echo "  WC_ROOTEDOPS_EMAIL_CLASSES=" . count($ro) . " (" . implode(", ", $ro) . ")\n";
    if (count($ro) < 1) {
      fwrite(STDERR, "ERROR: no WC_Email_RootedOps_* classes registered\n");
      exit(1);
    }
  } else {
    echo "  WC_ROOTEDOPS_EMAIL_CLASSES=unavailable\n";
  }
' </dev/null

echo "==> [5/5] Verifying WordPress HTTP health"
if (( SKIP_HTTP )); then
  echo "  HTTP health check skipped (--skip-http)."
else
  code="$(curl -fsS -o /dev/null -w '%{http_code}' --max-time 15 "$SITE_URL")"
  echo "  HTTP_STATUS=$code ($SITE_URL)"
  if [[ "$code" != "200" && "$code" != "301" && "$code" != "302" ]]; then
    echo "Unexpected HTTP status from $SITE_URL: $code" >&2
    exit 1
  fi
fi

echo "DEPLOY_WORDPRESS_OK: container=$CONTAINER revision=$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"

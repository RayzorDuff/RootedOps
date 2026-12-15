#!/usr/bin/env bash
# Repeatable operator deployment for Dank WordPress MU plugins and runtime verification.
# Preserves WordPress data, mailer settings, and checkout tax enforcement flags.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="${DANK_WP_CONTAINER:-dank-store-test-dank-wordpress-1}"
COMPOSE_FILE="${DANK_WP_COMPOSE_FILE:-$ROOT/docker-compose.dank-store.yml}"
COMPOSE_PROJECT="${DANK_WP_COMPOSE_PROJECT:-dank-store-test}"
ENV_FILE="${DANK_WP_ENV_FILE:-$ROOT/.env}"
SITE_URL="${DANK_WP_SITE_URL:-https://dankmushrooms.net/}"
DRY_RUN=0
SKIP_HTTP=0

usage() {
  cat <<'EOF' >&2
Usage: bash scripts/deploy_wordpress.sh [options]

Options:
  --container NAME        WordPress container name (default: dank-store-test-dank-wordpress-1)
  --compose-file PATH     Compose file for bind-mount refresh (default: <repo>/docker-compose.dank-store.yml)
  --project NAME          Docker Compose project name (default: dank-store-test)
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
    --compose-file) COMPOSE_FILE="$2"; shift 2 ;;
    --project) COMPOSE_PROJECT="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    --url) SITE_URL="$2"; shift 2 ;;
    --skip-http) SKIP_HTTP=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1" >&2; usage ;;
  esac
done

DOCKER=(sudo docker)
if [[ "${DANK_WP_DOCKER_DIRECT:-0}" == "1" ]]; then
  DOCKER=(docker)
fi

PLUGINS=(
  rootedops-customer-webhook.php
  rootedops-fulfillment.php
  rootedops-ecwid-history.php
  rootedops-shipping-default.php
  rootedops-jurisdiction.php
)

echo "==> [1/5] Verifying WordPress container and MU plugin syntax"
if ! "${DOCKER[@]}" inspect --format '{{.State.Running}}' "$CONTAINER" | grep -qx true; then
  echo "WordPress container is not running: $CONTAINER" >&2
  exit 1
fi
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
    echo "  DRY_RUN: bind-mount refresh would recreate only dank-wordpress via compose." >&2
    exit 1
  fi
  if [[ ! -f "$COMPOSE_FILE" ]]; then
    echo "Compose file not found for bind-mount refresh: $COMPOSE_FILE" >&2
    exit 1
  fi
  echo "==> Refreshing dank-wordpress container to pick up updated Git MU plugin inodes"
  compose_args=(-p "$COMPOSE_PROJECT" -f "$COMPOSE_FILE")
  if [[ -f "$ENV_FILE" ]]; then
    compose_args=(--env-file "$ENV_FILE" "${compose_args[@]}")
  fi
  "${DOCKER[@]}" compose "${compose_args[@]}" up -d --force-recreate --no-deps dank-wordpress
  sleep 3
  bash "$ROOT/scripts/dank-wordpress-mu-preflight.sh" --check "$CONTAINER"
fi

echo "==> [4/5] Verifying WordPress runtime configuration (preserving enforcement state)"
"${DOCKER[@]}" exec "$CONTAINER" php -r '
  require "/var/www/html/wp-load.php";
  $active = getenv("WP_TAX_ENFORCEMENT_ACTIVE");
  echo "WP_TAX_ENFORCEMENT_ACTIVE=" . ($active === false ? "<unset>" : $active) . "\n";
  if (function_exists("WC")) {
    $emails = WC()->mailer()->get_emails();
    $ro = array_values(array_filter(array_keys($emails), function($k) { return strpos($k, "WC_Email_RootedOps_") === 0; }));
    echo "WC_ROOTEDOPS_EMAIL_CLASSES=" . count($ro) . " (" . implode(", ", $ro) . ")\n";
  } else {
    echo "WC_ROOTEDOPS_EMAIL_CLASSES=unavailable\n";
  }
'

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

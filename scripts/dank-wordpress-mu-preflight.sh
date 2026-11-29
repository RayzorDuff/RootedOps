#!/usr/bin/env bash
# Only the three tracked public-code MU plugins; never chmod secrets or backups.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
plugins=(rootedops-customer-webhook.php rootedops-fulfillment.php rootedops-ecwid-history.php)
target=/var/www/html/wp-content/mu-plugins
usage() {
  echo "Usage: bash scripts/dank-wordpress-mu-preflight.sh --prepare | --check CONTAINER" >&2
  exit 2
}
case "${1:-}" in
  --prepare) [[ $# == 1 ]] || usage ;;
  --check) [[ $# == 2 ]] || usage ;;
  *) usage ;;
esac
for name in "${plugins[@]}"; do
  file="$root/wordpress/dank-mu-plugins/$name"
  if [[ ! -f "$file" || -L "$file" ]]; then
    echo "Missing or unexpected plugin source: $file" >&2
    exit 1
  fi
done
if [[ "$1" == --prepare ]]; then
  for name in "${plugins[@]}"; do
    chmod 0644 "$root/wordpress/dank-mu-plugins/$name"
    echo "PREPARED: $name"
  done
  exit 0
fi
container="$2"
if [[ "$(sudo docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$container")" != dank-wordpress ]]; then
  echo "Not the Dank WordPress Compose service: $container" >&2
  exit 1
fi
failed=0
for name in "${plugins[@]}"; do
  file="$root/wordpress/dank-mu-plugins/$name"
  if ! host_hash="$(sha256sum "$file")"; then
    echo "UNREADABLE HOST SOURCE: $name" >&2
    failed=1
    continue
  fi
  if ! live_hash="$(sudo docker exec --user www-data "$container" sha256sum "$target/$name")"; then
    echo "UNREADABLE CONTAINER PLUGIN: $name" >&2
    failed=1
    continue
  fi
  if [[ "${host_hash%% *}" != "${live_hash%% *}" ]]; then
    echo "STALE OR DIFFERENT CONTAINER PLUGIN: $name" >&2
    failed=1
    continue
  fi
  echo "READABLE AND MATCHES CHECKOUT: $name"
done
if (( failed )); then
  echo "Run --prepare, repeat --check, and if still failing inspect mounts and recreate only the verified WordPress service in an approved window." >&2
  exit 1
fi

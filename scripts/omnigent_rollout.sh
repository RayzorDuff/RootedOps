#!/usr/bin/env bash
# Initial rollout scaffold. Deliberately backup-only; activation requires worker implementation/review.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT"
mode="${1:---plan}"
case "$mode" in --plan|--backup) ;; *) echo "Usage: bash scripts/omnigent_rollout.sh [--plan|--backup]" >&2; exit 2;; esac
[[ "$(id -u)" != 0 ]] || { echo "Run as the repository operator, not root" >&2; exit 2; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "Tracked checkout is dirty" >&2; exit 2; }
python3 scripts/check_omnigent_config.py --env-file "$ROOT/.env"
echo "Source revision: $(git rev-parse HEAD)"
echo "Scope: Omnigent application and database backup only; no restart or deployment"
if [[ "$mode" == --plan ]]; then exit 0; fi
STATE="$HOME/.local/state/rootedops/omnigent-rollout"
mkdir -p "$STATE"
chmod 700 "$STATE"
exec 9>"$STATE/rollout.lock"
flock -n 9 || { echo "Another rollout is active" >&2; exit 2; }
B="$(mktemp -d "$STATE/component-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
trap 'echo "Backup incomplete; preserve private evidence at $B" >&2' ERR
sudo docker inspect omnigent > "$B/omnigent-inspect.json"
sudo docker inspect omnigent-postgres > "$B/postgres-inspect.json"
sudo docker inspect --format '{{.Image}}' omnigent > "$B/image-id"
git rev-parse HEAD > "$B/revision"
cp "$ROOT/.env" "$B/production.env"
cp "$ROOT/docker/docker-compose.yml" "$B/docker-compose.yml"
sudo docker exec omnigent-postgres sh -ec 'pg_dump -Fc -U "${POSTGRES_USER:-omnigent}" -d "${POSTGRES_DB:-omnigent}"' > "$B/omnigent.dump"
sudo docker exec -i omnigent-postgres pg_restore --list < "$B/omnigent.dump" > "$B/dump-list.txt"
sudo docker cp omnigent:/data - > "$B/application-data.tar"
tar -tf "$B/application-data.tar" > "$B/archive-list.txt"
# Online copies are not an atomic database/files snapshot. Require a reviewed
# quiescence/consistency strategy before this can authorize a rollout.
(cd "$B"; find . -maxdepth 1 -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS; sha256sum -c SHA256SUMS)
echo "Private online backup evidence: $B"
echo "No activation authorized. Restore acceptance and consistency checks remain required."

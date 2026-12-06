#!/usr/bin/env bash
# Private consistent snapshot of the separate disposable Omnigent evaluation stack.
set -Eeuo pipefail
umask 077
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
STACK="$ROOT/deploy/omnigent-eval"
PROJECT=rootedops-omnigent-eval
COMPOSE=(docker compose --project-name "$PROJECT" --project-directory "$STACK" -f "$STACK/compose.yaml" --env-file "$STACK/.env")
[[ $# == 1 ]] || { echo "usage: $0 PRIVATE_BACKUP_PARENT" >&2; exit 2; }
parent="$1"
[[ "$parent" = /* && -d "$parent" && ! -L "$parent" ]] || { echo "Backup parent must be an existing absolute directory, not a symlink" >&2; exit 2; }
mode="$(stat -c '%a' "$parent")"
(( (8#$mode & 077) == 0 )) || { echo "Backup parent must be private (no group or other permissions)" >&2; exit 2; }
[[ -f "$STACK/.env" && ! -L "$STACK/.env" ]] || { echo "Evaluation .env is missing or unsafe" >&2; exit 2; }
[[ "$(stat -c '%a' "$STACK/.env")" == 600 ]] || { echo "Evaluation .env must have mode 0600" >&2; exit 2; }
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" ps --status running --services | grep -qx omnigent || { echo "Omnigent evaluation server must be running before snapshot" >&2; exit 2; }
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$parent/omnigent-eval-$stamp"
mkdir -m 700 -- "$target"
started=0
restart_server() {
  if (( started )); then "${COMPOSE[@]}" start omnigent >/dev/null || true; fi
}
trap restart_server EXIT
"${COMPOSE[@]}" stop omnigent >/dev/null
started=1
"${COMPOSE[@]}" exec -T postgres pg_dump -U omnigent -d omnigent --format=custom --no-owner --no-acl > "$target/database.dump"
"${COMPOSE[@]}" exec -T omnigent python -c 'import sys,tarfile; t=tarfile.open(fileobj=sys.stdout.buffer, mode="w|gz"); t.add("/data/artifacts", arcname="."); t.close()' > "$target/artifacts.tar.gz"
cp "$STACK/.env" "$target/.env"
cp "$STACK/compose.yaml" "$target/compose.yaml"
git -C "$ROOT" rev-parse HEAD > "$target/rootedops-revision.txt" 2>/dev/null || printf '%s\n' unknown > "$target/rootedops-revision.txt"
{
  printf '%s\n' 'Configured Omnigent: ghcr.io/omnigent-ai/omnigent-server:v0.24.0' 'Configured PostgreSQL: postgres:16.14-alpine3.22'
  for service in postgres omnigent; do
    container="$("${COMPOSE[@]}" ps -q "$service")"
    docker inspect --format '{{.Config.Image}} {{.Image}}' "$container"
  done
} > "$target/image-versions.txt"
(
  cd "$target"
  sha256sum .env compose.yaml database.dump artifacts.tar.gz rootedops-revision.txt image-versions.txt > SHA256SUMS
)
trap - EXIT
"${COMPOSE[@]}" start omnigent >/dev/null
echo "Private evaluation backup created: $target"

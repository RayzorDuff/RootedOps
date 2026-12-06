#!/usr/bin/env bash
# Restore an evaluation backup into new project/volumes. Starts PostgreSQL only.
set -Eeuo pipefail
umask 077
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
[[ $# == 2 ]] || { echo "usage: $0 VERIFIED_BACKUP ABSOLUTE_NEW_DIRECTORY" >&2; exit 2; }
backup="$1"
target="$2"
[[ -d "$backup" && ! -L "$backup" && -f "$backup/SHA256SUMS" && ! -L "$backup/SHA256SUMS" ]] || { echo "Backup directory or checksum manifest is unsafe" >&2; exit 2; }
[[ "$target" = /* && ! -e "$target" && ! -L "$target" && -d "$(dirname -- "$target")" ]] || { echo "Restore target must be an absolute, nonexistent directory with an existing parent" >&2; exit 2; }
parent_mode="$(stat -c '%a' "$(dirname -- "$target")")"
(( (8#$parent_mode & 077) == 0 )) || { echo "Restore parent must be private" >&2; exit 2; }
(
 cd "$backup"
 sha256sum --check --quiet SHA256SUMS
)
for f in .env compose.yaml database.dump artifacts.tar.gz rootedops-revision.txt image-versions.txt; do
  [[ -f "$backup/$f" && ! -L "$backup/$f" ]] || { echo "Required backup file is missing or unsafe: $f" >&2; exit 2; }
done
mkdir -m 700 -- "$target"
cp "$backup/compose.yaml" "$target/compose.yaml"
cp "$backup/database.dump" "$target/database.dump"
cp "$backup/artifacts.tar.gz" "$target/artifacts.tar.gz"
cp "$backup/rootedops-revision.txt" "$target/rootedops-revision.txt"
cp "$backup/image-versions.txt" "$target/image-versions.txt"
python3 - "$backup/.env" "$target/.env" <<'PY'
import os
from pathlib import Path
import re
import secrets
import stat
import sys

source, destination = map(Path, sys.argv[1:])
if source.is_symlink() or not stat.S_ISREG(source.lstat().st_mode):
    raise SystemExit("Unsafe source .env in backup")
if stat.S_IMODE(source.stat().st_mode) != 0o600:
    raise SystemExit("Backup .env must have mode 0600")
overrides = {
    "POSTGRES_PASSWORD": secrets.token_hex(32),
    "OMNIGENT_OIDC_COOKIE_SECRET": secrets.token_hex(32),
    "OMNIGENT_ACCOUNTS_COOKIE_SECRET": secrets.token_hex(32),
    "OMNIGENT_ACCOUNTS_BASE_URL": "http://127.0.0.1:18081",
    "OMNIGENT_AUTH_PROVIDER": "accounts",
    "OMNIGENT_AUTH_ENABLED": "1",
    "OMNIGENT_OIDC_ISSUER": "",
    "OMNIGENT_OIDC_CLIENT_ID": "",
    "OMNIGENT_OIDC_CLIENT_SECRET": "",
    "OMNIGENT_OIDC_ALLOWED_DOMAINS": "",
    "OMNIGENT_DOMAIN": "",
    "OMNIGENT_EVAL_PORT": "18081",
}
lines = source.read_text().splitlines()
seen = set()
result = []
for line in lines:
    match = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
    if match and match.group(1) in overrides:
        key, value = match.group(1), overrides[match.group(1)]
        seen.add(key)
        result.append(f"{key}='{value}'")
    else:
        result.append(line)
missing = set(overrides) - seen
if missing:
    raise SystemExit("Backup config lacks expected keys: " + ", ".join(sorted(missing)))
fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as stream:
    stream.write("\n".join(result) + "\n")
PY
chmod 600 "$target/.env"
PROJECT=rootedops-omnigent-restore
COMPOSE=(docker compose --project-name "$PROJECT" --project-directory "$target" -f "$target/compose.yaml" --env-file "$target/.env")
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" up -d postgres
"${COMPOSE[@]}" exec -T postgres pg_restore -U omnigent -d omnigent --clean --if-exists --no-owner --no-acl --exit-on-error < "$target/database.dump"
docker volume create "${PROJECT}_artifact-data" >/dev/null
docker run --rm --network none \
  -v "${PROJECT}_artifact-data:/data" \
  -v "$target/artifacts.tar.gz:/restore.tar.gz:ro" \
  ghcr.io/omnigent-ai/omnigent-server:v0.24.0 \
  python -c 'import tarfile; t=tarfile.open("/restore.tar.gz", "r:gz"); t.extractall("/data/artifacts", filter="data"); t.close()'
"${COMPOSE[@]}" stop postgres
echo "Restore prepared in isolation at: $target"
echo "Only the isolated PostgreSQL service was started; Omnigent and all runner connections remain stopped."
echo "Review host/session records before manually starting this evaluation copy."

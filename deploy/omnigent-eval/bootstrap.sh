#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
python3 - "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env" <<'PY'
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

template = Path(sys.argv[1])
destination = Path(sys.argv[2])
if destination.is_symlink():
    raise SystemExit("Refusing symlinked evaluation .env")
if destination.exists():
    info = destination.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise SystemExit("Evaluation .env must be a regular file")
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise SystemExit("Existing evaluation .env must be owned by this user with mode 0600")
    lines = destination.read_text().splitlines()
else:
    lines = template.read_text().splitlines()

generated = {
    "POSTGRES_PASSWORD": secrets.token_hex(32),
    "OMNIGENT_OIDC_COOKIE_SECRET": secrets.token_hex(32),
    "OMNIGENT_ACCOUNTS_COOKIE_SECRET": secrets.token_hex(32),
}
seen = set()
updated = []
for line in lines:
    match = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
    if match and match.group(1) in generated:
        key, value = match.groups()
        seen.add(key)
        value = value.strip().strip("'").strip('"')
        if value in ("", "__GENERATE__"):
            value = generated[key]
        updated.append(f"{key}='{value}'")
    else:
        updated.append(line)
missing = set(generated) - seen
if missing:
    raise SystemExit("Template is missing required generated settings: " + ", ".join(sorted(missing)))

fd, temporary = tempfile.mkstemp(prefix=".omnigent-env-", dir=destination.parent)
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write("\n".join(updated) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, destination)
finally:
    if os.path.exists(temporary):
        os.unlink(temporary)
print("Private evaluation .env is ready; no secrets were displayed.")
PY

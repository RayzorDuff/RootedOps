#!/usr/bin/env bash
# Source from the development wrappers; run as the ordinary checkout owner.
if [[ $EUID == 0 ]]; then echo "Run as the ordinary user, not sudo." >&2; exit 1; fi
REPO="${MAILFLOW_REPO:-$HOME/mailflow}"
DEV="${MAILFLOW_DEV_DIR:-$HOME/mailflow-dev}"
CPUS="${MAILFLOW_DEV_CPUS:-2}"
MEMORY="${MAILFLOW_DEV_MEMORY:-3g}"
umask 077
mkdir -p "$DEV/logs"
exec 9>"$DEV/development.lock"
flock -n 9 || { echo "Another MailFlow development job is running"; exit 1; }
available=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
[[ $available -ge 5000 ]] || { echo "Need at least 5000 MiB available; found $available"; exit 1; }
cd "$REPO"
[[ -z $(git status --porcelain) ]] || { echo "Commit changes first; tests and builds use committed source"; exit 1; }
SHA=$(git rev-parse HEAD)
SHORT=$(git rev-parse --short=12 HEAD)
sudo -v
docker() { sudo -n /usr/bin/docker "$@"; }
( while sleep 30; do sudo -n -v || exit; done ) 9>&- &
KEEPALIVE=$!

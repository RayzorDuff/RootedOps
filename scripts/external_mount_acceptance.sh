#!/usr/bin/env bash
# Real rclone, FUSE, systemd, Docker and accounts against synthetic files. The alias remote stands
# in for a Drive remote; --devname gives a hand-made mount the remote:path name Drive would show.
# Creates users, units and mounts, so it runs only on a disposable GitHub-hosted runner.
set -euo pipefail
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ]]; then
  echo "Refusing: this acceptance run changes the host and is for disposable GitHub-hosted runners only" >&2
  exit 1
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
POINT=/mnt/rootedpsyche-board
UNIT=rclone-rootedpsyche-board.service
REMOTE=gdrive2:BookWorksSupplements/RootedPsycheBoard
WORK="$(mktemp -d)"
ENV_FILE="$WORK/.env"
export ROOTEDOPS_MOUNT_TIMEOUT_SECONDS=15 ROOTEDOPS_MOUNT_RETRY_SECONDS=2

step() { printf '\n=== %s\n' "$*"; }
fail() {
  echo "ACCEPTANCE FAILED: $*" >&2
  sudo systemctl status "$UNIT" rootedops-board-consumer.service --no-pager || true
  sudo journalctl -u "$UNIT" -u rootedops-board-consumer.service --no-pager | tail -60 || true
  sudo docker ps -a || true
  exit 1
}
mounts() { sudo python3 "$ROOT/scripts/external_mounts.py" "$@" --env-file "$ENV_FILE"; }
compose() { sudo docker compose --env-file "$ENV_FILE" -p docker -f "$ROOT/docker/docker-compose.wordpress.yml" "$@"; }
wordpress() { compose ps -aq rootedpsyche-wordpress; }
running() { [[ "$(sudo docker inspect -f '{{.State.Running}}' "$(wordpress)")" == true ]]; }
eventually() { local _; for _ in $(seq 1 60); do "$@" >/dev/null 2>&1 && return 0; sleep 2; done; return 1; }
reads() { sudo docker exec -u www-data "$(wordpress)" cat '/srv/rootedpsyche-board-meetings/synthetic.txt' | grep -qx synthetic-board-document; }
refused() { local code="$1"; shift; local out; if out="$("$@" 2>&1)"; then fail "expected $code, command passed: $out"; fi
  grep -q "$code" <<<"$out" || fail "expected $code, got: $out"; echo "refused as expected: $code"; }

step "Synthetic operator, unrelated worker account and alias remote"
sudo useradd --create-home boardop
sudo useradd --create-home ai-acceptance
sudo install -d -o boardop -g boardop -m 0700 /srv/synthetic-drive /home/boardop/.config /home/boardop/.config/rclone
sudo -u boardop mkdir -p "/srv/synthetic-drive/BookWorksSupplements/RootedPsycheBoard/Meeting Minutes"
echo synthetic-board-document | sudo -u boardop tee "/srv/synthetic-drive/BookWorksSupplements/RootedPsycheBoard/Meeting Minutes/synthetic.txt" >/dev/null
printf '[gdrive2]\ntype = alias\nremote = /srv/synthetic-drive\n' | sudo -u boardop tee /home/boardop/.config/rclone/rclone.conf >/dev/null
sudo chmod 0600 /home/boardop/.config/rclone/rclone.conf
echo user_allow_other | sudo tee -a /etc/fuse.conf >/dev/null

step "Existing site on legacy paths"
mkdir -p "$WORK/legacy/Meeting Minutes"
cat > "$ENV_FILE" <<ENV
ROOTEDPSYCHE_WP_DB_PASSWORD=synthetic-db
ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD=synthetic-root
ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH="$WORK/legacy/Meeting Minutes"
ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH="$WORK/legacy"
ENV
chmod 600 "$ENV_FILE"
compose up -d --wait --wait-timeout 300
sudo docker exec "$(wordpress)" touch /var/www/html/site-identity-marker
database="$(compose ps -q rootedpsyche-wordpress-db)"

step "Adopt a hand-made unit like the production recovery"
sudo install -d -o boardop -g www-data -m 0750 "$POINT"
sudo tee /etc/systemd/system/$UNIT >/dev/null <<MANUAL
[Unit]
Description=manual recovery mount
[Service]
Type=notify
User=boardop
ExecStart=/usr/bin/rclone mount $REMOTE $POINT --devname=$REMOTE --config=/home/boardop/.config/rclone/rclone.conf --read-only --allow-other --default-permissions --uid=$(id -u boardop) --gid=33 --dir-perms=0550 --file-perms=0440 --umask=000
ExecStop=/bin/fusermount -u $POINT
MANUAL
cp /etc/systemd/system/$UNIT "$WORK/manual.service"
sudo systemctl daemon-reload
sudo systemctl start $UNIT
findmnt -no SOURCE,FSTYPE,OPTIONS "$POINT"
mounts install --operator boardop | tee "$WORK/install.log"
grep -q RESTART_PENDING "$WORK/install.log" || fail "a changed unit must not restart a running mount unasked"
mounts install --operator boardop --restart
mounts install --operator boardop | tee "$WORK/again.log"
! grep -qE 'RESTART_PENDING|Previous units' "$WORK/again.log" || fail "reinstall was not idempotent"

step "Migrate the environment and recreate only WordPress"
refused legacy-env mounts deploy
mounts migrate-env
mounts migrate-env | grep -qx ENV_unchanged || fail "migration not idempotent"
mounts deploy
mounts deploy
mounts verify
reads || fail "consumer cannot read the synthetic document"
[[ "$(compose ps -q rootedpsyche-wordpress-db)" == "$database" ]] || fail "database container was replaced"
sudo docker exec "$(wordpress)" test -f /var/www/html/site-identity-marker || fail "site volume changed"
! sudo -u ai-acceptance ls "$POINT" 2>/dev/null || fail "unrelated account can list the mount"
! sudo -u boardop sh -c "touch $POINT/write-test" 2>/dev/null || fail "mount is writable"

step "Wrong remote, unrelated group member and hung filesystem are refused"
mkdir -p "$WORK/state"
printf '{"remote":"gdrive2:Other"}' > "$WORK/state/rootedpsyche-board.state"
refused wrong-remote sudo env ROOTEDOPS_MOUNT_STATE_DIR="$WORK/state" python3 "$ROOT/scripts/external_mounts.py" verify
sudo gpasswd -a ai-acceptance www-data >/dev/null
refused unrelated-group-member mounts verify
sudo gpasswd -d ai-acceptance www-data >/dev/null
sudo systemctl kill -s STOP $UNIT
started=$SECONDS
refused hung sudo env ROOTEDOPS_MOUNT_TIMEOUT_SECONDS=10 ROOTEDOPS_MOUNT_ATTEMPTS=1 python3 "$ROOT/scripts/external_mounts.py" verify
(( SECONDS - started < 120 )) || fail "hung mount check was not bounded"
sudo systemctl kill -s CONT $UNIT
eventually mounts verify || fail "mount did not answer after resuming"

step "Backup checks as a sudo-capable account, including a remount during a backup"
mkdir -p "$WORK/backup/meta" "$WORK/diagnostics"
python3 - "$WORK/backup/meta/recovery-bundle.json" "$(sudo docker inspect -f '{{.Name}}' "$(wordpress)")" "$POINT" <<'PY'
import json, sys
path, name, point = sys.argv[1], sys.argv[2].lstrip('/'), sys.argv[3]
json.dump({'services': [{'container': name, 'service': 'rootedpsyche-wordpress', 'project': 'rootedpsyche', 'running': True}],
           'binds': [{'source': point + '/Meeting Minutes', 'destination': '/srv/rootedpsyche-board-meetings'},
                     {'source': point, 'destination': '/srv/rootedpsyche-board-supplements'}]}, open(path, 'w'))
PY
health() { BACKUP_DIAGNOSTICS_RUN="$WORK/diagnostics" BACKUP_STABILITY_SECONDS=2 BACKUP_READINESS_SECONDS=120 \
  python3 "$ROOT/scripts/backup_health.py" "$1" "$WORK/backup" "${@:2}"; }
health preflight || fail "preflight refused a healthy system"
health confirm || fail "unchanged mount reported as changed"
before="$(sudo docker inspect -f '{{.State.StartedAt}}' "$(wordpress)")"
sudo systemctl restart $UNIT
rebound() { [[ "$(sudo docker inspect -f '{{.State.StartedAt}}' "$(wordpress)")" != "$before" ]] && reads; }
eventually rebound || fail "consumer not rebound after a mount restart"
refused remounted health confirm
health verify --endpoints || fail "site did not verify after rebind"

step "Crashed rclone recovers and rebinds"
before="$(sudo docker inspect -f '{{.State.StartedAt}}' "$(wordpress)")"
sudo systemctl kill -s KILL $UNIT
eventually rebound || fail "consumer not rebound after rclone crashed"

step "Docker starts while the mount is down (boot order), then the mount arrives"
sudo systemctl stop $UNIT
sudo systemctl restart docker
sleep 10
! running || fail "WordPress started without its documents"
[[ -z "$(sudo ls -A "$POINT")" ]] || fail "a fallback directory was created under the mountpoint"
sudo docker inspect -f '{{.State.Running}}' "$database" | grep -qx true || fail "database depends on the mount"
sudo systemctl start $UNIT
eventually reads || fail "WordPress did not start once the mount arrived"

step "A deliberate stop is preserved"
sudo docker stop "$(wordpress)" >/dev/null
sudo systemctl restart $UNIT
sleep 20
! running || fail "a deliberately stopped consumer was started"
sudo docker start "$(wordpress)" >/dev/null

step "Rollback restores the hand-made unit and it serves the documents again"
mounts rollback
cmp "$WORK/manual.service" /etc/systemd/system/$UNIT || fail "the hand-made unit was not restored"
[[ ! -e /etc/systemd/system/rootedops-board-consumer.service ]] || fail "the consumer unit was left behind"
# The runbook's commands after a rollback.
sudo systemctl restart $UNIT
sudo docker restart "$(wordpress)" >/dev/null
eventually reads || fail "documents unavailable after rollback"
! sudo -u ai-acceptance ls "$POINT" 2>/dev/null || fail "unrelated account can list the mount after rollback"
echo
echo "EXTERNAL_MOUNT_ACCEPTANCE_OK"

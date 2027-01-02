#!/bin/sh
# Synthetic Authentik only. The browser enters the disposable server namespace.
set -eu
cd "$(dirname "$0")/../.."
umask 077
evaluation=${ORGWORKS_EVALUATION_SECONDS:-0}
case "$evaluation" in ''|*[!0-9]*) exit 2 ;; esac
[ "$evaluation" -le 15000 ] || exit 2
export ORGWORKS_EVALUATION_SECONDS="$evaluation"
published=${ORGWORKS_NATIVE_PUBLISHED:-0}
case "$published" in 0|1) ;; *) exit 2 ;; esac
native_origin=
browser_script=tests/orgworks/native-browser-worker.cjs
binder=bind_panel.py
if [ "$published" -eq 1 ]; then
    native_origin=https://panel.orgworks.test:18446
    browser_script=tests/orgworks/native-published.cjs
    binder=bind_native.py
fi
fixture=$(mktemp -d /tmp/orgworks-authentik.XXXXXXXX)
name=${fixture##*/}
python_bin=${ORGWORKS_PYTHON:-python3}
node_bin=${ORGWORKS_NODE_BIN:-node}
auth_image=${ORGWORKS_AUTHENTIK_IMAGE:-ghcr.io/goauthentik/server@sha256:1675a017c46ba7f4f15333aeafeeb64538c581673bcbcd36af872cdf7de4e7f7}
n8n_image=${ORGWORKS_N8N_IMAGE:-n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2}
network=
db=
auth_worker=
auth_server=
appsmith=
worker=
gateway_pid=
proxy_pid=
viewer_pid=
relay_pid=
cleanup() {
    for process in "$relay_pid" "$viewer_pid" "$gateway_pid" "$proxy_pid"; do
        if [ -n "$process" ]; then sudo -n kill "$process" 2>/dev/null || true; fi
    done
    for container in "$appsmith" "$worker" "$auth_server" "$auth_worker" "$db"; do
        if [ -n "$container" ]; then sudo -n docker container rm -fv "$container" >/dev/null 2>&1 || true; fi
    done
    if [ -n "$network" ]; then sudo -n docker network rm "$network" >/dev/null 2>&1 || true; fi
    "$python_bin" -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$fixture"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
network=$(sudo -n docker network create --internal "$name")
password=$(openssl rand -hex 24)
key=$(openssl rand -hex 48)
bootstrap=$(openssl rand -hex 32)
bootstrap_password=$(openssl rand -hex 16)
printf 'POSTGRES_DB=authentik\nPOSTGRES_PASSWORD=%s\n' "$password" >"$fixture/postgres.env"
cat >"$fixture/authentik.env" <<ENV
AUTHENTIK_POSTGRESQL__HOST=db
AUTHENTIK_POSTGRESQL__NAME=authentik
AUTHENTIK_POSTGRESQL__USER=postgres
AUTHENTIK_POSTGRESQL__PASSWORD=$password
AUTHENTIK_SECRET_KEY=$key
AUTHENTIK_ERROR_REPORTING__ENABLED=false
AUTHENTIK_BOOTSTRAP_TOKEN=$bootstrap
AUTHENTIK_BOOTSTRAP_PASSWORD=$bootstrap_password
ENV
db=$(sudo -n docker run -d --pull never --network "$network" --network-alias db \
    --env-file "$fixture/postgres.env" postgres:16)
auth_run() {
    sudo -n docker run -d --pull never --network "$network" --memory 2g --cpus 2 \
        --env-file "$fixture/authentik.env" "$auth_image" "$1"
}
auth_worker=$(auth_run worker)
auth_server=$(auth_run server)
appsmith=$(sudo -n docker run -d --pull never --network "$network" --memory 4g --cpus 2 \
    -e APPSMITH_DISABLE_TELEMETRY=true -e APPSMITH_DISABLE_INTERCOM=true \
    -e APPSMITH_AIRGAP_ENABLED=true -e APPSMITH_DISABLE_PYLON=true \
    -e APPSMITH_DISABLE_BETTERBUGS=true appsmith/appsmith-ce:v2.4.2)
printf '%s' "$bootstrap" >"$fixture/token"
unlink "$fixture/postgres.env"
unlink "$fixture/authentik.env"
unset password key bootstrap bootstrap_password
pid=$(sudo -n docker inspect "$auth_server" --format '{{.State.Pid}}')
attempt=0
until sudo -n nsenter -n -t "$pid" curl -fsS http://127.0.0.1:9000/-/health/ready/ >/dev/null 2>&1; do
    attempt=$((attempt+1))
    if [ "$attempt" -gt 150 ]; then
        echo 'Isolated Authentik did not become ready' >&2
        exit 1
    fi
    sleep 2
done
sudo -n nsenter -n -t "$pid" sh -c 'openssl s_client -connect 127.0.0.1:9443 -servername localhost </dev/null 2>/dev/null | openssl x509' >"$fixture/certificate.pem"
native() {
    sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- env "$@"
}
auth_check() {
    native "PYTHONPATH=$PWD/integrations/orgworks/providers:$PWD/integrations/orgworks/gateway" \
        "$python_bin" tests/orgworks/authentik_native.py "$fixture" "$1"
}
sql() {
    sudo -n docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"
}
gateway_password=$(openssl rand -hex 24)
worker_password=$(openssl rand -hex 24)
printf '%s' "$gateway_password" >"$fixture/gateway-password"
sql <<SQL
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE gateway_login LOGIN PASSWORD '$gateway_password' IN ROLE orgworks_gateway;
CREATE ROLE worker_login LOGIN PASSWORD '$worker_password' IN ROLE orgworks_worker;
CREATE DATABASE orgworks;
SQL
unset gateway_password
for migration in integrations/orgworks/migrations/*.sql; do
    sql -d orgworks <"$migration"
done
sudo -n docker inspect "$db" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' >"$fixture/db-address"
sql -d orgworks < integrations/orgworks/synthetic/provider.sql
sql -d orgworks -c 'GRANT orgworks_synthetic_worker TO worker_login'
auth_check ready
auth_check panel_setup
sql -d orgworks <"$fixture/actors.sql"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=DNS:appsmith.orgworks.test,DNS:panel.orgworks.test -keyout "$fixture/server.key" -out "$fixture/server.crt" \
    >"$fixture/openssl.log" 2>&1
app_address=$(sudo -n docker inspect "$appsmith" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
cat >"$fixture/nginx.conf" <<NGINX
pid $fixture/nginx.pid;
error_log $fixture/proxy.log;
events {}
http {
  access_log off;
  server {
    listen 127.0.0.1:18444 ssl;
    ssl_certificate $fixture/server.crt;
    ssl_certificate_key $fixture/server.key;
    client_max_body_size 20m;
    location / {
      proxy_pass http://$app_address;
      proxy_set_header Host \$http_host;
      proxy_set_header X-Forwarded-Proto https;
      proxy_set_header X-Forwarded-Port 18444;
      proxy_set_header Upgrade \$http_upgrade;
      proxy_set_header Connection upgrade;
    }
  }
}
NGINX
sudo -n nsenter -n -t "$pid" nginx -p "$fixture" -c "$fixture/nginx.conf"
proxy_pid=$(cat "$fixture/nginx.pid")
sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- env \
  "PYTHONPATH=$PWD/integrations/orgworks/providers:$PWD/integrations/orgworks/gateway" \
  "ORGWORKS_NATIVE_ORIGIN=$native_origin" "$python_bin" tests/orgworks/authentik_native.py "$fixture" panel_serve >"$fixture/gateway.log" 2>&1 &
gateway_launcher=$!
attempt=0
while [ ! -f "$fixture/gateway.pid" ]; do
    kill -0 "$gateway_launcher" 2>/dev/null || { tail -12 "$fixture/gateway.log"; exit 1; }
    attempt=$((attempt+1))
    [ "$attempt" -lt 30 ] || exit 1
    sleep 1
done
gateway_pid=$(cat "$fixture/gateway.pid")
"$python_bin" integrations/orgworks/appsmith/"$binder" https://panel.orgworks.test:18443 "$fixture/bound.json"
if [ "$published" -eq 1 ]; then
    native "$node_bin" tests/orgworks/native-viewer.cjs "$fixture" "$app_address" >"$fixture/viewer.log" 2>&1 &
    viewer_launcher=$!
    attempt=0
    until [ -f "$fixture/viewer.pid" ]; do
        kill -0 "$viewer_launcher" 2>/dev/null || exit 1
        attempt=$((attempt + 1))
        [ "$attempt" -lt 15 ] || exit 1
        sleep 1
    done
    viewer_pid=$(cat "$fixture/viewer.pid")
fi
cat >"$fixture/credentials.json" <<JSON
[{"id":"OrgWorksFixture1","name":"OrgWorks synthetic ledger","type":"postgres","data":{"host":"db","database":"orgworks","user":"worker_login","password":"$worker_password","port":5432,"ssl":"disable"}}]
JSON
unset worker_password
chmod 644 "$fixture/credentials.json"
# Copy only the synthetic credential file into the privately owned container.
worker=$(sudo -n docker run -d --pull never --network "$network" --entrypoint sh \
    -e N8N_DIAGNOSTICS_ENABLED=false -e N8N_VERSION_NOTIFICATIONS_ENABLED=false \
    -e EXECUTIONS_DATA_SAVE_ON_ERROR=none -e EXECUTIONS_DATA_SAVE_ON_SUCCESS=none \
    -e EXECUTIONS_DATA_SAVE_MANUAL_EXECUTIONS=false \
    -v "$PWD/n8n:/workflows:ro" "$n8n_image" -c 'sleep "$1"' worker-lifetime "$((900 + evaluation))")
sudo -n docker cp "$fixture/credentials.json" "$worker:/tmp/credentials.json"
if ! sudo -n docker exec "$worker" sh -ec '
    n8n import:credentials --input=/tmp/credentials.json
    n8n import:workflow --input=/workflows/orgworks-ledger-synthetic-mailbox.json
    n8n import:workflow --input=/workflows/orgworks-ledger-synthetic-worker.json
    n8n publish:workflow --id=OrgWorksLedger01
' >"$fixture/n8n-import.log" 2>&1; then
    echo 'Could not import synthetic credentials or ledger workflows' >&2
    sed -n '/^Error importing/p; /^Could not /p; /^sh: /p' "$fixture/n8n-import.log"
    exit 1
fi
sudo -n docker exec --user 0 "$worker" unlink /tmp/credentials.json
tick() {
    if ! sudo -n docker exec "$worker" n8n execute --id=OrgWorksLedger02 --rawOutput >"$fixture/n8n-execute.log" 2>&1; then
        sed -n '/^Error executing workflow/p; /^Execution error:/,+3p' "$fixture/n8n-execute.log"
        return 1
    fi
}
attempt=0
until [ "$(sudo -n docker inspect "$appsmith" --format '{{.State.Health.Status}}')" = healthy ]; do
    attempt=$((attempt+1))
    [ "$attempt" -lt 60 ] || exit 1
    sleep 3
done
# Make both synthetic hosts resolvable only within this browser process tree.
printf '%s\n' '127.0.0.1 localhost appsmith.orgworks.test panel.orgworks.test' >"$fixture/hosts"
sudo -n nsenter -n -t "$pid" unshare --mount --propagation private sh -ec '
    mount --bind "$1" /etc/hosts
    shift
    exec runuser -u "$1" -- env "$2" "$3" "$4" "$5" "$6" "$7" "$8"
' isolated-browser "$fixture/hosts" "$(id -un)" \
    "ORGWORKS_PLAYWRIGHT=${ORGWORKS_PLAYWRIGHT:-playwright}" "ORGWORKS_EVALUATION_SECONDS=$evaluation" "ORGWORKS_DIAGNOSTIC_DIR=${ORGWORKS_DIAGNOSTIC_DIR:-}" "ORGWORKS_CAPTURE_DIR=${ORGWORKS_CAPTURE_DIR:-}" "$node_bin" "$browser_script" "$fixture" \
    >"$fixture/browser.log" 2>&1 &
browser_pid=$!
await_browser() {
    attempt=0
    while [ ! -f "$fixture/$1" ]; do
        if ! kill -0 "$browser_pid" 2>/dev/null || [ "$attempt" -ge 120 ]; then
            printf 'Isolated OrgWorks browser did not reach the %s stage\n' "$1" >&2
            cat "$fixture/browser.log"
            exit 1
        fi
        attempt=$((attempt+1))
        sleep 1
    done
}
advance_until() {
    attempts=0
    while [ "$(sql -d orgworks -Atc "$2")" != t ]; do
        attempts=$((attempts + 1))
        if [ "$attempts" -gt 8 ]; then
            printf 'Synthetic OrgWorks worker did not reach the %s checkpoint\n' "$1" >&2
            exit 1
        fi
        tick
    done
}
await_browser approved
advance_until mailbox-access "SELECT EXISTS (
    SELECT FROM orgworks.step WHERE name = 'mailbox_access' AND state = 'awaiting_user'
)"
sql -d orgworks <<'SQL'
UPDATE orgworks.step SET state = 'completed' WHERE name = 'mailbox_access' AND state = 'awaiting_user';
SQL
advance_until collaboration "SELECT EXISTS (
    SELECT FROM orgworks.step WHERE name = 'collaboration'
    AND provider = 'google_essentials' AND state = 'awaiting_admin'
)"
touch "$fixture/checkpoint"
await_browser acknowledged
advance_until activation "SELECT count(*) = 2 FROM orgworks.step
    WHERE name = 'activation' AND state = 'awaiting_user'"
touch "$fixture/completed"
await_browser remove-org-grant
sql -d orgworks -c "DELETE FROM orgworks.administrator
    WHERE organization='dank' AND actor='10000000-0000-4000-8000-000000000002'"
touch "$fixture/org-grant-removed"
wait "$browser_pid" || { cat "$fixture/browser.log"; exit 1; }
cat "$fixture/browser.log"
test "$(sql -d orgworks -Atc 'SELECT count(*) FROM orgworks_synthetic.mailbox')" = 2
test "$(sql -d orgworks -Atc "SELECT count(*) FROM orgworks.request WHERE created_by = approved_by AND (organization,created_by) IN (('dank','10000000-0000-4000-8000-000000000002'), ('psyche','10000000-0000-4000-8000-000000000001'))")" = 2
test "$(sql -d orgworks -Atc "SELECT count(*) FROM orgworks.audit WHERE step='collaboration' AND state='completed' AND actor='10000000-0000-4000-8000-000000000002'")" = 1

if [ "$evaluation" -gt 0 ]; then
    sql -d orgworks -c "INSERT INTO orgworks.administrator (organization, actor)
        VALUES ('dank', '10000000-0000-4000-8000-000000000002')"
    native "$python_bin" tests/orgworks/evaluation_relay.py "$fixture" >"$fixture/relay.log" 2>&1 &
    runner=$!
    attempt=0
    until [ -f "$fixture/relay.pid" ]; do
        kill -0 "$runner" 2>/dev/null || exit 1
        attempt=$((attempt + 1))
        [ "$attempt" -lt 20 ] || exit 1
        sleep 1
    done
    relay_pid=$(cat "$fixture/relay.pid")
    printf 'OrgWorks evaluation ready. Private access directory %s\n' "$fixture"
    deadline=$(($(date +%s) + evaluation))
    until [ "$(date +%s)" -ge "$deadline" ] || [ -f "$fixture/stop" ]; do
        if [ "$(sql -d orgworks -Atc "SELECT EXISTS (
            SELECT FROM orgworks.step s JOIN orgworks.request r ON r.id = s.request_id
            WHERE r.approved_at IS NOT NULL AND (s.state IN ('pending','retryable')
                OR (s.state = 'running' AND s.lease_until <= clock_timestamp()))
              AND NOT EXISTS (SELECT FROM orgworks.dependency d JOIN orgworks.step p
                ON (p.request_id,p.name) = (d.request_id,d.prerequisite)
                WHERE (d.request_id,d.step) = (s.request_id,s.name) AND p.state <> 'completed'))")" = t ]; then
            tick
        fi
        sleep 5
    done
fi

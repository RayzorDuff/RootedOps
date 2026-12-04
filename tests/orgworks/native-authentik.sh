#!/bin/sh
# Synthetic Authentik only. The browser enters the disposable server namespace.
set -eu
cd "$(dirname "$0")/../.."
umask 077
fixture=$(mktemp -d /tmp/orgworks-authentik.XXXXXXXX)
name=${fixture##*/}
python_bin=${ORGWORKS_PYTHON:-python3}
node_bin=${ORGWORKS_NODE_BIN:-node}
auth_image=${ORGWORKS_AUTHENTIK_IMAGE:-ghcr.io/goauthentik/server@sha256:1675a017c46ba7f4f15333aeafeeb64538c581673bcbcd36af872cdf7de4e7f7}
network=
db=
auth_worker=
auth_server=
cleanup() {
    for container in "$auth_server" "$auth_worker" "$db"; do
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
db=$(sudo -n docker run -d --pull never --network "$network" --network-alias db \
    -e POSTGRES_DB=authentik -e "POSTGRES_PASSWORD=$password" postgres:16)
auth_run() {
    sudo -n docker run -d --pull never --network "$network" --memory 2g --cpus 2 \
        -e AUTHENTIK_POSTGRESQL__HOST=db -e AUTHENTIK_POSTGRESQL__NAME=authentik \
        -e AUTHENTIK_POSTGRESQL__USER=postgres -e "AUTHENTIK_POSTGRESQL__PASSWORD=$password" \
        -e "AUTHENTIK_SECRET_KEY=$key" -e AUTHENTIK_ERROR_REPORTING__ENABLED=false \
        -e "AUTHENTIK_BOOTSTRAP_TOKEN=$bootstrap" -e "AUTHENTIK_BOOTSTRAP_PASSWORD=$bootstrap_password" "$auth_image" "$1"
}
auth_worker=$(auth_run worker)
auth_server=$(auth_run server)
printf '%s' "$bootstrap" >"$fixture/token"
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
auth_check ready
auth_check membership
auth_check setup
native "ORGWORKS_PLAYWRIGHT=${ORGWORKS_PLAYWRIGHT:-playwright}" \
    "$node_bin" tests/orgworks/native-authentik-browser.cjs "$fixture"
auth_check exchange

sql() {
    sudo -n docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"
}
gateway_password=$(openssl rand -hex 24)
printf '%s' "$gateway_password" >"$fixture/gateway-password"
sql <<SQL
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE gateway_login LOGIN PASSWORD '$gateway_password' IN ROLE orgworks_gateway;
CREATE DATABASE orgworks;
SQL
unset gateway_password
for migration in integrations/orgworks/migrations/*.sql; do
    sql -d orgworks <"$migration"
done
sudo -n docker inspect "$db" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' >"$fixture/db-address"
subject=$("$python_bin" -c 'import json,sys; print(json.load(open(sys.argv[1]))["subject"])' "$fixture/access.json")
sql -d orgworks -v "bound_subject=$subject" <<'SQL'
INSERT INTO orgworks.person VALUES ('10000000-0000-4000-8000-000000000001', 'Native OIDC operator');
INSERT INTO orgworks.identity VALUES ('https://127.0.0.1:9443/application/o/orgworks-oidc/', :'bound_subject', '10000000-0000-4000-8000-000000000001');
INSERT INTO orgworks.administrator VALUES ('dank', '10000000-0000-4000-8000-000000000001');
SQL
auth_check gateway

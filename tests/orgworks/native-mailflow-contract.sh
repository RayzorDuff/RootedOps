#!/bin/sh
# Drive the private credential broker against the real, pinned MailFlow backend.
# Source and packages are downloaded first. Every test process then shares one
# network namespace that has only a loopback interface.
set -eu
cd "$(dirname "$0")/../.."
umask 077
repository=${ORGWORKS_MAILFLOW_REPOSITORY:-https://github.com/RayzorDuff/mailflow.git}
revision=${ORGWORKS_MAILFLOW_REVISION:-627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9}
node_image=${ORGWORKS_MAILFLOW_NODE_IMAGE:-node:22-alpine}
python_bin=${ORGWORKS_PYTHON:-python3}
fixture=$(mktemp -d /tmp/orgworks-mailflow.XXXXXXXX)
image=orgworks-contract/mailflow-backend:${fixture##*.}
image=$(printf '%s' "$image" | tr '[:upper:]' '[:lower:]')
db=
mail=
docker() { sudo -n docker "$@"; }
cleanup() {
    for container in "$mail" "$db"; do
        if [ -n "$container" ]; then docker container rm -fv "$container" >/dev/null 2>&1 || true; fi
    done
    docker image rm "$image" >/dev/null 2>&1 || true
    "$python_bin" -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$fixture"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

git init -q "$fixture/source"
git -C "$fixture/source" fetch -q --depth 1 "$repository" "$revision"
git -C "$fixture/source" checkout -q --detach FETCH_HEAD
[ "$(git -C "$fixture/source" rev-parse HEAD)" = "$revision" ]

docker build -q --build-arg "NODE_BASE=$node_image" --build-arg "BUILD_SHA=$revision" \
    -f "$fixture/source/backend/Dockerfile" -t "$image" "$fixture/source" >"$fixture/build.log" 2>&1 &
build=$!
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$fixture/source/backend:/work" -w /work \
    "$node_image" npm ci --no-audit --no-fund >"$fixture/npm.log" 2>&1 || { tail -20 "$fixture/npm.log"; exit 1; }
wait "$build" || { tail -20 "$fixture/build.log"; exit 1; }

password=$(openssl rand -hex 24)
printf 'POSTGRES_PASSWORD=%s\n' "$password" >"$fixture/postgres.env"
db=$(docker run -d --pull never --network none --env-file "$fixture/postgres.env" postgres:16)
attempt=0
until docker exec "$db" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
    attempt=$((attempt+1)); [ "$attempt" -lt 30 ] || exit 1; sleep 1
done
sql() { docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }
gateway=$(openssl rand -hex 24)
broker=$(openssl rand -hex 24)
sql <<SQL
CREATE DATABASE mailflow;
CREATE DATABASE orgworks;
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE gateway_login LOGIN PASSWORD '$gateway' IN ROLE orgworks_gateway;
CREATE ROLE broker_login LOGIN PASSWORD '$broker';
SQL
for migration in integrations/orgworks/migrations/*.sql; do sql -d orgworks <"$migration"; done
sql -d orgworks <<'SQL'
GRANT USAGE ON SCHEMA orgworks TO broker_login;
GRANT EXECUTE ON FUNCTION orgworks.broker_action(uuid), orgworks.broker_begin(uuid),
    orgworks.broker_confirm(uuid,uuid), orgworks.broker_mailflow_route(uuid,text,uuid,text),
    orgworks.broker_mailflow_pin(uuid,text,uuid,text), orgworks.broker_mailflow_confirm(uuid,uuid)
    TO broker_login;
INSERT INTO orgworks.broker_principal VALUES ('broker_login', 'dank');
SQL
printf 'host=127.0.0.1 dbname=orgworks user=gateway_login password=%s\n' "$gateway" >"$fixture/gateway-dsn"
printf 'host=127.0.0.1 dbname=orgworks user=broker_login password=%s\n' "$broker" >"$fixture/broker-dsn"
printf 'host=127.0.0.1 dbname=orgworks user=postgres password=%s\n' "$password" >"$fixture/ledger-dsn"
printf 'host=127.0.0.1 dbname=mailflow user=postgres password=%s\n' "$password" >"$fixture/mailflow-dsn"
printf 'TZ=UTC\nHOME=/tmp\nMAILFLOW_TEST_DATABASE_URL=postgres://postgres:%s@127.0.0.1:5432/postgres\n' \
    "$password" >"$fixture/suite.env"
cat >"$fixture/mailflow.env" <<ENV
NODE_ENV=production
APP_URL=https://127.0.0.1
TRUST_PROXY_HOPS=1
SESSION_SECRET=$(openssl rand -hex 32)
ENCRYPTION_KEY=$(openssl rand -hex 32)
DB_HOST=127.0.0.1
DB_USER=postgres
DB_PASSWORD=$password
DB_NAME=mailflow
ENV
unset password gateway broker

echo 'MailFlow PostgreSQL suites'
if ! docker run --rm --pull never --network "container:$db" --user "$(id -u):$(id -g)" \
    --env-file "$fixture/suite.env" -v "$fixture/source/backend:/work" -w /work \
    "$node_image" npx --no-install vitest run .postgres.test.js >"$fixture/suite.log" 2>&1; then
    grep -E 'FAIL|Error:|Test Files|Tests ' "$fixture/suite.log" | head -40
    exit 1
fi
grep -E 'Test Files|Tests ' "$fixture/suite.log"

mail=$(docker run -d --pull never --network "container:$db" --env-file "$fixture/mailflow.env" "$image")
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$fixture/server.key" -out "$fixture/server.pem" \
    >"$fixture/openssl.log" 2>&1
pid=$(docker inspect "$db" --format '{{.State.Pid}}')
if ! sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- \
    "$python_bin" tests/orgworks/mailflow_contract_native.py "$fixture" "$mail" "$revision"; then
    echo 'MailFlow contract failed; application error lines:'
    docker logs "$mail" 2>&1 | grep -iE 'error|fatal' | grep -viE 'password|secret|token' | tail -10
    exit 1
fi
docker logs "$mail" >"$fixture/mailflow.log" 2>&1
if grep -qF -f "$fixture/secrets" "$fixture/mailflow.log"; then
    echo 'A credential appeared in the MailFlow log'
    exit 1
fi

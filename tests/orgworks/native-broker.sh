#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
umask 077
fixture=$(mktemp -d /tmp/orgworks-broker.XXXXXXXX)
python_bin=${ORGWORKS_PYTHON:-python3}
container=
cleanup() {
    if [ -n "$container" ]; then sudo -n docker container rm -fv "$container" >/dev/null 2>&1 || true; fi
    "$python_bin" -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$fixture"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
password=$(openssl rand -hex 24)
printf 'POSTGRES_DB=orgworks\nPOSTGRES_PASSWORD=%s\n' "$password" >"$fixture/postgres.env"
container=$(sudo -n docker run -d --pull never --network none \
    --env-file "$fixture/postgres.env" postgres:16)
unlink "$fixture/postgres.env"
unset password
attempt=0
until sudo -n docker exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
    attempt=$((attempt+1)); [ "$attempt" -lt 30 ] || exit 1; sleep 1
done
sql() { sudo -n docker exec -i "$container" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d orgworks "$@"; }
gateway=$(openssl rand -hex 24)
broker=$(openssl rand -hex 24)
cat >"$fixture/gateway-dsn" <<DSN
host=127.0.0.1 dbname=orgworks user=gateway_login password=$gateway
DSN
cat >"$fixture/broker-dsn" <<DSN
host=127.0.0.1 dbname=orgworks user=broker_login password=$broker
DSN
sql <<SQL
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE gateway_login LOGIN PASSWORD '$gateway' IN ROLE orgworks_gateway;
CREATE ROLE broker_login LOGIN PASSWORD '$broker';
SQL
unset gateway broker
for migration in integrations/orgworks/migrations/*.sql; do sql <"$migration"; done
sql <tests/orgworks/ledger.sql
sql <<'SQL'
GRANT USAGE ON SCHEMA orgworks TO broker_login;
GRANT EXECUTE ON FUNCTION orgworks.broker_action(uuid), orgworks.broker_begin(uuid),
    orgworks.broker_confirm(uuid,uuid) TO broker_login;
INSERT INTO orgworks.broker_principal VALUES ('broker_login', 'dank');
SQL
sql -Atc "SELECT id FROM orgworks.request WHERE organization='dank' AND approved_at IS NOT NULL" >"$fixture/request-id"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$fixture/server.key" -out "$fixture/server.pem" \
    >"$fixture/openssl.log" 2>&1
pid=$(sudo -n docker inspect "$container" --format '{{.State.Pid}}')
sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- \
    "$python_bin" tests/orgworks/broker_native.py "$fixture"

# The simulator above covers the generic contract. Repeat it with pinned MailFlow.
tests/orgworks/native-mailflow-contract.sh

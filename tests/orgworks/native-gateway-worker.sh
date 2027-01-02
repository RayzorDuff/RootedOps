#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
python_bin=${ORGWORKS_PYTHON:-python3}
pg_image=${ORGWORKS_PG_IMAGE:-postgres:16}
n8n_image=${ORGWORKS_N8N_IMAGE:-n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2}
umask 077
fixture=$(mktemp -d /tmp/orgworks-worker.XXXXXXXX)
name=${fixture##*/}
network=
db=
worker=
cleanup() {
    if [ -n "$worker" ]; then
        sudo -n docker container rm -fv "$worker" >/dev/null 2>&1 || true
    fi
    if [ -n "$db" ]; then
        sudo -n docker container rm -fv "$db" >/dev/null 2>&1 || true
    fi
    if [ -n "$network" ]; then
        sudo -n docker network rm "$network" >/dev/null 2>&1 || true
    fi
    rm -rf -- "$fixture"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
network=$(sudo -n docker network create --internal "$name")
postgres_password=$(openssl rand -hex 24)
gateway_password=$(openssl rand -hex 24)
worker_password=$(openssl rand -hex 24)
printf '%s\n' "$gateway_password" >"$fixture/gateway-password"
export POSTGRES_PASSWORD="$postgres_password"
db=$(sudo -n docker run --pull never -d --network "$network" --network-alias db \
    -e "POSTGRES_PASSWORD=$POSTGRES_PASSWORD" -e POSTGRES_DB=orgworks "$pg_image")
unset POSTGRES_PASSWORD postgres_password
attempt=0
until sudo -n docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d orgworks >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    [ "$attempt" -lt 30 ] || exit 1
    sleep 1
done
sql() {
    sudo -n docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d orgworks "$@"
}
sql <<SQL
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE gateway_login LOGIN PASSWORD '$gateway_password' IN ROLE orgworks_gateway;
CREATE ROLE worker_login LOGIN PASSWORD '$worker_password' IN ROLE orgworks_worker;
SQL
unset gateway_password
for migration in integrations/orgworks/migrations/*.sql integrations/orgworks/synthetic/provider.sql; do
    sql <"$migration"
done
sql <<'SQL'
GRANT orgworks_synthetic_worker TO worker_login;
INSERT INTO orgworks.person VALUES
    ('10000000-0000-4000-8000-000000000001', 'Global admin'),
    ('10000000-0000-4000-8000-000000000002', 'Dank admin'),
    ('10000000-0000-4000-8000-000000000003', 'Employee');
INSERT INTO orgworks.identity
SELECT 'https://orgworks.test.invalid/application/o/orgworks/', v.subject, v.person::uuid
FROM (VALUES ('global', '10000000-0000-4000-8000-000000000001'),
    ('dank', '10000000-0000-4000-8000-000000000002'),
    ('employee', '10000000-0000-4000-8000-000000000003')) v(subject,person);
INSERT INTO orgworks.administrator VALUES
    ('dank', '10000000-0000-4000-8000-000000000001'),
    ('psyche', '10000000-0000-4000-8000-000000000001'),
    ('dank', '10000000-0000-4000-8000-000000000002');
SQL
pid=$(sudo -n docker inspect "$db" --format '{{.State.Pid}}')
gateway_check() {
    sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- env \
        "PYTHONPATH=$PWD/integrations/orgworks/gateway" "ORGWORKS_FIXTURE_DIR=$fixture" \
        "$python_bin" tests/orgworks/gateway_native.py "$1"
}
gateway_check submit
# Simulate a committed provider result followed by a lost response. The next
# worker lease must return the same provider reference instead of creating it.
sql <<'SQL'
SELECT result.outcome FROM orgworks.claim() job,
LATERAL orgworks_synthetic.apply_step(job.request_id, job.name, job.lease) result;
UPDATE orgworks.step SET lease_until = clock_timestamp() - interval '1 second'
WHERE state = 'running';
SQL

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
    -v "$PWD/n8n:/workflows:ro" "$n8n_image" -c 'sleep 300')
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
tick
tick
tick
# Synthetic test fixture represents verified mailbox activation. The HTTP
# administrator checkpoint cannot acknowledge this user-action requirement.
sql <<'SQL'
UPDATE orgworks.step s SET state = 'completed' FROM orgworks.request r
WHERE s.request_id = r.id AND r.organization = 'dank' AND s.name = 'mailbox_access'
  AND s.state = 'awaiting_user';
SQL
tick
gateway_check acknowledge
tick
tick
gateway_check verify
test "$(sql -Atc 'SELECT count(*) FROM orgworks_synthetic.mailbox')" = 2

# Verify an intentionally unsupported synthetic provider is contained. This
# fixture is scoped to the disposable dataset and adds no real entitlement.
sql <<'SQL'
INSERT INTO orgworks.profile_step VALUES ('dank', 'fixture_mailflow', 'mailflow_managed', NULL);
SELECT orgworks.approve(
    '10000000-0000-4000-8000-000000000001',
    orgworks.submit('10000000-0000-4000-8000-000000000001', 'dank',
        'unsupported@dankmushrooms.net', 'Unsupported Adapter Fixture',
        NULL, gen_random_uuid(), ARRAY['fixture_mailflow'])
);
SQL
tick
test "$(sql -Atc "SELECT state FROM orgworks.step WHERE name = 'fixture_mailflow'")" = intervention

# A fresh recovery target receives ledger data but no service grants. Existing
# worker and gateway logins cannot operate on it even before they are detached.
sql <<'SQL'
CREATE DATABASE orgworks_recovered;
REVOKE CONNECT ON DATABASE orgworks_recovered FROM PUBLIC;
REVOKE CONNECT ON DATABASE orgworks_recovered FROM gateway_login, worker_login;
SQL
sudo -n docker exec "$db" pg_dump -U postgres -d orgworks -Fc >"$fixture/recovery.dump"
sudo -n docker exec -i "$db" pg_restore -U postgres -d orgworks_recovered \
    --exit-on-error <"$fixture/recovery.dump"
sudo -n docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d orgworks_recovered <<'SQL'
BEGIN;
REVOKE USAGE ON SCHEMA orgworks FROM orgworks_gateway, orgworks_worker;
REVOKE USAGE ON SCHEMA orgworks_synthetic FROM orgworks_synthetic_worker;
DO $$
BEGIN
    IF has_database_privilege('worker_login', current_database(), 'CONNECT')
       OR has_database_privilege('gateway_login', current_database(), 'CONNECT')
       OR has_schema_privilege('worker_login', 'orgworks', 'USAGE')
       OR has_schema_privilege('worker_login', 'orgworks_synthetic', 'USAGE')
       OR has_schema_privilege('gateway_login', 'orgworks', 'USAGE') THEN
        RAISE EXCEPTION 'Restore retained service authority';
    END IF;
    IF (SELECT count(*) FROM orgworks.entitlement) <> 2
       OR (SELECT count(*) FROM orgworks_synthetic.mailbox) <> 2
       OR (SELECT count(*) FROM orgworks.step WHERE state = 'awaiting_user') <> 2 THEN
        RAISE EXCEPTION 'Restored state differs from the synthetic lifecycle';
    END IF;
END
$$;
COMMIT;
SQL
printf '%s\n' 'OrgWorks isolated gateway, n8n ledger worker and inactive recovery target passed'

#!/usr/bin/env bash
# Bind a least-privilege login only in the disposable browser-worker ledger.
set -euo pipefail
fixture=${1:?Pass the private OrgWorks fixture directory}
[[ "$fixture" =~ ^/tmp/orgworks-authentik\.[a-zA-Z0-9]+$ && -O "$fixture" && -S "$fixture/appsmith.sock" ]]
[[ ! -e "$fixture/machine-broker-dsn" ]] || exit 0
network=${fixture##*/}
[[ $(sudo -n docker network inspect --format '{{.Internal}}' "$network") == true ]]
db=$(sudo -n docker ps --filter "network=$network" --filter ancestor=postgres:16 --format '{{.ID}}')
[[ "$db" =~ ^[a-f0-9]{12}$ ]]
umask 077
password=$(openssl rand -hex 24)
sudo -n docker exec -i "$db" psql -X -q -U postgres -v ON_ERROR_STOP=1 -d orgworks <<SQL
BEGIN;
CREATE ROLE machine_broker_fixture LOGIN PASSWORD '$password';
GRANT USAGE ON SCHEMA orgworks TO machine_broker_fixture;
GRANT EXECUTE ON FUNCTION orgworks.broker_action(uuid), orgworks.broker_begin(uuid),
    orgworks.broker_confirm(uuid,uuid), orgworks.broker_mailflow_route(uuid,text,uuid,text),
    orgworks.broker_mailflow_pin(uuid,text,uuid,text), orgworks.broker_mailflow_confirm(uuid,uuid)
    TO machine_broker_fixture;
INSERT INTO orgworks.broker_principal VALUES ('machine_broker_fixture', 'dank');
COMMIT;
SQL
sudo -n docker exec "$db" psql -X -At -U postgres -v ON_ERROR_STOP=1 -d orgworks -c "
    SELECT jsonb_build_object('id',c.id,'request_id',r.id,'mailbox',r.email)
    FROM orgworks.credential_action c JOIN orgworks.request r ON r.id=c.request_id
    WHERE r.email='browser@dankmushrooms.net' AND c.action='issue' AND c.state='awaiting_admin'
" > "$fixture/machine-broker-job"
[[ $(wc -l < "$fixture/machine-broker-job") == 1 ]]
printf '%s\n' "$db" > "$fixture/machine-broker-db"
printf 'host=%s dbname=orgworks user=machine_broker_fixture password=%s\n' \
    "$(cat "$fixture/db-address")" "$password" > "$fixture/machine-broker-dsn"

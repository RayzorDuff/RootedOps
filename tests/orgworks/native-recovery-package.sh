#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
umask 077
scratch=$(mktemp -d /tmp/orgworks-package-native.XXXXXXXX)
pg=
worker=
recovered_worker=
cleanup() {
    for container in "$pg" "$worker" "$recovered_worker"; do
        if [ -n "$container" ]; then sudo -n docker container rm -fv "$container" >/dev/null 2>&1 || true; fi
    done
    python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$scratch"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
image=n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2
mkdir "$scratch/capture"
pg=$(sudo -n docker run -d --pull never --network none -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16)
attempt=0
until sudo -n docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
    attempt=$((attempt+1)); [ "$attempt" -lt 30 ] || exit 1; sleep 1
done
db() { sudo -n docker exec -i "$pg" psql -X -q -v ON_ERROR_STOP=1 -U postgres "$@"; }
db <<'SQL'
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE ROLE orgworks_fixture_broker NOLOGIN;
CREATE DATABASE orgworks;
CREATE DATABASE orgworks_recovered;
REVOKE CONNECT ON DATABASE orgworks_recovered FROM PUBLIC;
SQL
for migration in integrations/orgworks/migrations/*.sql integrations/orgworks/synthetic/provider.sql tests/orgworks/ledger.sql tests/orgworks/lifecycle.sql; do
    db -d orgworks <"$migration"
done
db -d orgworks <<'SQL'
GRANT USAGE ON SCHEMA orgworks TO orgworks_fixture_broker;
GRANT EXECUTE ON FUNCTION orgworks.broker_action(uuid), orgworks.broker_begin(uuid),
    orgworks.broker_confirm(uuid,uuid) TO orgworks_fixture_broker;
INSERT INTO orgworks.broker_principal VALUES ('orgworks_fixture_broker', 'dank');
SQL
sudo -n docker exec "$pg" pg_dump -Fc -U postgres orgworks >"$scratch/capture/ledger.dump"
key=$(openssl rand -hex 32)
printf 'N8N_ENCRYPTION_KEY=%s\n' "$key" >"$scratch/capture/protected-runtime.env"
worker_run() {
    sudo -n docker run -d --pull never --network none --entrypoint sh \
        -e N8N_DIAGNOSTICS_ENABLED=false -e N8N_VERSION_NOTIFICATIONS_ENABLED=false \
        --env-file "$1" -v "$PWD/n8n:/source:ro" "$image" -c 'sleep 240'
}
worker=$(worker_run "$scratch/capture/protected-runtime.env")
canary=$(openssl rand -hex 32)
cat >"$scratch/credential.json" <<JSON
[{"id":"OrgWorksRecovery1","name":"Isolated recovery canary","type":"postgres","data":{"host":"127.0.0.1","user":"synthetic","password":"$canary","database":"synthetic","port":5432}}]
JSON
chmod 644 "$scratch/credential.json"
sudo -n docker cp "$scratch/credential.json" "$worker:/tmp/credential.json"
sudo -n docker exec "$worker" n8n import:credentials --input=/tmp/credential.json >"$scratch/credential-import.log" 2>&1
sudo -n docker exec --user 0 "$worker" unlink /tmp/credential.json
sudo -n docker exec "$worker" sh -ec '
    n8n import:workflow --input=/source/orgworks-synthetic-mailbox.json
    n8n import:workflow --input=/source/orgworks-synthetic-provisioning.json
    n8n publish:workflow --id=OrgWorksMock0001
' >"$scratch/import.log" 2>&1
sudo -n docker exec "$worker" tar -czf - -C /home/node .n8n >"$scratch/capture/n8n-state.tgz"
age-keygen -o "$scratch/identity" 2>"$scratch/keygen.log"
integrations/orgworks/recovery/seal.sh "$scratch/capture" "$(age-keygen -y "$scratch/identity")" "$scratch/package.age"
python3 integrations/orgworks/recovery/unseal.py "$scratch/package.age" "$scratch/identity" "$scratch/recovered"
cmp integrations/orgworks/appsmith/OrgWorks.json "$scratch/recovered/OrgWorks.json"
grep -qx 'execution_authority=disabled' "$scratch/recovered/RESTORE_POLICY"
sudo -n docker exec -i "$pg" pg_restore --exit-on-error --no-acl -U postgres -d orgworks_recovered <"$scratch/recovered/ledger.dump"
db -d orgworks_recovered <<'SQL'
DO $$
BEGIN
    IF (SELECT count(*) FROM orgworks.offboarding WHERE state = 'confirmed') <> 1
       OR (SELECT count(*) FROM orgworks_synthetic.mailbox WHERE revoked_at IS NOT NULL) <> 1
       OR NOT EXISTS (SELECT FROM orgworks.step WHERE state = 'awaiting_user')
       OR has_database_privilege('orgworks_worker', current_database(), 'CONNECT')
       OR has_database_privilege('orgworks_fixture_broker', current_database(), 'CONNECT')
       OR has_schema_privilege('orgworks_fixture_broker', 'orgworks', 'USAGE')
    THEN
        RAISE EXCEPTION 'Sidecar restore lost revoked state or admitted worker authority';
    END IF;
END
$$;
SQL
recovered_worker=$(worker_run "$scratch/recovered/protected-runtime.env")
sudo -n docker exec -i "$recovered_worker" tar -xzf - -C /home/node <"$scratch/recovered/n8n-state.tgz"
digest=$(printf '%s' "$canary" | sha256sum | cut -d' ' -f1)
sudo -n docker exec -i -e "CANARY_HASH=$digest" "$recovered_worker" sh -es <<'WORKER'
umask 077
output=$(mktemp)
trap 'unlink "$output"' EXIT
n8n export:credentials --id=OrgWorksRecovery1 --decrypted --output="$output" >/dev/null 2>&1
node - "$output" <<'NODE'
const fs = require("node:fs");
const { createHash } = require("node:crypto");
const [record] = JSON.parse(fs.readFileSync(process.argv[2]));
const data = typeof record.data === "string" ? JSON.parse(record.data) : record.data;
if (createHash("sha256").update(data.password).digest("hex") !== process.env.CANARY_HASH) process.exit(1);
NODE
WORKER
tar -xOzf "$scratch/recovered/n8n-state.tgz" .n8n/database.sqlite >"$scratch/worker.sqlite"
if grep -aFq -- "$canary" "$scratch/worker.sqlite" "$scratch/package.age" "$scratch/import.log" "$scratch/credential-import.log"; then
    echo 'Synthetic credential leaked into an archived database, ciphertext or log' >&2
    exit 1
fi
sudo -n docker exec "$recovered_worker" n8n execute --id=OrgWorksMock0002 --rawOutput >"$scratch/synthetic.log" 2>&1
grep -q '"status": "success"' "$scratch/synthetic.log"
printf '%s\n' 'Native encrypted sidecar recovery passed for revoked PostgreSQL state and isolated n8n state and key'
ORGWORKS_APPSMITH_EXPORT="$scratch/recovered/OrgWorks.json" tests/orgworks/native-appsmith.sh

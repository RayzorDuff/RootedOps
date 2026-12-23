#!/usr/bin/env bash
# Synthetic upgrade/backup/restore with internal networking and no published ports.
set -euo pipefail
[[ $# -eq 0 ]] || { echo 'Usage: bash scripts/mailflow-dev-release-test.sh'; exit 2; }
release_script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$release_script_dir/mailflow-dev-common.sh"
: "${MAILFLOW_BASELINE_BACKEND_IMAGE:?Set the reviewed immutable official backend baseline image}"
[[ $MAILFLOW_BASELINE_BACKEND_IMAGE =~ @sha256:[a-f0-9]{64}$ ]] || exit 2
run="mfdev-release-$(date +%s)-$$"
net="$run-net"; pg="$run-postgres"; backend="$run-backend"; frontend="$run-frontend"; probe="$run-probe"
log="$DEV/logs/release-$SHORT-$run.log"
dump="$DEV/$run.sql"
cleanup() {
    docker rm -f -v "$probe" "$frontend" "$backend" "$pg" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    rm -f "$dump"
    kill "$KEEPALIVE" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
exec > >(tee -a "$log") 2>&1
candidate="rootedops/mailflow-backend:dev-$SHORT"
front="rootedops/mailflow-frontend:dev-$SHORT"
for selected in "$candidate" "$front"; do
    [[ $(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$selected") == "$SHA" ]] || { echo 'Candidate image revision mismatch'; exit 2; }
done
key=$(openssl rand -hex 32)
secret=$(openssl rand -hex 32)
backend_args=(--network "$net" --cpus "$CPUS" --memory "$MEMORY"
    -e NODE_ENV=production -e APP_URL=http://mailflow-test.invalid -e TRUST_PROXY_HOPS=1
    -e "SESSION_SECRET=$secret" -e "ENCRYPTION_KEY=$key" -e DB_HOST=postgres -e DB_USER=postgres -e DB_PASSWORD=synthetic-only)
wait_backend() {
    for attempt in $(seq 1 60); do
        if docker exec "$backend" node -e 'fetch("http://127.0.0.1:3000/api/health").then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))' >/dev/null 2>&1; then return; fi
        sleep 2
    done
    docker logs "$backend"
    echo 'Synthetic backend did not become healthy'; return 1
}
docker network create --internal "$net"
docker run -d --name "$pg" --network "$net" --network-alias postgres --cpus=1 --memory=512m -e POSTGRES_PASSWORD=synthetic-only -e POSTGRES_DB=mailflow_test postgres:16-alpine
for attempt in $(seq 1 60); do
    docker exec "$pg" pg_isready -U postgres -d mailflow_test >/dev/null 2>&1 && break
    sleep 2
done
docker exec "$pg" pg_isready -U postgres -d mailflow_test
# Empty official database -> upgrade through the custom image. No real mailboxes.
docker run -d --name "$backend" --network-alias backend "${backend_args[@]}" -e DB_NAME=mailflow_test "$MAILFLOW_BASELINE_BACKEND_IMAGE"
wait_backend
docker rm -f -v "$backend"
docker run --rm -i --name "$probe" "${backend_args[@]}" -e DB_NAME=mailflow_test --entrypoint node "$candidate" --input-type=module - <<'JS'
import pg from 'pg';
import {encrypt} from './src/services/encryption.js';
const db=new pg.Client({host:'postgres',user:'postgres',password:'synthetic-only',database:'mailflow_test'});
await db.connect();
await db.query("INSERT INTO users (id,username) VALUES ('10000000-0000-4000-8000-000000000001','synthetic-release')");
await db.query(`INSERT INTO email_accounts (id,user_id,name,email_address,enabled,oauth_provider,oauth_access_token,oauth_refresh_token,signature)
 VALUES ('20000000-0000-4000-8000-000000000001','10000000-0000-4000-8000-000000000001','Custom fixture display','mailflow-release@example.invalid',false,'google',$1,$2,'Synthetic signature')`,
 [encrypt('synthetic-access'),encrypt('synthetic-refresh')]);
await db.end();
JS
# Capture the baseline for rollback before custom application bindings.
docker exec "$pg" pg_dump -U postgres -d mailflow_test --no-owner > "$dump"
docker exec "$pg" createdb -U postgres mailflow_rollback
docker exec -i "$pg" psql -v ON_ERROR_STOP=1 -U postgres -d mailflow_rollback < "$dump" >/dev/null
docker run -d --name "$backend" --network-alias backend "${backend_args[@]}" -e DB_NAME=mailflow_test "$candidate"
wait_backend
if git cat-file -e "$SHA:backend/migrations/0082_managed_mailboxes.sql" 2>/dev/null; then
    [[ $(docker exec "$pg" psql -At -U postgres -d mailflow_test \
        -c "SELECT count(*) FROM schema_migrations WHERE version='0082_managed_mailboxes'") == 1 ]]
    echo 'SYNTHETIC_MANAGED_MAILBOX_MIGRATION_0082_PASSED'
fi
docker run --rm -i --name "$probe" "${backend_args[@]}" --entrypoint node "$candidate" --input-type=module - <<'JS'
import pg from 'pg';
import assert from 'node:assert/strict';
import {encrypt, decrypt} from './src/services/encryption.js';
const db=new pg.Client({host:'postgres',user:'postgres',password:'synthetic-only',database:'mailflow_test'});
await db.connect();
const original=(await db.query("SELECT * FROM email_accounts WHERE id='20000000-0000-4000-8000-000000000001'")).rows[0];
assert.equal(original.name,'Custom fixture display');
assert.equal(original.signature,'Synthetic signature');
assert.equal(original.user_id,'10000000-0000-4000-8000-000000000001');
assert.equal(decrypt(original.oauth_refresh_token),'synthetic-refresh');
await db.query('INSERT INTO system_settings (key,value) VALUES ($1,$2)', ['google_oauth_additional_clients',
  JSON.stringify([{clientId:'synthetic-client',clientSecret:encrypt('synthetic-secret'),label:'Synthetic organization',
    redirectUri:'https://mailflow-test.invalid/oauth/google/callback',enabled:false}])]);
await db.query("UPDATE email_accounts SET oauth_client_id='synthetic-client' WHERE id=$1",[original.id]);
await db.end();
console.log('SYNTHETIC_BASELINE_UPGRADE_PRESERVATION_PASSED');
JS
docker run -d --name "$frontend" --network "$net" --cpus=1 --memory=256m -e TLS_MODE=off "$front"
for attempt in $(seq 1 30); do
    docker exec "$frontend" wget -qO- http://127.0.0.1:2080/healthz >/dev/null 2>&1 && break
    sleep 2
done
docker exec "$frontend" wget -qO- http://127.0.0.1:2080/healthz >/dev/null
# Logical backup contains encrypted configuration and credentials. No state is
# backed up here; production uses RootedOps' grouped recovery bundle and keys.
docker rm -f -v "$backend"
docker exec "$pg" pg_dump -U postgres -d mailflow_test --no-owner > "$dump"
docker exec "$pg" createdb -U postgres mailflow_restored
docker exec -i "$pg" psql -v ON_ERROR_STOP=1 -U postgres -d mailflow_restored < "$dump" >/dev/null
docker exec -i "$pg" psql -v ON_ERROR_STOP=1 -U postgres -d mailflow_restored < "$release_script_dir/mailflow_restore_transient.sql"
docker run -d --name "$backend" --network-alias backend "${backend_args[@]}" -e DB_NAME=mailflow_restored "$candidate"
wait_backend
docker run --rm -i --name "$probe" "${backend_args[@]}" --entrypoint node "$candidate" --input-type=module - <<'JS'
import pg from 'pg';
import assert from 'node:assert/strict';
import {decrypt,isEncrypted} from './src/services/encryption.js';
const db=new pg.Client({host:'postgres',user:'postgres',password:'synthetic-only',database:'mailflow_restored'});
await db.connect();
const row=(await db.query("SELECT * FROM email_accounts WHERE email_address='mailflow-release@example.invalid'")).rows[0];
assert.equal(row.id,'20000000-0000-4000-8000-000000000001');
assert.equal(row.name,'Custom fixture display'); assert.equal(row.signature,'Synthetic signature');
assert.equal(row.oauth_client_id,'synthetic-client'); assert.equal(row.enabled,false);
for(const [column,expected] of [['oauth_access_token','synthetic-access'],['oauth_refresh_token','synthetic-refresh']]) {
 assert.ok(isEncrypted(row[column])); assert.equal(decrypt(row[column]),expected);
}
const apps=JSON.parse((await db.query("SELECT value FROM system_settings WHERE key='google_oauth_additional_clients'")).rows[0].value);
assert.ok(isEncrypted(apps[0].clientSecret)); assert.equal(decrypt(apps[0].clientSecret),'synthetic-secret');
await db.end(); console.log('SYNTHETIC_UPGRADE_BACKUP_RESTORE_PASSED');
JS
docker rm -f -v "$backend"
docker run -d --name "$backend" --network-alias backend "${backend_args[@]}" -e DB_NAME=mailflow_rollback "$MAILFLOW_BASELINE_BACKEND_IMAGE"
wait_backend
echo 'SYNTHETIC_BASELINE_ROLLBACK_STARTUP_PASSED'
if [[ -n "${MAILFLOW_BASELINE_FRONTEND_IMAGE:-}" ]]; then
    [[ $MAILFLOW_BASELINE_FRONTEND_IMAGE =~ @sha256:[a-f0-9]{64}$ ]]
    label='{{index .Config.Labels "org.opencontainers.image.revision"}}'
    baseline_revision=$(docker image inspect --format "$label" "$MAILFLOW_BASELINE_BACKEND_IMAGE")
    [[ "$baseline_revision" =~ ^[a-f0-9]{40}$ ]]
    [[ $(docker image inspect --format "$label" "$MAILFLOW_BASELINE_FRONTEND_IMAGE") == "$baseline_revision" ]]
    docker rm -f -v "$frontend"
    docker run -d --pull never --name "$frontend" --network "$net" --cpus=1 --memory=256m \
        -e TLS_MODE=off -e BACKEND_HOST=backend "$MAILFLOW_BASELINE_FRONTEND_IMAGE"
    for attempt in $(seq 1 30); do
        docker exec "$frontend" wget -qO- http://127.0.0.1:2080/api/health >/dev/null 2>&1 && break
        sleep 2
    done
    docker exec "$frontend" wget -qO- http://127.0.0.1:2080/api/health >/dev/null
    echo 'SYNTHETIC_BASELINE_MATCHED_ROLLBACK_PASSED'
fi
echo "Synthetic matched-image startup, upgrade, credential/config backup and restoration passed ($SHA). Log: $log"

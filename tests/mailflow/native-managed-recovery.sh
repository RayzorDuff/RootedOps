#!/usr/bin/env bash
# Restore an encrypted copy of the isolated combined browser fixture.
set -euo pipefail
fixture=${1:?Pass the private combined MailFlow fixture directory}
source_db=${2:?Pass its dedicated PostgreSQL container ID}
revision=${MAILFLOW_SOURCE_SHA:?Pass the exact reviewed combined revision}
[[ "$fixture" =~ ^/tmp/mailflow-native\.[a-zA-Z0-9]+$ && -O "$fixture" ]]
[[ "$source_db" =~ ^[a-f0-9]{12,64}$ && "$revision" =~ ^[a-f0-9]{40}$ ]]
docker() { sudo -n docker "$@"; }
alias="$(basename "$fixture")-db"
network=$(docker inspect "$source_db" | jq -er --arg name "$alias" '
  .[0].NetworkSettings.Networks | to_entries[] | select(.value.Aliases | index($name)) | .key')
[[ $(docker network inspect --format '{{.Internal}}' "$network") == true ]]
candidate="rootedops/mailflow-backend:dev-${revision:0:12}"
[[ $(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidate") == "$revision" ]]
umask 077
scratch=$(mktemp -d /tmp/mailflow-managed-recovery.XXXXXXXX)
target_net=
target=
cleanup() {
    [[ -z "$target" ]] || docker rm -fv "$target" >/dev/null
    [[ -z "$target_net" ]] || docker network rm "$target_net" >/dev/null
    rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
age-keygen -o "$scratch/identity" 2>"$scratch/keygen.log"
docker exec "$source_db" pg_dump -U postgres -d mailflow -Fc |
    age -r "$(age-keygen -y "$scratch/identity")" -o "$scratch/mailflow.age"
target_net=$(docker network create --internal "$(basename "$scratch")")
printf 'POSTGRES_DB=mailflow\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" > "$scratch/postgres.env"
target=$(docker run -d --pull never --network "$target_net" --network-alias restored     --memory 512m --cpus 1 --env-file "$scratch/postgres.env" postgres:16-alpine)
for attempt in $(seq 1 40); do
    docker exec "$target" pg_isready -h 127.0.0.1 -U postgres -d mailflow >/dev/null 2>&1 && break
    sleep 1
done
docker exec "$target" pg_isready -h 127.0.0.1 -U postgres -d mailflow >/dev/null
age -d -i "$scratch/identity" "$scratch/mailflow.age" |
    docker exec -i "$target" pg_restore --exit-on-error --no-owner -U postgres -d mailflow
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
docker exec -i "$target" psql -q -v ON_ERROR_STOP=1 -U postgres -d mailflow \
    < "$script_dir/../../scripts/mailflow_restore_transient.sql"
grep -E '^ENCRYPTION_KEY=[a-f0-9]{64}$' "$fixture/backend.env" > "$scratch/verify.env"
cat "$scratch/postgres.env" >> "$scratch/verify.env"
sed -n 's/^POSTGRES_PASSWORD=/DB_PASSWORD=/p' "$scratch/postgres.env" >> "$scratch/verify.env"
docker run --rm -i --pull never --network "$target_net"     --env-file "$scratch/verify.env" -e DB_HOST=restored -e DB_USER=postgres --entrypoint node "$candidate" --input-type=module - <<'JS'
import assert from 'node:assert/strict';
import pg from 'pg';
import {decrypt, isEncrypted} from './src/services/encryption.js';
import {revokeManagedMailbox} from './src/services/managedMailboxes.js';
import {pool} from './src/services/db.js';
const db = new pg.Client({host: 'restored', user: 'postgres', database: 'mailflow',
  password: process.env.POSTGRES_PASSWORD});
await db.connect();
const scalar = async sql => Number((await db.query(sql)).rows[0].count);
assert.equal(await scalar("SELECT count(*) FROM schema_migrations WHERE version='0082_managed_mailboxes'"), 1);
assert.equal(await scalar("SELECT count(*) FROM managed_mailboxes WHERE email_address='invited@fixture.invalid' AND invite_id IS NOT NULL AND state='active'"), 1);
assert.equal(await scalar("SELECT count(*) FROM managed_mailboxes WHERE email_address='assigned@fixture.invalid' AND state='revoked' AND configuration IS NULL"), 1);
assert.equal(await scalar("SELECT count(*) FROM email_accounts WHERE email_address='assigned@fixture.invalid'"), 0);
assert.equal(await scalar("SELECT count(*) FROM email_accounts WHERE email_address='personal@fixture.invalid' AND managed_mailbox_id IS NULL"), 1);
assert.equal(await scalar("SELECT count(*) FROM sessions"), 0);
assert.equal(await scalar("SELECT count(*) FROM kv_store"), 0);
if ((await db.query("SELECT to_regclass('public.admin_machine_credentials') AS name")).rows[0].name) {
    assert.equal(await scalar("SELECT count(*) FROM schema_migrations WHERE version='0083_admin_machine_credentials'"), 1);
    assert.equal(await scalar("SELECT count(*) FROM admin_machine_credentials"), 0);
    assert(await scalar("SELECT count(*) FROM admin_machine_clients") > 0);
    assert(await scalar("SELECT count(*) FROM admin_machine_requests") > 0);
}
const {rows} = await db.query("SELECT a.id, m.id AS assignment_id, a.auth_pass, m.configuration->>'auth_pass' AS config_pass FROM email_accounts a JOIN managed_mailboxes m ON m.id=a.managed_mailbox_id WHERE a.email_address='oidc@fixture.invalid'");
assert.equal(rows.length, 1);
assert(isEncrypted(rows[0].auth_pass) && isEncrypted(rows[0].config_pass));
assert(/^[a-f0-9]{48}$/.test(decrypt(rows[0].auth_pass)));
assert.equal(decrypt(rows[0].auth_pass), decrypt(rows[0].config_pass));
console.log('Isolated encrypted managed restore passed: revoked, pending, personal and attached state preserved; sessions and OAuth state cleared; original key decrypts credentials.');
// Seed marker rows only in the offline restored database. The actual
// application revocation then exercises both foreign-key boundaries.
const targetAccounts = "email_address IN ('personal@fixture.invalid','oidc@fixture.invalid')";
await db.query(`INSERT INTO messages (account_id,uid,folder,subject)
    SELECT id,1,'INBOX','Synthetic recovery marker' FROM email_accounts WHERE ${targetAccounts}`);
await db.query(`INSERT INTO scheduled_messages (user_id,account_id,client_key,status,send_at,due_at)
    SELECT user_id,id,gen_random_uuid(),'paused',now()+interval '1 day',now()+interval '1 day'
    FROM email_accounts WHERE ${targetAccounts}`);
const removed = await revokeManagedMailbox(rows[0].assignment_id);
assert.deepEqual(removed.map(account => account.id), [rows[0].id]);
const countFor = async (table, id) => Number((await db.query(
    `SELECT count(*) FROM ${table} WHERE account_id=$1`, [id])).rows[0].count);
const personal = (await db.query("SELECT id FROM email_accounts WHERE email_address='personal@fixture.invalid'")).rows[0];
for (const table of ['messages', 'scheduled_messages']) {
    assert.equal(await countFor(table, rows[0].id), 0);
    assert.equal(await countFor(table, personal.id), 1);
}
await db.end();
await pool.end();
console.log('Managed revocation removed local cached and scheduled rows for the assigned account only.');
JS

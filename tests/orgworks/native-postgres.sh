#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
pg_bin=${ORGWORKS_PG_BIN:-$(pg_config --bindir)}
temp_dir=$(mktemp -d /tmp/orgworks-pg.XXXXXXXX)
cleanup() {
    "$pg_bin/pg_ctl" -D "$temp_dir/data" -m fast stop >/dev/null 2>&1 || true
    rm -rf -- "$temp_dir"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
"$pg_bin/initdb" -D "$temp_dir/data" --auth=trust --no-locale >/dev/null
"$pg_bin/pg_ctl" -D "$temp_dir/data" -l "$temp_dir/postgres.log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$temp_dir -c unix_socket_permissions=0700" \
    -w start >/dev/null
export PGHOST="$temp_dir" PGPORT=5432 PGUSER="$(id -un)" PGDATABASE=postgres
"$pg_bin/psql" -X -v ON_ERROR_STOP=1 -q <<'SQL'
CREATE ROLE orgworks_gateway NOLOGIN;
CREATE ROLE orgworks_worker NOLOGIN;
CREATE DATABASE orgworks;
CREATE DATABASE orgworks_restored;
CREATE DATABASE orgworks_revoked_restore;
REVOKE CONNECT ON DATABASE orgworks_revoked_restore FROM PUBLIC;
SQL
for migration in integrations/orgworks/migrations/*.sql; do
    "$pg_bin/psql" -X -v ON_ERROR_STOP=1 -q -d orgworks -f "$migration"
done
"$pg_bin/psql" -X -q -d orgworks -f tests/orgworks/ledger.sql
"$pg_bin/pg_dump" -Fc -d orgworks -f "$temp_dir/orgworks.dump"
"$pg_bin/pg_restore" --exit-on-error -d orgworks_restored "$temp_dir/orgworks.dump"
"$pg_bin/psql" -X -v ON_ERROR_STOP=1 -q -d orgworks_restored <<'SQL'
DO $$
BEGIN
    IF (SELECT count(*) FROM orgworks.entitlement) <> 2
        OR (SELECT count(*) FROM orgworks.step WHERE state = 'awaiting_user') <> 1
        OR (SELECT count(*) FROM orgworks.audit) <> 12
    THEN
        RAISE EXCEPTION 'Restored state differs from synthetic lifecycle';
    END IF;
END
$$;
SQL
"$pg_bin/psql" -X -q -v ON_ERROR_STOP=1 -d orgworks_restored -f integrations/orgworks/synthetic/provider.sql
"$pg_bin/psql" -X -q -d orgworks_restored -f tests/orgworks/lifecycle.sql
"$pg_bin/pg_dump" -Fc -d orgworks_restored -f "$temp_dir/orgworks-revoked.dump"
"$pg_bin/pg_restore" --exit-on-error --no-acl -d orgworks_revoked_restore "$temp_dir/orgworks-revoked.dump"
"$pg_bin/psql" -X -v ON_ERROR_STOP=1 -q -d orgworks_revoked_restore <<'SQL'
DO $$
BEGIN
    IF (SELECT count(*) FROM orgworks.offboarding WHERE state = 'confirmed') <> 1
        OR (SELECT count(*) FROM orgworks.entitlement WHERE revoked_at IS NOT NULL) <> 1
        OR EXISTS (SELECT FROM orgworks.credential_binding)
        OR EXISTS (SELECT FROM orgworks.claim() c JOIN orgworks.request r ON r.id = c.request_id
            WHERE r.organization = 'dank')
        OR has_database_privilege('orgworks_worker', current_database(), 'CONNECT')
    THEN
        RAISE EXCEPTION 'Recovered revoked state or suspended execution authority differs';
    END IF;
END
$$;
SQL

printf '%s\n' 'OrgWorks native PostgreSQL lifecycle and restore passed'

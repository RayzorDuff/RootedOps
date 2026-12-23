#!/usr/bin/env bash
# Add a disposable MailFlow pair to an existing, bounded synthetic Authentik evaluation.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${MAILFLOW_EVAL_DIR:?Set the private directory of the synthetic Authentik evaluation}"
: "${MAILFLOW_SOURCE_SHA:?Set the reviewed MailFlow source revision}"
[[ "$MAILFLOW_SOURCE_SHA" =~ ^[a-f0-9]{40}$ ]]
[[ "$MAILFLOW_EVAL_DIR" =~ ^/tmp/orgworks-authentik\.[a-zA-Z0-9]+$ && -O "$MAILFLOW_EVAL_DIR" && -f "$MAILFLOW_EVAL_DIR/gateway.pid" ]]
umask 077
scratch=$(mktemp -d /tmp/mailflow-native.XXXXXXXX)
name=${scratch##*/}
net=${MAILFLOW_EVAL_DIR##*/}
pid=$(cat "$MAILFLOW_EVAL_DIR/gateway.pid")
py=${MAILFLOW_PYTHON:-python3}
node=${MAILFLOW_NODE:-node}
tag=dev-${MAILFLOW_SOURCE_SHA:0:12}
db=
backend=
frontend=
proxy=
relay=
keep=${MAILFLOW_EVAL_SECONDS:-0}
[[ "$keep" =~ ^[0-9]+$ && "$keep" -le 14400 ]]
docker() { sudo -n docker "$@"; }
native() { sudo -n nsenter -n -t "$pid" runuser -u "$(id -un)" -- "$@"; }
cleanup() {
    if [[ -f "$scratch/authentik-resources.json" ]]; then
        native "$py" tests/mailflow/authentik_fixture.py cleanup "$scratch" "$MAILFLOW_EVAL_DIR" ||
            echo 'Review the synthetic Authentik fixture resources before removing its evaluation.'
    fi
    for process in "$relay" "$proxy"; do
        if [[ -n "$process" ]]; then sudo -n kill "$process" 2>/dev/null || true; fi
    done
    for container in "$frontend" "$backend" "$db"; do
        if [[ -n "$container" ]]; then docker container rm -fv "$container" >/dev/null 2>&1 || true; fi
    done
    "$py" -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
[[ $(docker network inspect --format '{{.Internal}}' "$net") == true ]]
for component in backend frontend; do
    [[ $(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "rootedops/mailflow-$component:$tag") == "$MAILFLOW_SOURCE_SHA" ]]
done
auth_container=$(docker ps --filter "network=$net" --filter ancestor=ghcr.io/goauthentik/server@sha256:1675a017c46ba7f4f15333aeafeeb64538c581673bcbcd36af872cdf7de4e7f7 --format '{{.ID}} {{.Command}}' |
    awk '/ak ser/{print $1}')
[[ "$auth_container" =~ ^[a-f0-9]+$ ]]
address=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$auth_container")
[[ "$address" =~ ^[0-9.]+$ ]]
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=mailflow.orgworks.test \
    -addext subjectAltName=DNS:mailflow.orgworks.test,DNS:auth-mailflow.orgworks.test \
    -keyout "$scratch/tls.key" -out "$scratch/tls.pem" >"$scratch/openssl.log" 2>&1
chmod 644 "$scratch/tls.pem"
db_secret=$(openssl rand -hex 24)
printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=mailflow\n' "$db_secret" >"$scratch/db.env"
db=$(docker run -d --pull never --network "$net" --network-alias "$name-db" --memory 512m --cpus 1 \
    --env-file "$scratch/db.env" postgres:16-alpine)
cat >"$scratch/backend.env" <<ENV
NODE_ENV=production
APP_URL=https://mailflow.orgworks.test:18445
TRUST_PROXY_HOPS=2
SESSION_SECRET=$(openssl rand -hex 32)
ENCRYPTION_KEY=$(openssl rand -hex 32)
DB_HOST=$name-db
DB_USER=postgres
DB_PASSWORD=$db_secret
DB_NAME=mailflow
NODE_EXTRA_CA_CERTS=/mailflow-eval-ca.pem
ENV
unset db_secret
for attempt in $(seq 1 40); do
    if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d mailflow >/dev/null 2>&1; then break; fi
    sleep 1
done
docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d mailflow
backend=$(docker run -d --pull never --network "$net" --network-alias "$name-api" --memory 1g --cpus 1 \
    --env-file "$scratch/backend.env" --add-host "auth-mailflow.orgworks.test:$address" \
    -v "$scratch/tls.pem:/mailflow-eval-ca.pem:ro" "rootedops/mailflow-backend:$tag")
frontend=$(docker run -d --pull never --network "$net" --memory 256m --cpus 1 \
    -e TLS_MODE=off -e "BACKEND_HOST=$name-api" "rootedops/mailflow-frontend:$tag")
front_addr=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$frontend")
cat >"$scratch/nginx.conf" <<NGINX
pid $scratch/nginx.pid;
error_log $scratch/proxy.log;
events {}
http {
    access_log off;
    server {
        listen $address:19443 ssl;
        listen 127.0.0.1:19443 ssl;
        server_name auth-mailflow.orgworks.test;
        ssl_certificate $scratch/tls.pem;
        ssl_certificate_key $scratch/tls.key;
        location / {
            proxy_pass http://127.0.0.1:9000;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Forwarded-Host \$http_host;
            proxy_set_header X-Forwarded-Proto https;
            proxy_set_header X-Forwarded-For \$remote_addr;
        }
    }
    server {
        listen 127.0.0.1:18445 ssl;
        server_name mailflow.orgworks.test;
        ssl_certificate $scratch/tls.pem;
        ssl_certificate_key $scratch/tls.key;
        location / {
            proxy_pass http://$front_addr:80;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Forwarded-Proto https;
            proxy_set_header X-Forwarded-For \$remote_addr;
            proxy_set_header Upgrade \$http_upgrade;
            proxy_set_header Connection upgrade;
        }
    }
}
NGINX
sudo -n nsenter -n -t "$pid" nginx -p "$scratch" -c "$scratch/nginx.conf"
proxy=$(cat "$scratch/nginx.pid")
for attempt in $(seq 1 50); do
    if native curl -ksf --resolve mailflow.orgworks.test:18445:127.0.0.1 https://mailflow.orgworks.test:18445/api/health >/dev/null; then break; fi
    sleep 1
done
native curl -ksf --resolve mailflow.orgworks.test:18445:127.0.0.1 https://mailflow.orgworks.test:18445/api/health >/dev/null
native "$py" tests/mailflow/authentik_fixture.py setup "$scratch" "$MAILFLOW_EVAL_DIR"
printf '%s\n' '127.0.0.1 localhost mailflow.orgworks.test auth-mailflow.orgworks.test' >"$scratch/hosts"
sudo -n nsenter -n -t "$pid" unshare --mount --propagation private sh -ec '
    mount --bind "$1" /etc/hosts
    shift
    exec runuser -u "$1" -- env "$2" "$3" "$6" "$7" "$8" "$4" tests/mailflow/native-oidc.cjs "$5"
' mf-native "$scratch/hosts" "$(id -un)" \
    "MAILFLOW_PLAYWRIGHT=${MAILFLOW_PLAYWRIGHT:-playwright}" "MAILFLOW_SOURCE_SHA=$MAILFLOW_SOURCE_SHA" "$node" "$scratch" \
    "ORGWORKS_MACHINE_RUNNER=${ORGWORKS_MACHINE_RUNNER:-}" "ORGWORKS_BROKER_PYTHON=${ORGWORKS_BROKER_PYTHON:-}" \
    "ORGWORKS_BROKER_FIXTURE=$MAILFLOW_EVAL_DIR"
if [[ -n "${ORGWORKS_PROBE:-}" ]]; then
    sudo -n nsenter -n -t "$pid" unshare --mount --propagation private sh -ec '
        mount --bind "$1" /etc/hosts
        shift
        exec runuser -u "$1" -- "$2" "$3" https://mailflow.orgworks.test:18445 "$4" authentik --ca-file "$5/tls.pem"
    ' mf-probe "$scratch/hosts" "$(id -un)" "$py" "$ORGWORKS_PROBE" "$MAILFLOW_SOURCE_SHA" "$scratch"
fi

if [[ "$keep" -gt 0 ]]; then
    # Seed one disabled synthetic Google account bound to synthetic-organization.apps.googleusercontent.com
    # so the live operator evaluation demonstrates both associated (accountCount=1, delete-protected,
    # replacement-eligible) and unused (accountCount=0, editable/deletable) Google OAuth applications
    # without attempting any outbound Gmail IMAP/SMTP connection.
    docker exec -i "$db" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d mailflow <<'SQL'
INSERT INTO email_accounts (
    user_id, name, email_address, color, protocol,
    imap_host, imap_port, imap_tls,
    smtp_host, smtp_port, smtp_tls,
    auth_user, oauth_provider, oauth_client_id, enabled, sort_order
)
SELECT
    u.id,
    'Synthetic Google Workspace (associated example)',
    'synthetic-google@dankmushrooms.net',
    '#4285f4',
    'imap',
    'imap.gmail.com', 993, true,
    'smtp.gmail.com', 587, 'STARTTLS',
    'synthetic-google@dankmushrooms.net',
    'google',
    'synthetic-organization.apps.googleusercontent.com',
    false,
    99
FROM users u
WHERE u.is_admin = true
ORDER BY u.created_at ASC
LIMIT 1
ON CONFLICT DO NOTHING;
SQL
    native "$py" tests/mailflow/relay.py "$scratch" >"$scratch/relay.log" 2>&1 &
    for attempt in $(seq 1 10); do
        [[ ! -f "$scratch/relay.pid" ]] || break
        sleep 1
    done
    relay=$(cat "$scratch/relay.pid")
    echo "MailFlow evaluation ready. Private access directory $scratch"
    deadline=$(($(date +%s) + keep))
    while [[ $(date +%s) -lt "$deadline" && ! -f "$scratch/stop" && -f "$MAILFLOW_EVAL_DIR/gateway.pid" ]]; do
        sleep 2
    done
fi

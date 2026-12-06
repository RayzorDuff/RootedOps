# Omnigent operations

Omnigent is an optional RootedOps service in the standard Compose project under profile `omnigent`. It stays disabled by default and does not start automatically during a TestN restore. Production deployment requires operator approval, current backups, private mode-0600 configuration, Authentik OIDC setup, and verified immutable image digests.

## Components and boundaries

- The upstream Omnigent server (`v0.24.0`) runs in Docker with Authentik OIDC enabled (`OMNIGENT_AUTH_ENABLED=1`, `OMNIGENT_AUTH_PROVIDER=oidc`).
- PostgreSQL (`16.14-alpine3.22`) persists server records on `omnigent_pgdata`. The `omnigent_data` volume mounts at `/data` for artifacts (`/data/artifacts`), server configuration (`/data/config.yaml`), and operator rosters (`/data/admins`).
- Only the server HTTP port binds to loopback (`127.0.0.1:18080`). PostgreSQL has no published host port.
- The server container runs with `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `init: true`, and a `noexec,nosuid` `/tmp` tmpfs. No Docker socket, native account home, provider credential, or host filesystem is mounted into the server.
- Native execution runners stay under their existing Linux accounts (`ai-dank`, `ai-edanks`, `ai-rooted`) with their existing SSH identities, native OAuth logins, and Bubblewrap/AppArmor protections. Do not copy SSH keys or provider tokens into the server container, and do not add a separate Gemini API key requirement for native Antigravity OAuth.
- Remote local inference uses the Windows Dell's Ollama service over the existing private network rather than requiring a permanent Dell execution runner.
- Existing LibreChat and Kids AI deployments remain unchanged until an appropriate replacement passes independent acceptance.

## Verified image digests

Both multi-platform OCI image index digests (used in `.env`) and platform-specific manifest digests were verified directly against the official GHCR and Docker Hub Registry v2 APIs:

| Image | Multi-platform OCI index digest | `linux/amd64` manifest digest | `linux/arm64` manifest digest |
| --- | --- | --- | --- |
| `ghcr.io/omnigent-ai/omnigent-server:v0.24.0` | `sha256:c5d7fad37e08c5b65d4fce1433e13a982e55354f8742dff2c2368a9acee5b076` | `sha256:5cfb86db4058e26dfd0f1900dce9f53ad089a919ea4a88503e7ffb4353eb78a3` | `sha256:d9c782523188ec6ba720ee7fef3e7c7f9a1c7c5e46ec211e396645bfe7c1c077` |
| `postgres:16.14-alpine3.22` | `sha256:786dab398303b8ce7cb76b407bb21ef2e4dfbbbd4c6abcf3d29b3130467ffdbc` | `sha256:34f930aa0165362d109e1c53d6270b883792a4ee86884b4d108ce87e051619c8` | `sha256:4b65ad5bf852855a1fe4dd21630071f462f026de94304425d6098e2e233d53bc` |

Re-verify directly on the production Linode before pulling:

```bash
docker buildx imagetools inspect --raw \
  "ghcr.io/omnigent-ai/omnigent-server:v0.24.0" | sha256sum
docker buildx imagetools inspect --raw \
  "postgres:16.14-alpine3.22" | sha256sum
```

Pin the multi-platform OCI index references in `.env`:

```text
OMNIGENT_SERVER_IMAGE=ghcr.io/omnigent-ai/omnigent-server:v0.24.0@sha256:c5d7fad37e08c5b65d4fce1433e13a982e55354f8742dff2c2368a9acee5b076
OMNIGENT_POSTGRES_IMAGE=postgres:16.14-alpine3.22@sha256:786dab398303b8ce7cb76b407bb21ef2e4dfbbbd4c6abcf3d29b3130467ffdbc
```

The fail-closed checker (`scripts/check_omnigent_config.py`) rejects floating or tag-only image references.

## Configuration, Authentik OIDC, and NGINX

1. Check host capacity before enabling the profile (`free -h`, `df -h /var/lib/docker`, `docker stats --no-stream`) and confirm a verified current production backup exists.
2. Create an Authentik OIDC provider and application for Omnigent:
   - Exact redirect URI: `https://omnigent.dankmushrooms.net/auth/callback`
   - Issuer URL: `https://auth.dankmushrooms.net/application/o/omnigent/` (confirm exact metadata from Authentik)
   - Scopes: `openid email profile`
   - Token endpoint auth method: `client_secret_post`
   - Restrict application access to authorized operator accounts.
3. Update the private mode-0600 RootedOps `.env` with the Omnigent keys from `.env.example`. Generate `OMNIGENT_DB_PASSWORD` and `OMNIGENT_OIDC_COOKIE_SECRET` independently using `openssl rand -hex 32`. Never pass secrets on command lines, in shell history, or in container images.
4. Point `omnigent.dankmushrooms.net` to the production host, install the reviewed vhost from [nginx/production/omnigent.conf](../../nginx/production/omnigent.conf) (or embed [nginx/omnigent.conf.example](../../nginx/omnigent.conf.example) in an existing TLS server block), and provision TLS with Certbot. WebSocket upgrade headers (`Upgrade`, `Connection "upgrade"`), disabled proxy buffering, and long read/send timeouts are required for live sessions and tool streams.

Validate configuration before starting containers:

```bash
cd /opt/RootedOps
umask 077
chmod 600 .env
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent config --quiet
```

## Staged deployment sequence

Run only after operator review, current backups, private `.env` completion, and digest confirmation:

```bash
OPERATOR_APPROVED_COMMIT="0000000000000000000000000000000000000000"
git fetch origin
git checkout --detach "$OPERATOR_APPROVED_COMMIT"
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent config --quiet
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent pull omnigent-postgres omnigent
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent up -d omnigent-postgres omnigent
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent ps omnigent-postgres omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
sudo nginx -t
```

Because OIDC claims do not automatically grant Omnigent administrator status, promote the operator email via the persistent `/data/admins` roster before first browser sign-in (additive; removing a line later does not demote):

```bash
OPERATOR_ADMIN_EMAIL="operator@dankmushrooms.net"
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent exec -T omnigent \
  sh -ec 'printf "%s\n" "$1" >> /data/admins' _ "$OPERATOR_ADMIN_EMAIL"
```

Verify authenticated login and WebSocket streaming from a desktop and mobile browser before registering native hosts.

## Native runner installation and acceptance

Install and register one account at a time, starting with `ai-dank` over an interactive SSH session as that unprivileged user (never as root):

```bash
OMNIGENT_SERVER_URL="https://omnigent.dankmushrooms.net"
bash /opt/RootedOps/scripts/install_omnigent_host.sh "$OMNIGENT_SERVER_URL"
```

The installer creates a user-owned mode-0700 virtual environment at `~/.local/opt/omnigent-v0.24.0`, enforces mode-0700 on `~/.omnigent` (or `$OMNIGENT_DATA_DIR`), installs the pinned `v0.24.0` tag, and invokes upstream `omnigent login`, `omni host enable`, and `omni host status`. Manage the per-user service with upstream commands (`omni host status`, `omni host stop`, `omni host enable`, `omni host disable`).

Before registering `ai-edanks` or `ai-rooted`:

1. Confirm `ai-dank` uses its native Google AI Pro OAuth session (shared allowance pool with the Mac; do not treat as separate quotas) and retains Bubblewrap/AppArmor protections.
2. Verify the Antigravity ACP harness runs `agy acp --stdio --sandbox` with structured per-command approval rather than silently falling back to print mode or unrestricted flags.
3. Run a supervised synthetic read-only check (`wc -l fixture.txt`): confirm the UI displays the exact command, approve once and verify output/exit status, then deny a second request and confirm no execution occurs.
4. Keep unattended shell and edit execution disabled until independent OS-level filesystem and network containment checks pass on a synthetic canary workspace.

## Backup, TestN restore, and validation boundary

When the `omnigent` group is installed, `scripts/recovery_bundle.py` and `backup/backup-stack.sh` capture `db/omnigent-postgres.sql.gz` and `volumes/omnigent_data.tgz` in both global and grouped (`chat` snapshot group) nightly backups.

During TestN preparation and restore (`scripts/host_recovery.py`, `scripts/full_restore.py`, and `backup/restore-stack.sh`):

- `COMPOSE_PROFILES` stays empty, `omnigent` services remain stopped, and all TestN Docker networks stay `internal: true`.
- `OMNIGENT_DOMAIN` and `OMNIGENT_PUBLIC_HOST` are remapped to the TestN hostname, `OMNIGENT_OIDC_CLIENT_ID` and `OMNIGENT_OIDC_CLIENT_SECRET` stay blank, and TestN retains its freshly generated `OMNIGENT_OIDC_COOKIE_SECRET` instead of copying the production cookie signing secret.
- Restoring production data into TestN does not resume production tasks, reconnect production runners, or activate schedules.
- TestN remains a parent-controlled validation target without independent AI credentials. Do not grant native worker accounts general Test3 or production SSH keys; keep any automated parent-to-TestN validation bridge as a separate reviewed follow-on component.

## Upgrade and rollback

Before upgrading Omnigent or PostgreSQL:

1. Capture and validate a complete recovery bundle.
2. Pin the new version tags and registry-verified `@sha256` digests, review upstream migration notes, and test restore on isolated TestN with execution disabled.
3. Update the private `.env` and recreate only `omnigent-postgres` and `omnigent`, keeping the prior digests and backup until acceptance passes.

Rollback never removes volumes (`omnigent_pgdata`, `omnigent_data`):

```bash
cd /opt/RootedOps
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent stop omnigent
# Restore the previously approved image digest in the private .env.
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent up -d --no-deps omnigent
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent ps omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
```

If an upstream schema migration already ran, do not point an older server image at the migrated database without explicit backward-compatibility evidence. Stop both containers and restore the matching database and `/data` snapshot onto a separate recovery target before replacing production state.

## Current acceptance boundary

Prior native acceptance demonstrated authenticated AGY 1.5.25 ACP session exchange and explicit one-time approval of `wc -l fixture.txt` on `ai-dank`. Production server deployment, browser/mobile OIDC verification, native host service reconnect, filesystem/network containment, Dell Ollama inference checks, and end-to-end Omnigent backup/restore acceptance remain explicit operator acceptance steps on the target hosts.

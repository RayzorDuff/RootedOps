# Omnigent operations

Omnigent is an optional RootedOps service in the normal Compose project. The initial configuration is opt-in under profile `omnigent`; it does not start automatically on a TestN restore. Production deployment is not authorized until the image digests below are independently confirmed and the release candidate has passed review.

## Components and boundaries

- The upstream Omnigent server is version-pinned and configured for Authentik OIDC.
- PostgreSQL persists server records. The Omnigent data volume persists artifacts and server state files.
- Only the server's HTTP port is bound to loopback. PostgreSQL has no published port.
- No Docker socket, native account home, provider credential or host root filesystem is mounted into the server.
- Native runners retain their existing Linux accounts and credentials. Register them only after independent supervised acceptance. Do not copy SSH or provider secrets to the orchestration container.
- The `omnigent` Compose profile is intentionally absent from TestN generated configuration. Restoring application records does not authorize execution.

## Configuration and image pinning

The private RootedOps `.env` must be owned by the deployment operator and mode 0600. Configure the Omnigent keys in `.env.example` and generate independent secrets with `openssl rand -hex 32`. Do not copy the production environment file or OIDC client secret to a restored host.

Set `OMNIGENT_SERVER_IMAGE` and `OMNIGENT_POSTGRES_IMAGE` to reviewed, architecture-compatible, version-tagged references with publisher-verified `@sha256` digests. The checked-in configuration refuses tag-only image references. The v0.24.0 release is the candidate upstream version; obtain the release image digests directly from the official GHCR package metadata for the chosen platform before deployment. The currently verified package listing does not yet expose a v0.24.0 release digest, so the service remains fail-closed until that evidence is recorded.

Validate before starting:

```bash
cd /opt/RootedOps
umask 077
chmod 600 .env
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent config --quiet
```

Never put the OIDC client secret into a command line, shell history, ticket or container image.

## Authentik and DNS

Create an Authentik OIDC provider and application for Omnigent. Register the exact callback `https://omnigent.dankmushrooms.net/auth/callback`; use issuer URL emitted by the provider metadata. Restrict allowed users to the intended email domain. Store client ID/secret in the private `.env`. Point the permanent hostname to the production proxy, install TLS through the maintained NGINX/Certbot setup, and include [nginx/omnigent.conf.example](../../nginx/omnigent.conf.example) in the TLS server. WebSocket upgrade headers are required for live sessions and tool streams.

## Deployment sequence

Run only after the candidate is merged through normal release approval, private configuration is complete, backups are current, and digests are verified:

```bash
git fetch origin
git checkout --detach <operator-approved-commit>
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent config --quiet
docker compose --env-file .env -f docker/docker-compose.yml pull omnigent-postgres omnigent
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent up -d omnigent-postgres omnigent
docker compose --env-file .env -f docker/docker-compose.yml ps omnigent-postgres omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
sudo nginx -t
```

After the authenticated browser check, register each existing native host from the Omnigent UI using its existing per-user connection. Confirm the remote hostname, exact account, selected native agent/model, permission mode and task scope. Start with a synthetic read-only task, then explicit supervised shell approval and a scoped edit. Keep unattended execution disabled until denied-path checks and independent OS containment pass.

## TestN restore and validation

The backup inventory and TestN preparation must preserve database and artifact data while removing production identities from generated test configuration. Do not enable `--profile omnigent` automatically during restore. Test identities, test OIDC client credentials and test runner targets must be created explicitly. Never connect restored sessions to production runners or restart production schedules. Agent work must not receive general Test3/production credentials. Parent-controlled Test3 validation stays outside the agent runner and uses only the authorized restricted validation path.

## Backup, upgrade and restore

The normal RootedOps backup pipeline should include the optional Omnigent group only when the service is installed. Preserve the logical Omnigent database dump, artifact volume, exact image references and required OIDC/cookie configuration in the encrypted restricted backup. Keep production secrets separate from restored TestN secrets. Do not restore a live production OIDC identity or activate the runner profile as a side effect of restore.

Before an upgrade, capture and validate a complete recovery bundle. Pin the new Omnigent server and PostgreSQL digests, review upstream migration notes, test a copy on isolated TestN with execution disabled, then change the private production `.env` and recreate only the Omnigent services. Retain the previous digest and backup through acceptance.

## Rollback

Rollback never deletes application volumes:

```bash
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent stop omnigent
# Restore the previously approved image digest in the private .env.
python3 scripts/check_omnigent_config.py --env-file .env
docker compose --env-file .env -f docker/docker-compose.yml --profile omnigent up -d --no-deps omnigent
docker compose --env-file .env -f docker/docker-compose.yml ps omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
```

If a database schema migration has run, do not point the old application binary at the migrated database without upstream compatibility evidence. Stop both services and restore the matching database and artifact snapshot to a separate recovery target; obtain operator approval before replacing production volumes. Keep NGINX/DNS changes reversible and do not remove the previous route until the rollback window ends.

## Current acceptance boundary

The existing operator demonstrated ACP login/session/permission exchange and explicitly approved a harmless `wc -l fixture.txt` command on ai-dank. This does not establish filesystem containment, editing boundaries, server persistence, mobile operation, backup restore or production deployment acceptance. Those remain separately required native acceptance items.

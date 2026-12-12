# Install RootedOps

Choose the path that matches your task:

| Task | Procedure |
| --- | --- |
| Evaluate an empty installation on a disposable Ubuntu 24.04 host | [Getting started](GETTING_STARTED.md) |
| Install a new production environment | Administrator-led procedure below |
| Recover an existing installation and its data | [Backup and recovery](docs/operations/backup-and-recovery.md); do not initialize an empty site first |

RootedOps has no turnkey production installer. The production procedure uses its existing Compose definitions, initialization services and application setup interfaces. It requires a reviewed installation configuration; `linode_bootstrap.sh` remains an isolated evaluation/recovery tool.

## 1. Prepare the host and installation plan

Use Ubuntu 24.04 LTS, a sudo-enabled administrator, SSH keys, an independent recovery console, reliable time synchronization and sufficient memory/storage for all selected applications, databases and image builds. There is no validated minimum full-stack specification. Record the host, installation directory, Compose project names, chosen image revisions, domains and backup owner before proceeding.

Install maintained Docker Engine and Compose v2 following [Docker's Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/). The override example below requires Compose **2.24.4 or newer**. Install Git, OpenSSL, Python 3 with YAML support, Nginx, Certbot, rclone, PostgreSQL client utilities, UFW and fail2ban from your reviewed package sources. For an administrator-managed Ubuntu host:

```bash
sudo apt-get update
sudo apt-get install -y git openssl python3 python3-yaml nginx certbot python3-certbot-nginx rclone postgresql-client ufw fail2ban
sudo systemctl enable --now docker nginx fail2ban
sudo docker compose version
```

Allow your actual SSH port before enabling the firewall, then permit HTTP/HTTPS for the intended proxy. Keep application/database ports private; Docker-published ports are not adequately protected merely by adding UFW rules.

Clone the repository as the installation owner and select the reviewed published revision:

```bash
cd "$HOME"
git clone https://github.com/RayzorDuff/RootedOps.git
cd RootedOps
git checkout --detach v1.6.0
umask 077
cp .env.example .env
chmod 600 .env
install -d -m 700 "$HOME/.config/rootedops"
```

Do not run this procedure in a restored checkout or reuse another installation's database volumes.

Prepare the dedicated agent accounts on the reviewed host:

```bash
sudo apt-get install -y --no-install-recommends nodejs npm curl ca-certificates
sudo bash scripts/install-linode-ai-agents.sh
```

### Native development agents

Bootstrap also creates `ai-edanks`, `ai-dank` and `ai-rooted` with private
homes and development directories, installs Antigravity and Codex 0.174.0
as each unprivileged user, and verifies their executable availability.
The Antigravity installer selects the current upstream release; record its
actual version during acceptance. Existing working installations are preserved;
a conflicting Codex version or unexpected privileged group stops provisioning.
The separate optional `--with-codex` operator installer retains its own pin.

This is CLI provisioning, not an always-running service. No provider login,
inference, paid billing, SSH key generation or copying of authentication state
occurs automatically. For each host, install the appropriate operator's public
SSH key into the matching account's private `.ssh/authorized_keys` (mode 0600).
Keep the private key on the workstation. Verify the host key before connecting.
Use `sudo -iu ai-dank` (or the intended account), then run
`~/.local/bin/agy --sandbox --effort medium` and
`~/.local/bin/codex login --device-auth` for explicit browser authentication.
Check `agy usage --json` and `codex login status` using the absolute binary
paths over SSH. Account identity and eligibility are operator-verified;
never rotate accounts to bypass allowance limits. Test hosts use explicit
test authorization; do not copy production OAuth stores or private keys.
Keep agent source separate from live deployment trees, and do not grant
sudo, Docker socket access or production secrets to these users.


## 2. Configure identities, secrets and images

Edit the private `.env` using the [configuration reference](docs/CONFIGURATION.md). Replace every sample password/token, configure the real ERP site name, application HTTPS URLs, SMTP sender and backup destination, and leave external integrations disabled until configured. Use unique generated secrets and a private recovery record; do not regenerate encryption keys on subsequent startups.

Keep `COMPOSE_PROFILES` empty initially. Identity, mail and Minecraft are deliberate additions. Preserve the Compose project name after creation because it determines volume identity. Retain the database service/port names used by the supplied definitions; public domains and business identities are configurable independently.

Review image versions before pulling/building. Several source defaults float with upstream releases. For Documenso, the source build follows `DOCUMENSO_REF` and an older default Node toolchain; do not treat rebuilding upstream `main` as a reproducible install. Use an explicitly reviewed compatible published image or your verified build, and record its digest. The isolated generator uses `ghcr.io/documenso/documenso:v2.20.0`; this is an existing compatibility reference, not a promise that every later upstream image is compatible.

ERPNext's custom image includes HRMS, Employee Self Service and the RootedOps apps. Set compatible ERPNext/HRMS/ESS revisions in `.env` before building. Existing data recovery must instead use the exact archived image identities and original keys.

## 3. Make the production Compose configuration private

Create `$HOME/.config/rootedops/production.yml` with the following reviewed overrides. Set `DOCUMENSO_RUNTIME_IMAGE` in private `.env` to the compatible image/digest you selected. The core source publishes some database and HTTP ports on all interfaces; these overrides **replace**, rather than append to, those mappings.

```yaml
services:
  signaturegate-postgres:
    ports: !override []
  mushroomprocess-bridge-postgres:
    ports: !override []
  documenso-postgres:
    ports: !override []
  nocodb:
    ports: !override ["127.0.0.1:8080:8080"]
  n8n:
    ports: !override ["127.0.0.1:5678:5678"]
  appsmith:
    ports: !override ["127.0.0.1:8081:80"]
  listmonk:
    ports: !override ["127.0.0.1:9000:9000"]
  documenso:
    build: !reset null
    image: ${DOCUMENSO_RUNTIME_IMAGE:?Set a reviewed Documenso image}
    ports: !override ["127.0.0.1:3002:3000"]
  erpnext-frontend:
    ports: !override ["127.0.0.1:8086:8080"]
```

These ports must agree with your proxy and environment settings. Override any other selected service that publishes a non-loopback port. `!override` is necessary because ordinary Compose list merging can retain the original exposure; see [Compose merge semantics](https://docs.docker.com/reference/compose-file/merge/).

Use the same command prefix throughout installation and routine administration:

```bash
core=(sudo docker compose --env-file "$PWD/.env" -p rootedops -f "$PWD/docker/docker-compose.yml" -f "$HOME/.config/rootedops/production.yml")
"${core[@]}" config --quiet
```

Review the resolved model privately, including port bindings, build references, required files and initializer commands. Do not print the resolved environment into a ticket. On a new install, `rootedops` is the selected project name; on an existing installation use its actual name and overrides rather than changing them to match this example.

## 4. Prepare files and runtime images

Create the Listmonk upload directory. Provide the approved signing P12 file at `documenso/certs/cert.p12`, set its matching passphrase in `.env` and make it readable by the selected Documenso image's runtime user. Preserve it for recovery. The generated evaluation certificate must not be used for production agreements.

```bash
install -d listmonk/uploads documenso/certs
"${core[@]}" pull --ignore-buildable
"${core[@]}" build erpnext-backend
"${core[@]}" run --rm --no-deps --entrypoint sh documenso -c 'test -r /opt/documenso/cert.p12'
```

Copy the P12 privately before the final command; an absent file is not a directory Docker should invent. Failed pulls/builds or unreadable files must be corrected before startup. Recording a registry digest is different from assuming a local image ID is pullable on another host.

## 5. Initialize the new ERP site in order

Start database/cache dependencies, wait for MariaDB to be healthy, then run the supplied initialization services. Run these commands only for the intended fresh installation:

```bash
"${core[@]}" up -d erpnext-db erpnext-redis-cache erpnext-redis-queue
"${core[@]}" ps
```

When MariaDB is healthy:

```bash
"${core[@]}" run --rm --no-deps erpnext-apps-init
"${core[@]}" run --rm --no-deps erpnext-configurator
"${core[@]}" --profile erpnext-init run --rm --no-deps erpnext-bootstrap
"${core[@]}" up -d erpnext-backend erpnext-websocket erpnext-frontend
```

The initializer copies image-owned apps into the persistent apps volume; the configurator writes site/Redis settings; bootstrap creates the site and installs the configured applications. Confirm the site and installed apps before enabling workers. Interrupted initialization requires inspection, not deleting volumes or blindly repeating a fresh-site operation.

Some Compose versions tokenize multiline `bash -lc` initializer bodies. Before execution, ensure each is a single shell argument in the resolved model. If necessary, copy its exact source body into the third `entrypoint` element and set `command: []` in the private override, as the existing isolated generator does. This is a configuration compatibility issue, not permission to edit the initializer's application behavior.

## 6. Start services and claim initial accounts privately

With the site initialized and required files/images present, start the core stack and inspect its state:

```bash
"${core[@]}" up -d --no-build --pull never
"${core[@]}" ps --all
```

Reach HTTP services through local-only SSH tunnels while first-run setup is open; for example, forward workstation port 18081 to host `127.0.0.1:8081`. Claim accounts before installing public routes. Application accounts are separate from database credentials.

| Service | First administration |
| --- | --- |
| ERPNext | Sign in as `Administrator` using `ERPNEXT_ADMIN_PASSWORD`; complete the organization setup wizard and verify installed apps. |
| Appsmith | Complete its first-run administrator setup; import application definitions only from the owning projects' reviewed artifacts. |
| n8n | Create the instance owner through the setup UI. Legacy `N8N_BASIC_AUTH_*` fields do not provision an owner or secure current n8n versions. |
| NocoDB | Complete first-user setup; connect only intended local databases with least-privilege credentials. |
| Listmonk | The supplied command installs/upgrades its schema; use the configured initial admin credentials, then set SMTP and `/listmonk/uploads` media storage. |
| Documenso | Signup is disabled in source Compose. Permit a temporary, private signup only for the approved initial account, verify its email, then disable signup again. Regular signup does not automatically grant administrator rights. |
| LibreChat instances | Registration is controlled separately per instance. Temporarily enable it only behind private access for initial account creation, then restore the intended registration policy. |

For Documenso's first administrator, follow the [pinned-version account/role procedure](https://docs.documenso.com/docs/self-hosting/deployment/docker-compose). Current upstream documents an explicit database `ADMIN` role update; verify the selected image's `User.roles` schema and exact account before any update. Keep that initial privilege operation private and scoped to the new installation. Do not copy a guessed SQL statement into an existing production database.

For a reviewed new Documenso database with the documented schema, the initial role operation can be performed through its own PostgreSQL service:

```bash
"${core[@]}" exec -it documenso-postgres sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Inside psql, inspect the selected version's schema and the exact account first:

```sql
\d "User"
\prompt 'Approved initial administrator email: ' admin_email
SELECT id, email, roles FROM "User" WHERE email = :'admin_email';
BEGIN;
UPDATE "User" SET roles = '{ADMIN}' WHERE email = :'admin_email' RETURNING id, email, roles;
```

Commit only when the schema matches, the selected account is correct and the result is exactly one intended row; otherwise `ROLLBACK`. This is an initial privilege operation, not routine account synchronization. After successful `COMMIT`, verify admin access and restore `NEXT_PUBLIC_DISABLE_SIGNUP: "true"` in the private override/source-effective environment, recreating only Documenso. A temporary override with that setting `"false"` permits the private initial signup; do not expose public registration during setup.

n8n uses its [supported owner/user management](https://docs.n8n.io/hosting/configuration/user-management-self-hosted/); configure SMTP for invitations and password recovery. RootedOps passes integration values to n8n but does not configure its full invitation SMTP configuration for you. Add only the reviewed SMTP settings to the private override where needed.

## 7. Configure domains and HTTPS

Choose your own service domains and set their public URLs before use. Validate A/AAAA records against the host. Copy relevant `nginx/` templates into private host configuration, replace every sample domain/port and keep callback/webhook paths intact. Templates are starting points, not production domain provisioning.

For each reviewed HTTP site, enable its Nginx configuration, check it and request TLS using the actual domain:

```bash
sudo nginx -t
sudo systemctl reload nginx
sudo certbot --nginx -d YOUR_SERVICE_DOMAIN
sudo certbot renew --dry-run
```

Expose only intended services. Restrict administrative routes as appropriate, preserve proxy/WebSocket/forwarded-protocol settings and test application links, authentication, callbacks and webhook URLs using HTTPS. An HTTP response alone does not establish permission or integration acceptance.

## 8. Add websites and optional services deliberately

WordPress sites, Tymeslot and Rallly are separate projects. Follow [websites and publication](docs/operations/websites-and-publication.md) or [optional services](docs/operations/optional-services.md) with their required mounts, credentials and independent project names. Identity and webmail are opt-in profiles; [identity and access](docs/operations/identity-and-access.md) describes their initial administration. A newly started service is not a configured mailbox, authorized identity or accepted payment channel.

## 9. Protect and hand over the installation

Configure the existing backup account/destination and scheduler using [Backup and recovery](docs/operations/backup-and-recovery.md). Preserve private overrides with the installation's protected configuration/recovery record; do not assume the base Compose file describes them. Verify the running inventory, initial accounts, external mail configuration, backups, TLS renewal, health and restart behavior before calling the installation operational.

See [Troubleshooting](docs/TROUBLESHOOTING.md) for current installation limits. This documentation review did not execute a new installation or certify untested provider workflows.

## Optional Omnigent shared agent workspace

Omnigent is an optional service in the standard Compose project. Review [Omnigent operations](docs/operations/omnigent.md) before enabling its Compose profile. The service remains off by default, including in TestN recovery. Production startup requires Authentik OIDC, a private mode-0600 `.env`, and publisher-verified immutable image digests.

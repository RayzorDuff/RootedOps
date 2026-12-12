# Getting started

Evaluate RootedOps on a fresh Ubuntu 24.04 LTS host using the existing isolated bootstrap. At the end, you will have generated deployment configuration, running services and a private way to begin application setup.

**Restoring existing data?** Follow [Backup and recovery](docs/operations/backup-and-recovery.md) instead. Its preparation stage is shared, but its restore sequence must happen before application startup.

## Before you begin

Use a disposable host with an interactive SSH terminal, a sudo-enabled user, Internet access for packages and images, and enough memory and disk for the full stack and image builds. There is no validated minimum resource specification. Keep an independent host console available while the bootstrap enables the firewall.

The checkout must have no existing runtime `.env` or generated deployment directory. Do not run the bootstrap on an operational host. It installs packages, enables Docker/Nginx/fail2ban and configures UFW to allow SSH, HTTP and HTTPS. Docker application ports are generated as loopback-only, on internal networks.

The environment includes the core applications, separate WordPress projects, Tymeslot and pinned Rallly configuration. Authentik and MailFlow remain optional profiles; Minecraft is excluded. Fresh databases do not include the MushroomProcess or SignatureGate application schemas or Appsmith definitions.

## 1. Get the published source

On the fresh host:

```bash
sudo apt-get update
sudo apt-get install -y git
cd "$HOME"
git clone https://github.com/RayzorDuff/RootedOps.git
cd RootedOps
git checkout --detach v1.6.0
```

This selects the published baseline. Use a separate development checkout for modifications.

## 2. Prepare the environment

```bash
sudo bash linode_bootstrap.sh "$PWD/.test-deployment"
```

Accept the `-test` hostname suffix, or select another nonempty test suffix if you need distinct names. This changes generated hostnames; it does not provision DNS. The generated hostnames currently follow the project's domain templates and are recorded in the private deployment receipt.

Preparation creates `.test-deployment/` with project Compose files, private credentials, internal networks, a local test SMTP sink and a test-only signing certificate. The repository `.env` becomes a symlink to the generated environment. No applications start during this step.

Keep generated files private. Do not replace them with `.env.example` or copy production credentials into the evaluation environment. The signing certificate is for testing, not real agreements. Dedicated native agent binaries are provisioned during bootstrap; authentication and use are optional.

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


## 3. Validate, then start an empty installation

```bash
sudo python3 scripts/host_recovery.py validate "$PWD/.test-deployment"
sudo python3 scripts/host_recovery.py start "$PWD/.test-deployment"
sudo python3 scripts/host_recovery.py status "$PWD/.test-deployment"
```

Validation checks Compose interpolation, isolation, ports and required bind sources. Startup builds images, waits for the ERPNext database, runs its initialization steps and starts the generated projects. It can take time; retain the output privately if a step fails.

Inspect the service states and health reported by `status`. Initialization jobs may have exited successfully while long-running services should be running. Status also writes a private startup receipt; it does not prove that application onboarding or every business workflow is complete.

If startup fails, inspect the failed service and its logs before changing anything. A partial installation is no longer a fresh bootstrap target. Do not delete volumes or rerun preparation to conceal the failure.

## 4. Open Appsmith privately

First-run administration should happen over SSH before any public exposure. On the deployment host, from the RootedOps checkout:

```bash
deployment="$PWD/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
appsmith_container=$("${core[@]}" ps -q appsmith)
sudo docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$appsmith_container"
```

Record the internal container address locally. From your workstation, replace the three uppercase placeholders and keep the command running:

```bash
ssh -N -L 127.0.0.1:18080:APPSMITH_CONTAINER_IP:80 SSH_USER@EVALUATION_HOST
```

Open **http://127.0.0.1:18080** and complete Appsmith's first-run account setup. Container addresses can change after recreation; repeat the lookup when needed. This direct-container tunnel also works where Docker's internal networks do not provide a usable host-side published port.

For n8n or NocoDB, use the same container lookup with service `n8n` or `nocodb` and tunnel to container port `5678` or `8080`. Other applications may require their configured hostname, administrator credentials and additional setup. Public HTTPS, OAuth and external integrations are separate deployment tasks.

## 5. Check what you have

Run `status` again after setup. Confirm that you can sign in to the application you evaluated and that the expected services remain healthy. Before treating a host as recoverable, configure backups and plan an isolated recovery exercise.

The [documentation index](docs/README.md) points to service references. Application imports, business data, production domains, external mail and payment services are not part of this empty evaluation installation.

## Current usability limits

The bootstrap prepares the whole supported environment rather than a small selectable evaluation. Host capacity and hostname-dependent application setup remain installation considerations. For a new production environment use [INSTALL](INSTALL.md); [Troubleshooting](docs/TROUBLESHOOTING.md) identifies the remaining usability limits. Do not disable isolation or substitute production startup commands for this evaluation path.

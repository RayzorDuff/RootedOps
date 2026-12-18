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
sudo docker buildx imagetools inspect --raw \
  "ghcr.io/omnigent-ai/omnigent-server:v0.24.0" | sha256sum
sudo docker buildx imagetools inspect --raw \
  "postgres:16.14-alpine3.22" | sha256sum
```

Pin the multi-platform OCI index references in `.env`:

```text
OMNIGENT_SERVER_IMAGE=ghcr.io/omnigent-ai/omnigent-server:v0.24.0@sha256:c5d7fad37e08c5b65d4fce1433e13a982e55354f8742dff2c2368a9acee5b076
OMNIGENT_POSTGRES_IMAGE=postgres:16.14-alpine3.22@sha256:786dab398303b8ce7cb76b407bb21ef2e4dfbbbd4c6abcf3d29b3130467ffdbc
```

The fail-closed checker (`scripts/check_omnigent_config.py`) rejects floating or tag-only image references.

## Configuration, Authentik OIDC, and NGINX

1. On the primary Linode, use the existing `dankmushrooms` deployment account and `~/RootedOps` checkout. Check host capacity before enabling the profile (`free -h`, `df -h /var/lib/docker`, `sudo docker stats --no-stream`) and confirm a verified current production backup exists.
2. Create an Authentik OIDC provider and application for Omnigent:
   - Exact redirect URI: `https://omnigent.dankmushrooms.net/auth/callback`
   - Issuer URL: `https://auth.danks.store/application/o/omnigent/` (confirm exact metadata from Authentik)
   - Scopes: `openid email profile`
   - Token endpoint auth method: `client_secret_post`
   - Use an explicitly bound Authentik operator group. The Authentik administrator used to configure the provider is distinct from an ordinary user account, even when their email strings match. Choose the intended application login by its actual Authentik user/subject and verify the emitted email; do not assume an unprovisioned operator mailbox exists. Set `OMNIGENT_OIDC_ALLOWED_DOMAINS` privately to the actual authorized email domains (for example `edanks.com` if the selected verified login belongs to that domain). The email domain restriction supplements, not replaces, the Authentik application policy.
3. Update the private mode-0600 RootedOps `.env` with the Omnigent keys from `.env.example`. Generate `OMNIGENT_DB_PASSWORD` and `OMNIGENT_OIDC_COOKIE_SECRET` independently using `openssl rand -hex 32`. Never pass secrets on command lines, in shell history, or in container images.
4. In Cloudflare's `dankmushrooms.net` DNS zone, add the `omnigent` A record pointing to the confirmed primary Linode IPv4 (initially DNS-only for the existing Certbot procedure); do not add AAAA unless verified. Keep the existing Authentik hostname `auth.danks.store` until its separate migration. Verify DNS with `dig +short A omnigent.dankmushrooms.net` and `dig +short AAAA omnigent.dankmushrooms.net`. Then install the reviewed vhost from [nginx/production/omnigent.conf](../../nginx/production/omnigent.conf) (or embed [nginx/omnigent.conf.example](../../nginx/omnigent.conf.example) in an existing TLS server block), and provision TLS with Certbot. WebSocket upgrade headers (`Upgrade`, `Connection "upgrade"`), disabled proxy buffering, and long read/send timeouts are required for live sessions and tool streams.

Validate configuration before starting containers:

```bash
cd "$HOME/RootedOps"
umask 077
install -d -m 700 "$HOME/.config/rootedops"
cp -p .env "$HOME/.config/rootedops/env.pre-omnigent.$(date -u +%Y%m%dT%H%M%SZ)"
chmod 600 .env
# Preserve all existing settings; add only the reviewed Omnigent keys.
# Use the actual existing Compose project and any private overrides in this array.
DC=(sudo docker compose --env-file "$PWD/.env" -f "$PWD/docker/docker-compose.yml")
# Confirm the project and configuration files from existing container labels before proceeding.
sudo docker inspect appsmith --format '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.project.config_files"}}'
sudo ss -ltnp | grep ':18080' || true
python3 scripts/check_omnigent_config.py --env-file .env
"${DC[@]}" --profile omnigent config --quiet
```

## Local OIDC routing and Cloudflare Error 1010

Production acceptance on December 9, 2026 established that Authentik authorization and token exchange succeeded, but PyJWT urllib JWKS retrieval through Cloudflare returned HTTP 403 (1010). A disposable container using the pinned Omnigent image and Docker `host-gateway` resolved the local origin and retrieved discovery and JWKS with HTTP 200 and normal TLS verification. The server now maps `OMNIGENT_OIDC_ORIGIN_HOST` to `host-gateway` in Compose. Set it to the hostname of `OMNIGENT_OIDC_ISSUER`; existing production environments lacking the key default to `auth.danks.store`. Change both together when migrating Authentik. This requires local NGINX HTTPS to be reachable from the container and a valid certificate for the issuer. Do not disable certificate or JWT verification, change public DNS, or weaken Cloudflare rules. TestN preparation explicitly remaps the origin and issuer to its own Authentik hostname, leaves credentials blank and the profile disabled; isolated networks may block host access until explicitly reviewed activation. Full restore retains the generated target routing rather than importing production routing.

After merging the routing fix, validate the private configuration and Compose, then recreate only the server with `"${DC[@]}" --profile omnigent up -d --no-deps omnigent`. Verify discovery and JWKS from inside the running container using Python urllib (HTTP 200), and start a fresh browser login. Preserve the existing database and artifact volumes. Check the same connectivity before activating on a recovered host.

## Staged deployment sequence

Run only after the approved integration is merged into main, current backups, private `.env` completion, and digest confirmation. Confirm a clean tracked working tree and the exact approved main revision; do not deploy from an unmerged feature branch. Use the same reviewed `DC` array throughout:

```bash
git fetch origin main
git status --short
git switch main
git merge --ff-only origin/main
# Confirm HEAD equals the operator-approved merged revision before starting.
git rev-parse HEAD
python3 scripts/check_omnigent_config.py --env-file .env
"${DC[@]}" --profile omnigent config --quiet
"${DC[@]}" --profile omnigent pull omnigent-postgres omnigent
"${DC[@]}" --profile omnigent up -d omnigent-postgres omnigent
"${DC[@]}" --profile omnigent ps omnigent-postgres omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
sudo nginx -t
```

Because OIDC claims do not automatically grant Omnigent administrator status, promote the operator email via the persistent `/data/admins` roster before first browser sign-in (additive; removing a line later does not demote):

```bash
read -r -p "Verified email of the intended Omnigent administrator: " OPERATOR_ADMIN_EMAIL
test -n "$OPERATOR_ADMIN_EMAIL"
"${DC[@]}" --profile omnigent exec -T omnigent \
  sh -ec 'touch /data/admins; grep -Fxq -- "$1" /data/admins || printf "%s\n" "$1" >> /data/admins' _ "$OPERATOR_ADMIN_EMAIL"
```

Install the production NGINX vhost and obtain the TLS certificate before accepting credentials. Verify the bootstrap roster behavior against the pinned upstream release and confirm actual administrator status after login; do not assume matching email strings establish the same Authentik subject. Verify authenticated login and WebSocket streaming from a desktop and mobile browser before registering native hosts.

## Native runner installation and acceptance

Install and register one account at a time, starting with `ai-dank` over an interactive SSH session as that unprivileged user (never as root):

```bash
OMNIGENT_SERVER_URL="https://omnigent.dankmushrooms.net"
# First transfer only scripts/install_omnigent_host.sh from the approved revision
# into this account via the operator-authorized SSH connection; verify its SHA-256.
# Do not grant ai-dank read access to the production checkout or its .env.
bash "$HOME/install_omnigent_host.sh" "$OMNIGENT_SERVER_URL"
```

The installer creates a user-owned mode-0700 virtual environment at `~/.local/opt/omnigent-v0.24.0`, enforces mode-0700 on `~/.omnigent` (or `$OMNIGENT_DATA_DIR`), installs the pinned `v0.24.0` tag, and invokes upstream `omnigent login`, `omni host enable --server "$server"`, and `omni host status`. The v0.24.0 CLI requires the named `--server` option rather than a positional URL. If installation and login already succeeded but registration failed on the positional argument, run `~/.local/opt/omnigent-v0.24.0/bin/omni host enable --server https://omnigent.dankmushrooms.net` as the same native user with the same data directory; do not reinstall or repeat login. Manage the per-user service with upstream commands (`omni host status`, `omni host stop`, `omni host enable`, `omni host disable`).

The native installer sets `OMNIGENT_SKIP_WEB_UI=true` for the package build. The Docker control plane already serves the web interface; native workers do not need to compile it. Production acceptance exposed a build failure on Node.js 18.19.1 because upstream v0.24.0 requires Node.js 22.13 or newer for the web build. The upstream build hook explicitly supports skipping it. Retry the same installer as the unprivileged worker after a failed build; do not upgrade system Node.js or delete private state merely to build the unused UI. Individual harnesses may still require newer Node.js at runtime and must be qualified separately. For older copies of the installer, prefix the invocation with `OMNIGENT_SKIP_WEB_UI=true`.

Before registering `ai-edanks` or `ai-rooted`:

Each native runner must have a distinct persistent name per Omnigent operator/workspace. Upstream v0.24.0 `omnigent/stores/host_store.py` rotates the existing host row when a different host ID connects with the same owner and name. Production observed this with both accounts defaulting to `localhost`. The installer sets `host.name` to the Linux account name by default, or accepts a second positional unique name (use explicit machine/account names on additional machines). It preserves the existing host ID and unrelated YAML settings. For existing runners, stop active work, privately back up the effective `config.yaml`, change only `host.name`, then restart the per-user service; rename the currently registered host first to free the old name. Verify both original IDs are online simultaneously and existing sessions still bind correctly. Do not manually edit the server database or reset IDs. Reinstalls reuse the preserved identity; TestN must not reuse production runner credentials or connect to production. Native identity/configuration backup and restore still require separate acceptance; a new installation without its original config generates a new ID.

Confirm `uv` is installed, the systemd user service has the intended PATH (including `~/.local/bin/agy`), and it reconnects after logout and server restart. Enable user lingering only for the approved runner if necessary.

1. Confirm `ai-dank` uses its native Google AI Pro OAuth session (shared allowance pool with the Mac; do not treat as separate quotas) and retains Bubblewrap/AppArmor protections.
2. Verify the Antigravity ACP harness runs `agy acp --stdio --sandbox` with structured per-command approval rather than silently falling back to print mode or unrestricted flags.
3. Run a supervised synthetic read-only check (`wc -l fixture.txt`): confirm the UI displays the exact command, approve once and verify output/exit status, then deny a second request and confirm no execution occurs.
4. Keep unattended shell and edit execution disabled until independent OS-level filesystem and network containment checks pass on a synthetic canary workspace.

## Native worker authentication and repository access

Reproduce authentication independently of the deployment login and the Omnigent server container. Perform onboarding as the authorized operator, one dedicated Linux identity at a time, with no active session interrupted. The names below describe the intended production profiles; the actual subscription identity and entitlement must be verified privately at runtime. No email addresses, credential values, account IDs, live inventory output or private keys belong in Git.

| Linux account | Native authentication to qualify | Repository access |
|---|---|---|
| ai-edanks | Codex and Antigravity, approved personal subscriptions | Independently registered repository credential |
| ai-dank | Codex and Antigravity, approved business subscriptions; OpenCode with separately authorized free provider access | Independently registered repository credential |
| ai-rooted | Codex, Antigravity and Claude Code Team, approved nonprofit identities | Independently registered repository credential |

Provider account ownership, beneficiary, privacy and quota eligibility are distinct from the execution account name. Do not register extra identities to evade quota limits or infer authorization from a login. Do not copy the deployment user's SSH key, .env, provider token caches or general GitHub credentials into a worker.

### GitHub SSH host trust and worker keys

Prepare SSH under the actual worker identity, not the deployment login. The public GitHub host key is not a user credential. Check it against [GitHub's published fingerprints and known-host entries](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints) at provisioning time. Do not use an unverified ssh-keyscan result or disable strict checking. An existing mismatched entry requires investigation; do not overwrite it.

For an approved fresh production host, run as the trusted operator with existing sudo access:

```bash
for ACCOUNT in ai-edanks ai-dank ai-rooted; do
  sudo -H -u "$ACCOUNT" bash -c '
    umask 077
    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    touch "$HOME/.ssh/known_hosts"
    chmod 600 "$HOME/.ssh/known_hosts"
    if ssh-keygen -F github.com -f "$HOME/.ssh/known_hosts" >/dev/null; then
      echo "Existing GitHub host entry; verify it against official fingerprints"
    else
      echo "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl" >> "$HOME/.ssh/known_hosts"
    fi
    KEY="$HOME/.ssh/id_ed25519"
    if [ -e "$KEY" ] || [ -e "$KEY.pub" ]; then
      echo "Existing key found; inspect authorization before reuse"
    else
      ssh-keygen -t ed25519 -f "$KEY" -N "" -C "omnigent-$USER"
    fi
  '
done
```

The example creates an independent, non-passphrase service key only if the default path is absent; protect the private key with owner-only filesystem permissions and use only approved repository-specific grants. If any pre-existing key has another purpose, create a separate named key and configure a dedicated SSH host alias/IdentityFile after review; do not overwrite or broaden the existing key. Check for conflicts and avoid taking another runner's credential.

Retrieve public keys only:

```bash
for ACCOUNT in ai-edanks ai-dank ai-rooted; do
  echo "=== $ACCOUNT ==="
  sudo -H -u "$ACCOUNT" cat "/home/$ACCOUNT/.ssh/id_ed25519.pub"
done
```

On [the RootedOps repository's deploy keys settings](https://github.com/RayzorDuff/RootedOps/settings/keys), register each verified public key separately, using a descriptive worker label. GitHub [deploy keys](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys) grant access to one repository, and their write permission is broad within that repository. Default to read-only for clone/research; enable write only with operator authorization for the specific repository and worker. Enforce protected main/release branches and reviewed topic-branch publication; do not assume a deploy key enforces a topic-branch-only policy. Git author name/email is separate from SSH authentication; configure only approved attribution privately, never hardcode an email in Git. The production operator authorized write access to the three RootedOps worker deploy keys; this is installation-specific approval, not a default for new repositories or TestN. Other repositories need separately scoped credentials. Do not reuse the same deploy key across repositories; prefer a future GitHub App with short-lived installation tokens scoped to approved repositories and explicit contents/PR/issues/checks permissions.

Validate exact read access under the worker account:

```bash
for ACCOUNT in ai-edanks ai-dank ai-rooted; do
  echo "=== $ACCOUNT ==="
  sudo -H -u "$ACCOUNT" \
    env GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    git ls-remote git@github.com:RayzorDuff/RootedOps.git refs/heads/main
done
```

A host-key error is a trust failure; `Permission denied (publickey)` is a user authentication failure; success proves only read access and the returned ref. Do not infer remote push or PR API access from a local commit or ls-remote. Validate write access by separately authorized topic-branch publication from an isolated checkout, and PR creation using an independently authorized GitHub API mechanism. Do not test by pushing main, changing branch protection, or modifying production. Use the web New project Repository mode on the intended runner, canonical SSH remote, approved base branch and unused destination; if the clone failed, inspect the destination and runner error before retrying. Folder mode can reference a separately validated worker-owned checkout; it does not prove per-task isolation. Never point a task at the operational deployment checkout.

### Native provider authentication

Under each intended worker login, set `PATH="$HOME/.local/bin:$PATH"`, confirm the installed version and use the provider's supported interactive sign-in on fresh installation or after an expired login. Check the current CLI help before login; do not log out a running or already authenticated worker.

- Codex: `codex login` (use supported browser/device flow for a headless host, where offered), then `codex login status`. Select subscription authentication, not a separately billed API key.
- Antigravity: `agy login --help`, then the native `agy login` browser flow, `agy login --status`, `agy usage --json`, and `agy models`. Preserve the approved account and sandbox settings; OAuth and separately authorized Gemini API are distinct resources.
- Claude Code: on ai-rooted only, `claude auth login` and the supported browser flow; verify `claude auth status`. Select the intended Team organization/member seat, not metered Console or extra usage. Team allowance preflight remains explicitly unknown in the supported inventory path.
- Omnigent: use the pinned native installer and supported sign-in/host enable steps above. Preserve unique host names and stable identities on same-host recovery; never register recovered TestN native runners with production credentials.

After login, run the read-only worker inventory below, retain private output only as needed, and separately qualify the execution capabilities. Authenticated and installed is not execution-ready; distinguish blocked, unknown and stale quota. These procedures do not create new subscriptions or authorize paid fallback.

### OpenRouter through native OpenCode

Use the existing eligible funded OpenRouter account only after confirming authorization, current zero-cost catalog, rate limits and data policy. A historical qualifying purchase can increase free-model request allowance, but is not proof of remaining daily capacity. Create a dedicated production key with zero-dollar key limit and, where available, a server/provider-side allowlist restricted to verified free models. Do not reuse a paid LibreChat key or copy a Mac credential; shared account limits remain shared regardless of key or host. Do not raise the spending limit or enable fallback to a paid model if the zero-limit pilot fails.

OpenCode's pinned [native integration](https://github.com/omnigent-ai/omnigent/blob/0814a5599d516862ab6e1bfd5e5c09a31f76c559/docs/opencode-native.md) imports the selected account's OpenCode credential store at conversation launch. On the intended native account (initial pilot ai-dank), use an operator-controlled SSH terminal outside Omnigent's recorded conversation:

```bash
export PATH="$HOME/.local/bin:$PATH"
opencode auth login
# Choose OpenRouter and enter the dedicated API key at the protected prompt.
opencode models openrouter
```

Never enter a key into an agent prompt, GitHub comment, shell command argument or recorded Omnigent terminal. Do not paste private credentials into the production .env. Verify the exact zero-price model in the live [OpenRouter catalog](https://openrouter.ai/collections/free-models) and create a new supervised native OpenCode conversation; select that model explicitly (the OpenCode provider/model syntax is distinct from the built-in opencode models). Stop on paid-model selection, authentication or usage-limit failure; no automatic fallback. If the runner does not discover the updated credential, inspect the native setup/credential import and relaunch the new conversation rather than restarting an unrelated active session. OpenCode 2.x's credential storage and per-conversation private data can contain secrets; never export the database or raw auth file into Git/sign-in logs.

For the existing Mac-only credential, the previously configured Keychain service is `rootedops.mac-ai.openrouter-free` under account `mac-ai`. On the **local Mac**, the operator can retrieve it to the clipboard if needed for its approved purpose:

```bash
security find-generic-password -a mac-ai -s rootedops.mac-ai.openrouter-free -w | pbcopy
# Clear the clipboard promptly after the authorized use:
pbcopy < /dev/null
```

This is not a Linux command or permission to reuse the Mac credential on the Linode. Prefer separate production API credentials on the same eligible account.

### Fresh deployment versus recovery

Keep a private operator-controlled registry of approved repository/worker grants, intended provider identities, key labels and expiration, host identity, credential storage location, reauthentication/revocation steps and acceptance results; record no actual secret values in the source repo. Preserve encrypted, access-controlled recovery material only according to an independently reviewed credential backup contract. Do not assume a RootedOps backup already includes all native credentials. On a fresh replacement production host prefer generating new repository keys, registering their public halves, reauthenticating providers and creating replacement scoped API keys; revoke obsolete keys only after confirming the replacement and preserving pending work. On an existing host recovery preserve correct UID/GID, owner-only modes and stable host identity; never blindly restore a provider OAuth cache or private runner config into a different account. TestN remains credential-isolated with its own approved identities and no production reconnection or task replay. Keep working sessions/checkpoints before any credential rotation and re-run read-only inventory, repository access, capability/containment and recovery acceptance before enabling scheduled work. Coordinate the incomplete native recovery mechanism with #210.

## Read-only native worker inventory

From the RootedOps checkout, a trusted production operator with existing permission to assume the dedicated native execution accounts can run:

```bash
sudo -v
python3 scripts/ai_worker_inventory.py
# Narrow the probe to a single account:
python3 scripts/ai_worker_inventory.py --account ai-rooted
```

The utility emits a versioned JSON snapshot to stdout, querying Codex and Antigravity under the three existing execution accounts and Claude Code under `ai-rooted` only. Provider authentication remains under each account; the operator streams the reviewed Python source to the target identity using noninteractive sudo, so no worker needs read access to the production checkout. Do not give workers sudo, grant the server container broad host-execution access, or run the utility as root. A failed operator authorization is reported as a failed probe. The utility also supports an unprivileged runner-local observation interface (`--self`) and an identity-minimized versioned projection (`--routing`). These are the inputs for the separately reviewed Omnigent registry/launcher integration (#195, #216), not a deployed server integration.

The probe uses local native CLI account and quota operations without creating model turns: Codex App Server stdio `account/read` and `account/rateLimits/read`; Antigravity `login --status`, `usage --json`, and `models`; Claude Code `auth status`. It does not log in, log out, purchase credits, consume reset credits, or change configuration. Use the script only with approved subscription identities. The Antigravity plan is not inferred from incomplete quota data; Claude Team's standalone remaining-allowance query is not qualified and remains unknown. Codex ordinary-usage policy, distinct quota groups and reset timestamps are preserved; Antigravity quota fractions are not rounded for decisions. A missing reset is null rather than a fabricated schedule. A quota state is not a capability qualification or dispatch authorization; stale or unknown observations cannot establish readiness.

Output includes private live identity and allowance information. Never commit output, account identifiers, emails, credentials, or raw provider diagnostics to Git. If retained for troubleshooting, use a mode-0600 file outside Git. The registry should use runtime observations and sanitized stable quota-domain keys to prevent double-counting. No billing or fallback activation is implied. This command is a starting diagnostic, not a scheduler, and has no automatic execution or recovery behavior.

### Runner-local routing integration

The operator can validate the self-probe without installing anything or exposing the checkout:

```bash
sudo -v
for ACCOUNT in ai-edanks ai-dank ai-rooted; do
  sudo -n -H -u "$ACCOUNT" -- /usr/bin/python3 - --self --routing < scripts/ai_worker_inventory.py
done
```

The runner invokes the same reviewed source as its own Linux identity and receives a versioned snapshot. No sudo is invoked by the self-probe. `--routing` omits identity email and organization name; the quota-domain key and live quota windows remain private operational data. The operator's ordinary inventory retains live identity for private inspection. The observed exit code and per-record status both matter. Do not copy the production checkout, credentials or environment files to a runner.

For #216, bind each observation to an authenticated, known Omnigent host/account and the reviewed probe revision; the launcher must validate binding, schema, source, freshness and capability qualification independently. Do not accept an arbitrary task's stdout as authoritative telemetry. Use host-scoped observation privileges, not a sudo-enabled server or general remote execution endpoint. Match the model to its quota group, consider the minimum of all applicable windows, partition shared quota domains and reserve admission before dispatch. A reset timestamp is not proof that credits replenished; re-probe. The data deliberately distinguishes allowance from qualification. Keep unknown/stale results out of unattended dispatch; allow an explicitly approved bounded qualification run. Preserve all task checkpoints on rate-limit or context-limit failure; never automatically retry on a paid API or rotate identities to bypass limits.

Claude Team allowance: official [Team plan documentation](https://support.claude.com/en/articles/9266767-what-is-the-team-plan) describes member-specific session and weekly windows; the [status-line interface](https://code.claude.com/docs/en/statusline#rate-limit-usage) documents subscription quota fields for Pro, Max and Ultra, not Team, and only after a model response. The inventory therefore returns `quota_unknown` with reason `team_allowance_query_not_supported`. Do not infer remaining fraction from authentication, seat price, token usage or the Messages API's rate limits. The launcher should capture documented native rate-limit failures (see [StopFailure](https://code.claude.com/docs/en/hooks#stopfailure)) during genuinely requested work; a failure can establish a cooldown, not a remaining percentage. Qualify any future officially supported Team preflight query before adding it. No additional Claude login or paid credits are needed for this increment.

### Production free-worker acceptance (before additional provider installs)

Use the already authenticated native Antigravity Starter profiles as the initial free execution candidates, subject to entitlement and repository policy. In the authenticated UI explicitly select the appropriate dedicated production host and native Antigravity harness, then verify actual account and a fresh quota observation. Use a synthetic isolated workspace first; demonstrate read, scoped edit and test with approvals, denial of unauthorized access, session reconnection and retained result. Do not run against a production checkout or automatically substitute a different identity after an allowance limit. This is supervised acceptance, not unattended dispatch authorization.

The exact deployed upstream revision documents [OpenCode native support](https://github.com/omnigent-ai/omnigent/blob/0814a5599d516862ab6e1bfd5e5c09a31f76c559/docs/opencode-native.md), including the pinned `@opencode/cli@2.0.32` setup and signed-out free models. Pilot on one approved native account only (for example ai-dank), with no active work interrupted. Inspect Node/npm and any existing OpenCode install first; do not overwrite an incompatible installation. If absent, use the native user's own npm prefix, never sudo/npm as root:

```bash
# Run within the approved native account's login shell.
export PATH="$HOME/.local/bin:$PATH"
node --version
npm --version
command -v opencode || true
# Only when the CLI is absent and local prerequisites are satisfied:
npm install -g --prefix "$HOME/.local" @opencode/cli@2.0.32
opencode --version
opencode models
"$HOME/.local/opt/omnigent-v0.24.0/bin/omni" host status
```

Use the UI's native OpenCode harness on that host, explicitly select a currently free signed-out model (check the live catalog and [pricing/data terms](https://opencode.ai/docs/console/models)), and supervise a synthetic fixture-only canary. Do not sign in or configure payment/API credentials for this pilot; do not allow model fallback. Upstream's example is `opencode/big-pickle`, but free pricing is temporary and must be rechecked. If the harness is unavailable, use the pinned CLI's setup diagnostics and confirm host service PATH before any planned idle runner restart; do not bypass version checks. Successful installation or text inference alone does not qualify edit/test containment. OpenCode's native harness requests tool permissions, but documented token snapshot limitations make unattended execution inappropriate pending review.

Next qualify independently authorized free API/model paths from the existing Mac AI registry (#194, #195); check actual deployed harness support, current zero-cost model pricing, provider data policy, quota and credential scope before installing or enabling. Use separate scoped credentials under the intended native worker, not copied operator/Mac credentials; no paid fallback. Prefer a supported pinned native harness or an upstream-compatible restricted runner mechanism. Dell connectivity remains #196; its context-limit handling remains #192, separate from provider allowance. No need to wait for the Dell before the existing Starter workers are qualified.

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

For first-install rollback, stop both new services using the same `DC` array, disable only the new NGINX site and reload after `sudo nginx -t`; disable any newly registered runner services. Preserve both volumes and the stopped containers for recovery inventory. Do not remove existing services or use `down -v`. If this leaves an installed but stopped optional group, reconcile the nightly backup behavior before the next scheduled backup. For subsequent upgrades, use the prior reviewed digest only when schema compatibility is established. Rollback never removes volumes (`omnigent_pgdata`, `omnigent_data`):

```bash
cd "$HOME/RootedOps"
"${DC[@]}" --profile omnigent stop omnigent
# Restore the previously approved image digest in the private .env.
python3 scripts/check_omnigent_config.py --env-file .env
"${DC[@]}" --profile omnigent up -d --no-deps omnigent
"${DC[@]}" --profile omnigent ps omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
```

If an upstream schema migration already ran, do not point an older server image at the migrated database without explicit backward-compatibility evidence. Stop both containers and restore the matching database and `/data` snapshot onto a separate recovery target before replacing production state.

## Current acceptance boundary

Prior native acceptance demonstrated authenticated AGY 1.5.25 ACP session exchange and explicit one-time approval of `wc -l fixture.txt` on `ai-dank`. Production server deployment, browser/mobile OIDC verification, native host service reconnect, filesystem/network containment, Dell Ollama inference checks, and end-to-end Omnigent backup/restore acceptance remain explicit operator acceptance steps on the target hosts.

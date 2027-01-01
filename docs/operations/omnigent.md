# Omnigent operations

This guide covers upstream Omnigent and the RootedOps [AgentWorks](../engineering/specifications/agentworks.md) infrastructure around it. "Omnigent" alone means the upstream software.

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

The supported way to run this sequence is [Repeatable rollout](#repeatable-rollout); the commands below show what it does.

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

## Native provider sign-in and fresh hosts

Sign in one dedicated Linux account at a time, under that account, with `PATH="$HOME/.local/bin:$PATH"`, and never log out a session that is running. Repository access comes from the [GitHub App broker](omnigent-github-app.md), not from copied keys or tokens.

- Codex: `codex login`, then `codex login status`. Choose the subscription, not a billed API key.
- Antigravity: `agy login`, then `agy login --status` and `agy models`.
- Claude Code: `claude auth login`, then `claude auth status`. Choose the intended Team seat, not metered Console or extra usage.
- A provider API key is entered only at the provider tool's own protected prompt, in a terminal outside Omnigent's recorded conversations; never in a prompt, comment, command argument or `.env`.

Signed in is not execution-ready: run the inventory below and qualify capabilities separately. Sign-in never authorizes paid fallback.

On a replacement host, sign in again and create new scoped keys rather than restoring provider token caches, then revoke the old ones once the replacement is confirmed. Never restore a sign-in into a different account. A recovered test host gets its own identities and is never connected with production credentials.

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

### Dry-run worker recommendation

`scripts/ai_worker_routing.py` recommends a worker for a task from bound inventory observations and the reviewed [worker routing policy](../ai/worker-routing-policy.json). It never launches a session, provisions a workspace or calls the Omnigent server; every result reports `"dispatch": {"authorized": false}`. Rationale and contract: [Omnigent worker routing decision](../engineering/decisions/omnigent-worker-routing.md).

Collect one bound observation per runner. `observe` runs the reviewed probe as the worker itself (no sudo) and binds the result to that runner's Omnigent host identity and the probe source digest. Transfer only `scripts/ai_worker_routing.py` and `scripts/ai_worker_inventory.py` from the approved revision into a worker-owned directory (verify both SHA-256 values, as for the host installer). Run it with the Omnigent runtime Python, which provides YAML parsing. Keep outputs private (mode 0600, outside Git):

```bash
# Within each approved native account's login shell:
umask 077
"$HOME/.local/opt/omnigent-v0.24.0/bin/python" "$HOME/rootedops-routing/ai_worker_routing.py" observe \
  > "$HOME/rootedops-routing/observation.json"
```

Retrieve each observation yourself over your own authenticated connection to that account (noninteractive sudo or SSH as the account). Do not accept a file a worker pushed or an arbitrary task's output. Do not grant workers access to the production checkout. The host ID and probe digest inside an observation are self-reported consistency checks; they are not proof of origin. Declare the account you retrieved each file from with `--attested-observation ACCOUNT=FILE`. An observation passed with `--observation` is treated as self-reported and cannot make a worker eligible.

Pin each runner's Omnigent host ID in a private mode-0600 JSON file (`{"ai-rooted": "<32-hex host_id>"}`), then validate and recommend:

```bash
HOSTS="$HOME/.config/rootedops/omnigent-hosts.json"
python3 scripts/ai_worker_routing.py ingest --hosts-file "$HOSTS" \
  --attested-observation "ai-edanks=$OBS_DIR/ai-edanks.json" \
  --attested-observation "ai-dank=$OBS_DIR/ai-dank.json" \
  --attested-observation "ai-rooted=$OBS_DIR/ai-rooted.json"
python3 scripts/ai_worker_routing.py recommend --hosts-file "$HOSTS" \
  --attested-observation "ai-rooted=$OBS_DIR/ai-rooted.json" --request task.json
```

A request names `task_id`, `beneficiary` (the organization the work serves), `capabilities`, `complexity` (`trivial`, `routine`, `complex`, `critical`), `urgency` (`low`, `normal`, `high`), `supervision`, `expected_minutes`, `context_tokens`, `data_classification` (`public`, `internal` (default) or `confidential`) and optionally `repository`, `base_ref`, `preferred_sponsor` and `allow_bounded_probe`. Pass a JSON list to evaluate a batch: each selection reserves its estimated allowance from the shared pool before the next task is evaluated. Supply `--failures` with events from `classify-failure` (structured native codes only), `--local-health` for local inference capacity and, if needed, `--premium-reserve` to override the policy's premium reserve for this run.

Read the result as follows:

- `recommendation.omnigent_session` drafts the fields of the existing Omnigent `POST /v1/sessions` request (`host_id`, `harness_override`, `model_override`, `git`, `labels`). `workspace` stays null until #212 provisioning supplies the host-local repository path. Omnigent creates the worktree from `git`. This draft is informational. Omnigent refuses `harness_override` for native wrapper agents, so launch requests are built by the orchestration adapter below, which binds the harness's wrapper `agent_id` instead.
- `rejected` lists every reason for every excluded worker, for example `allowance_unknown`, `observation_provenance_insufficient`, `observation_stale`, `unqualified`, `repository_not_authorized`, `data_classification_not_permitted`, `beneficiary_not_entitled`, `quota_domain_scheme_mixed`, `premium_reserve_protected` or `context_limit_observed`.
- `recommendation.provisional_inputs` names the policy ratings (context window, strength, speed, consumption estimate) the choice relied on that have not yet been empirically validated. Treat them as estimates.
- `sponsorship` reports the sponsor associated with the beneficiary. Sponsorship is metadata only: it does not filter eligibility and carries zero weight until the sponsorship routing policy is accepted.
- `no_eligible_worker` is a normal outcome. Do not respond by loosening the policy, rotating identities or enabling paid fallback.

Unknown allowance (including Claude Team until #281) is never treated as unlimited. Where no allowance telemetry exists, the only exception is a bounded supervised probe that the operator has approved in the policy (`bounded_probe`) and the request explicitly requests. Its result is `recommended_bounded_probe`, its allowance is still reported as unknown, and it must stay within the approved minutes and context. A context-limit failure narrows the model's usable context and does not mark the subscription exhausted; a subscription-exhaustion failure blocks every worker on that quota pool until a newer probe shows allowance. Update `accepted_probe_sha256` in the policy whenever the reviewed probe changes, and back native acceptance claims with the capability registry.

#### Private quota-domain key

The quota-domain identifier links observations of the same allowance across hosts. Without a key it is an unkeyed digest of an account identifier, which a guesser can test. To replace it with a keyed identifier, coordinate the change across every worker account at once:

1. Generate one key privately, for example `openssl rand -hex 32`. Do not commit it or place it in a task workspace.
2. As each worker account, install the same key at `~/.config/rootedops/quota-domain.key`, owned by that account with mode 0600. Do not symlink it.
3. Run the inventory once on any worker to read its `quota_domain_scheme` (`hmac-sha256:<key id>`). Add that value to `accepted_quota_domain_schemes` in the policy, keeping `sha256-unkeyed` for now.
4. Re-probe every host. Until all observations of a provider use the same scheme, its workers report `quota_domain_scheme_mixed`; this is expected and prevents counting one allowance twice.
5. After every host reports the keyed scheme, remove `sha256-unkeyed` and the earlier probe digest from the policy.

A key file with unsafe ownership or permissions disables the identifier instead of falling back to the unkeyed form. Keep the key with the operator's private worker configuration backups.

### Durable task orchestration and handoff

To start from a GitHub issue and carry it through acceptance and cleanup, follow [issue-bound work](omnigent-issue-lifecycle.md).

`scripts/ai_worker_orchestration.py` keeps a task record that outlives any one Omnigent conversation, worker or harness. It reserves shared quota durably, provisions each attempt's workspace as the worker account, verifies the effective model before releasing the task prompt and prepares handoffs to replacement workers. Session dispatch is disabled: no command launches a session, sends a prompt, changes permissions or calls a provider. Rationale and contracts: [Omnigent task orchestration](../engineering/decisions/omnigent-task-orchestration.md).

State is a private SQLite database, by default `~/.local/state/rootedops/orchestration.sqlite3` (directory 0700, file 0600; override with `--db` or `ROOTEDOPS_ORCHESTRATION_DB`). Keep it outside Git and outside worker accounts. Workers report through the operator's orchestration account and never write to it directly. Every command prints JSON. A refusal exits with status 3 and prints a machine-readable `error` code on standard error. Pass `--now` to reproduce an evaluation. Commands that need allowance (`recommend`, `reserve`, `prepare-handoff`, `authorize-handoff`) take the same `--policy`, `--hosts-file` and `--attested-observation ACCOUNT=FILE` inputs as the dry-run recommender.

```bash
O="python3 scripts/ai_worker_orchestration.py"
$O classify task.json                   # deterministic requirements and priority; changes nothing
$O submit task.json --classify          # idempotent; a repeat returns the same task
$O queue                                # open tasks by priority, deadline, age
$O recommend TASK --hosts-file "$HOSTS" --attested-observation ai-rooted=obs/ai-rooted.json
$O reserve TASK --worker ai-rooted/codex-native/default --hosts-file "$HOSTS" \
   --attested-observation ai-rooted=obs/ai-rooted.json
$O approve TASK --approval "https://github.com/RayzorDuff/RootedOps/issues/216#issuecomment-..."
$O provision TASK                       # clone/worktree as the worker; records the receipt
$O prepare-dispatch TASK --discover --token-file "$OMNIGENT_TOKEN"   # validated request; nothing is sent
$O observe TASK --discover --token-file "$OMNIGENT_TOKEN"            # record the labelled session
$O verify-model TASK --discover --token-file "$OMNIGENT_TOKEN"       # effective model before any prompt
$O release-prompt TASK                  # the exact task prompt, once; nothing is sent
$O status TASK
$O history TASK
```

A task submission names `objectives`, `acceptance_criteria`, the routing request fields (`capabilities`, `complexity`, `expected_minutes`, `context_tokens`, `beneficiary`, `data_classification`), `priority` and an optional `deadline`. Repository tasks also give `repository`, `issue`, the exact 40-character `source_revision` and `task_branch`. An optional `idempotency_key` reuses one task across resubmissions. Reusing a key with different content is refused.

Reserve only the worker that was recommended, or one you choose deliberately. `reserve` re-checks that worker inside the write transaction against every other active reservation. If another task already holds the remaining allowance of a shared pool, it refuses with `reservation_conflict` and reserves nothing else: there is no fallback. A reservation lapses after 15 minutes without approval and never outlives the freshness of the observation behind it. `approve` refuses with `reservation_observation_stale` once that observation is stale; observe again and reserve again. Use `release TASK` to give allowance back. Before dispatch it also retires the planned attempt and returns the task to `recommended` (or `awaiting_handoff` if an earlier session ran); this is the way out after an approval hold lapses. A worker with unknown allowance (for example Claude Team until #281) can be reserved only as an explicitly authorized bounded manual execution, which is supervised, lasts at most 60 minutes and is limited to one per worker. Its allowance stays reported as unknown:

```bash
$O reserve TASK --worker ai-dank/opencode-native/opencode-big-pickle \
   --bounded-manual-approval "ISSUE-COMMENT-URL" --bounded-manual-minutes 30 ...
```

While work runs, record what workers report:

- `prepare-dispatch` needs discovered capabilities no older than 15 minutes (`discovered_at`) and the exact model identifier. Pin `model` in the routing policy for workers that currently rely on a harness default, such as the codex workers. `--feature auto-mode` requests Antigravity Auto mode, which needs the host prerequisite below.
- `record-session TASK session.json` records an Omnigent session snapshot (synthetic until dispatch is enabled). A pending approval moves the task to `approval_blocked`. A failed session is classified from its structured `last_task_error.code`. An offline host that can resume pauses the task; an unreachable one leads to handoff.
- `record-checkpoint TASK checkpoint.json [--verify-remote REMOTE]` records completed items, test results, outstanding work, known failures, dependencies and satisfied criteria with a #212 checkpoint receipt. The checkpoint is verified only when the remote branch resolves to the commit and the workspace reports no dirty, untracked, stashed or unpublished state. `--verify-remote` adds an independent read-only `git ls-remote`.
- `record-failure TASK event.json` records a structured failure. Native codes (`usage_limit_reached`, `authentication_failed`, `context_length_exceeded` and others) are classified as in Phase 1. `worker_disconnected`, `wrong_harness_selected` and `publication_failed` are orchestration codes. Set `"external_effects": "uncertain"` when the worker may have pushed, commented, mailed or paid without confirmation.
- `record-effect TASK effect.json` declares an external effect (`kind`, `idempotency_key`) before performing it. `resolve-effect TASK EFFECT --outcome confirmed|applied|not_applied` closes it. An effect still open when its attempt ends becomes uncertain.
- `set-state TASK paused|running|submitted`, `complete TASK` and `cancel TASK` cover the remaining transitions. `complete` requires every acceptance criterion satisfied, no unresolved effect and, for repository tasks, a verified checkpoint with no newer unverified one.

To move a task to another worker, prepare a handoff and authorize it:

```bash
$O prepare-handoff TASK --reason quota_exhausted --hosts-file "$HOSTS" --attested-observation ...
$O authorize-handoff TASK HANDOFF_ID --worker ai-dank/antigravity-native/gemini-4-hydrogen-high \
   --hosts-file "$HOSTS" --attested-observation ...
```

Reasons are `quota_exhausted`, `auth_failed`, `context_exhausted`, `wrong_harness`, `wrong_model`, `worker_disconnected`, `session_ended` and `operator_request`. A handoff cannot start while the previous session is live (`session_active`): first record its end with `record-session` (closed or failed) or `record-failure`. The handoff transfers the task, not the conversation. The replacement starts a new session in a new workspace from the published checkpoint. The previous worktree is never assumed to be reachable. The same checks run inside `reserve` for every task an earlier session worked on, whichever path leads there: `authorize-handoff`, or `recommend` followed by `reserve` from `quota_blocked` or `checkpointed`. A refusal is `handoff_blocked` or `replacement_excluded`. The blockers are:

- `checkpoint_unverified`: publish the work and record a verified receipt.
- `unpublished_state_unknown`: no checkpoint receipt was verified (`verified_at`) after the previous attempt ended. Obtain a #212 inventory of that workspace, for example after a disconnection, and record it with `record-checkpoint`.
- `checkpoint_workspace_mismatch`: the receipt describes a different workspace from the previous attempt's #212 workspace. A clean checkout elsewhere does not prove that the previous worktree held nothing unpublished.
- `effects_unresolved`: establish from the provider or remote whether each effect happened, then `resolve-effect`. Nothing is replayed automatically.
- `replacement_excluded`: the previous worker is always excluded, `wrong_harness` excludes that harness and `auth_failed` excludes that provider on that host. Never rotate to another identity of the same account.

After a restart, run `reconcile --discover --token-file "$OMNIGENT_TOKEN"`. The client pages the complete session list and reads each RootedOps-labelled session (Omnigent has no label filter). If any page fails, reconciliation runs without a listing rather than on a partial one, so a missing session is never taken as proof that nothing was dispatched. A saved listing (`--sessions listing.json`) is still accepted. Reconciliation expires lapsed reservations and applies observed session status. It never relaunches. A dispatch that was prepared but not confirmed becomes `dispatch_uncertain` after five minutes and needs `resolve-dispatch TASK --outcome not_dispatched|dispatched --evidence "..."`. Two sessions with one dispatch key, missing session status and uncertain effects are listed under `operator_required`.

#### Moving work to another session or host

Omnigent 0.24.0 can file a session into a project, rename, label, archive, switch its agent and bind another runner. It has no operation that moves an existing session to another host or workspace. Its fork operation (`POST /v1/sessions/{id}/fork`) does accept a host and workspaces and copies the history, which carries private conversation content into the other account; RootedOps does not call it. Project filing is organizational and grants nothing.

To reassign issue work, keep the task and replace the attempt: record a verified checkpoint, `prepare-handoff`, `authorize-handoff`, then provision. The replacement continues each repository from its published task branch in a new workspace, and the previous one is retained. Conversation history does not travel.

#### Holding work for maintenance

`hold --reason "..."` stops new reservations, approvals, workspace provisioning, launch preparation and prompt releases. It does not stop, message or change a running session. `drain-status` lists the active attempts, their accounts and sessions, and which have no verified checkpoint yet (`unpreserved`). Preserve or finish those before stopping a worker host; `resume-work` lifts the hold. The hold covers only work started through this store: sessions opened directly in Omnigent are not listed, so also check the web UI.

Cancelling a task does not stop its session. A cancelled task whose session may have launched stays in `drain-status` as `cancelled_unconfirmed` until `reconcile` sees every matching session closed, failed or missing, or you stop it and run `confirm-stopped TASK --evidence "..."`.

#### Recovering an interrupted task

When a worker stops mid-task, for example on allowance exhaustion, its unpublished work exists only in its workspace. `scripts/ai_task_recovery.py` turns that workspace into a verified checkpoint and prepares the handoff, using the same store. Run it as the worker account that owns the workspace. It refuses to read another account's workspace (`cross_account_refused`).

```bash
R="python3 scripts/ai_task_recovery.py --db $HOME/.local/state/rootedops/orchestration.sqlite3"
$R inspect "$WORKSPACE" --base-sha "$SOURCE_REVISION"
$R plan TASK --session session.json
$R recover TASK --session session.json --failure failure.json --authorization authorization.json \
   --effects effects.json --policy docs/ai/worker-routing-policy.json --state routing-state.json
```

`inspect` and `plan` write nothing. `session.json` is the native session observation, for example `{"status": "quota_exhausted", "active_turn": false}`. `failure.json` is the structured failure that ended the attempt (`{"code": "usage_limit_reached"}`). A rate limit does not end an attempt, so recovery waits (`attempt_active`). `recover` proceeds only when all of the following hold:

- The workspace is the attempt's recorded workspace, a checkout of the task repository on the task branch, and descends from the source revision.
- The session is ended or idle. When the session state is unknown, an operator authorization must include `attest_quiescent`.
- No process of the account holds the workspace, no file changed within `--min-idle-seconds`, and two inventories taken `--settle-seconds` apart agree.
- There is no stash and no unfinished merge or rebase. Export or resolve those by hand.

It then preserves everything without touching the worktree or its index. It writes a restricted directory under `~/.local/state/rootedops/recovery/TASK/` (patches, an untracked-file archive, the inventory and `SHA256SUMS`) and creates a local snapshot commit under `refs/rootedops/recovery/`. It fast-forwards the task branch to that commit, never forcing it, and refuses a diverged remote (`remote_diverged`). It verifies the push with `git ls-remote` and records the checkpoint receipt. Committed-but-unpublished, staged, unstaged and untracked work are all included. Files that look sensitive, by name or content pattern, are kept only in the restricted directory. Until an authorization with `exclude_sensitive` acknowledges them, the checkpoint stays unverified. Effects listed in `effects.json` are recorded as uncertain and block the handoff until `resolve-effect`.

Finally it prepares the handoff. This task's earlier quota failures are fed into routing, so exhausted workers stay rejected, and free and local workers rank first, with metered workers never chosen. It writes `continuation.json` and `continuation.md` for the replacement. With `--replacement WORKER`, it reserves the replacement, and through the API with a provisioner, it approves and provisions the replacement at the exact recovered commit. These steps need `handoff` and `provision` in the authorization. The previous native conversation is never modified. The receipt records its session ID and the attempt chain.

The authorization is an operator-issued JSON document scoped to one task and worker account:

```json
{"kind": "rootedops.recovery_authorization", "authorization_id": "auth-2026-12-19-1", "operator": "operator-name",
 "approval_ref": "issue-216#comment", "task_id": "TASK", "linux_account": "ai-rooted",
 "actions": ["publish", "handoff"], "expires_at": "2026-12-20T00:00:00Z"}
```

One recovery per task runs at a time (`recovery_in_progress`). Repeating a request for the same attempt and workspace state returns the earlier receipt. A failed recovery can be retried.

#### Recovering a manually launched task

A task started by hand in Omnigent has no task record, so `ai_task_recovery.py` cannot adopt it. Use `scripts/ai_manual_task_recovery.py` instead. It reuses the same inventory, quiescence, authorization and publication code, and carries a machine-readable receipt between separately authorized stages:

| Stage | Account | Writes |
| --- | --- | --- |
| `inspect`, `plan` | source | nothing |
| `checkpoint --apply` | source | restricted directory (0700) with receipt, snapshot patch, sanitized artifacts and `SHA256SUMS`; a local commit under `refs/rootedops/manual-recovery/` |
| `publish --apply` | source | the new `recovery/...` branch on `origin` (fast-forward only); continuation handoff |
| `provision --apply` | destination | a new clone or a resumed matching one, on a new continuation branch |
| `status` | either | nothing |

Without `--apply`, each mutating stage prints what it would do. The source workspace's files, index and branches are never modified, and the source conversation is left as it is. Run the first three stages in the **source account's own login shell**, from a reviewed RootedOps checkout. Another account, including the operator's, cannot read a private worker home, and the utility does not try (`source_not_accessible`).

```bash
# Source account (for example ai-dank):
M="python3 scripts/ai_manual_task_recovery.py"
WS="$HOME/RootedOps-216"                         # absolute after shell expansion
BR=recovery/216-agy-20261219T195137Z               # new branch, written out in full
$M inspect --workspace "$WS"
$M plan --workspace "$WS" --task-id issue-216 --harness antigravity-native --session-id SESSION_ID_VALUE \
  --session-status idle --recovery-branch "$BR" --include-untracked tests/fixtures/omnigent_seeding_probe.py \
  --objective "Complete F1-F3" --remaining "Run focused tests and make validate"
$M checkpoint ...same arguments... --apply            # prints receipt_path
$M publish --receipt RECEIPT_PATH --authorization AUTH_FILE --apply
```

Replace `SESSION_ID_VALUE`, `RECEIPT_PATH` and `AUTH_FILE` with real values. The utility rejects text that still looks like a placeholder before it writes anything. That includes `<...>`, `{...}`, `$NAME`, quoted or whitespace-containing values, `...` and all-capitals words such as `STAMP` or `WORKSPACE`. Paths must be absolute: nothing depends on the current directory, so a failed `cd` cannot redirect the work.

`checkpoint` refuses in these cases:

- the workspace has an unfinished merge, rebase or cherry-pick, or a stash (resolve these by hand);
- the session is not ended or idle and no `attest_quiescent` authorization is given;
- a process of the account holds the workspace, or two inventories `--settle-seconds` apart disagree;
- an untracked file is neither `--include-untracked` nor `--leave-untracked`.

A committed but unpublished merge is preserved like any other commit. A sensitive-looking file is never included. A changed tracked file that looks sensitive must be named with `--leave-tracked`, and the commit then keeps its committed version.

`--artifact /abs/file` copies one explicitly selected session-local text file, such as a review report, into the restricted directory. It strips control codes and redacts e-mail addresses. It refuses secrets, links, files over 1 MiB, credential and key directories, authentication stores and session databases. Native session directories are never copied whole. The snapshot commit uses the recovery identity `RootedOps Recovery <account@localhost>`, so no Git identity needs to be configured in the source account.

The authorization is the same document as for task recovery, with `publish`, `provision` and optionally `attest_quiescent`, scoped to the task and the **source** account. For provisioning it also names the destination: `"destination_account": "ai-rooted"`. If a repository-local Git identity is wanted, it names that too: `"local_git_identity": "Name <email>"`.

The operator transfers only the receipt file, and optionally the sanitized artifacts, to the destination account. Then, in the destination account's login shell:

```bash
M="python3 scripts/ai_manual_task_recovery.py"
R="$HOME/recovery"                                 # receipt, authorization and artifacts copied here
$M provision --receipt "$R/receipt.json" \
  --destination "$HOME/omnigent-workspaces/worktrees/issue-216-recovery" \
  --branch continuation/216-agy-recovery --authorization "$R/auth.json" \
  --git-identity "RootedOps Claude Worker <ai-rooted@localhost>" --artifacts-dir "$R/artifacts" --apply
$M status --receipt "$R/receipt.json" --verify-remote
```

`provision` refuses, before it changes anything, when:

- the receipt was edited;
- the authorization does not name this account (`unauthorized_account_transition`);
- the recovery branch is missing on the remote or no longer points at the published revision;
- no Git author identity would be available;
- the destination belongs to another repository, is dirty, is a non-empty non-repository directory, or has the continuation branch at a revision that does not contain the checkpoint.

It never deletes a destination. If an earlier attempt cloned but did not finish (for example the fetch failed), rerun the same command: a matching, clean clone is resumed. A receipt provisions one destination. Repeating any stage with the same inputs returns the earlier result. The continuation handoff (`continuation.md`) records objectives, provenance, remaining work, files left in the source and uncertain external effects. The destination writes it next to its receipt copy. Start the continuation session in the destination workspace from a pinned agent, and verify it with `check-session`.

The receipt records what a later orchestration task would need to adopt the recovered work: the repository, the recovery branch, the verified commit, the source session and the destination. Adopting it into the orchestration store is not implemented yet. Acceptance evidence is in [Omnigent manual task recovery](../engineering/acceptance/omnigent-manual-task-recovery.md).

#### Workspace provisioning

`provision TASK` sends the attempt's workspace request to the worker account and records the receipt it returns. With `--transport sudo` the orchestration account runs `ai_workspace_cleanup.py provision-task` as the worker through a sudo rule the operator has authorized; the script travels on standard input, so the worker needs no RootedOps checkout. `--transport local` is for an account that is itself the worker. No sudo rule is created by RootedOps. Run as the worker, provisioning:

1. Verifies the request digest, then confirms the Linux account and the runner's Omnigent host name (`host.name` in `~/.omnigent/config.yaml`; no other key is read).
2. Clones the repository into `~/omnigent-workspaces/repos/` if this worker has no base clone, or fetches the existing one. Nobody needs to clone RootedOps into a worker's home by hand.
3. Starts a new worktree at the exact requested commit, which must be published on `origin`. On handoff it resumes the task branch only if `origin` still points at the verified checkpoint (`handoff_branch_moved` otherwise). A new task branch that already exists on `origin` is refused.
4. Verifies read access (the fetch) and, for write tasks, push permission with `git push --dry-run`, which sends nothing.
5. Registers the worktree and returns a receipt with the start commit, clean-state counts and the provisioner's content digest.

Provisioning for one account is serialized by a lock, so concurrent tasks share one base clone safely. Nothing is reset, overwritten or removed; a conflicting path or branch is refused. Tasks without a repository get an isolated 0700 scratch directory under `~/omnigent-workspaces/scratch/`. Every launch needs a receipt. The logical project ID is derived from the repository, so it is the same on every worker. A refusal is recorded in the task history (`workspace_provision_failed`) and the task stays in `provisioning` to retry or release. To provision by hand instead, emit the request with `workspace-request TASK`, run `ai_workspace_cleanup.py provision-task --request FILE` as the worker and record the receipt with `record-workspace TASK receipt.json`.

#### Omnigent discovery

`scripts/ai_worker_omnigent_client.py` reads the deployed server so that capability files and session listings are no longer assembled by hand:

```bash
C="python3 scripts/ai_worker_omnigent_client.py --token-file $OMNIGENT_TOKEN"
python3 scripts/ai_worker_omnigent_client.py version      # unauthenticated /api/version
$C discover                                                # hosts, runners, agents, models, projects, sessions
$C capabilities --host-id HOST_ID                          # adapter capabilities for one host
$C sessions                                                # complete RootedOps-labelled listing
```

Omnigent 0.24.0 has no read-only credential scope. The client therefore issues only `GET` requests to a fixed allowlist of endpoints. Its credential is an access token issued to this client through Omnigent's device authorization grant, approved by the operator in the browser and stored in a private 0600 file. Enabling the device grant is a server configuration change for the operator. The client refuses to read Omnigent's own token stores under `~/.omnigent`. Omnigent does not report a host's Linux account, so the account comes from the routing policy and discovery only verifies the pinned host ID and name.

#### Model selection before the first turn

The launch request pins `model_override` and carries no prompt. The session starts idle on the pinned model. The task prompt is released only after `verify-model` confirms the effective model, and `release-prompt` releases it once per attempt (`prompt_already_released` afterwards). No prompt is ever spent to initialize model selection. How the model is verified depends on the harness:

| Harness | Verification | Before the task prompt |
|---|---|---|
| codex-native, claude-native | Host model catalog | Model must be in the discovered catalog |
| opencode-native | Per-session catalog after launch | Model must be `provider/model`; OpenCode silently drops an unprefixed ID and runs its own default, which may be paid |
| antigravity-native | Reported after a turn | Launch needs `--accept-first-turn-model-check`; run `verify-model` after the first task turn |

The effective context limit comes from the routing policy (`context_window`), not from Omnigent's pre-turn estimate. Intended host, account, harness, provider, model and context limit are recorded on the attempt before launch. A mismatch is a `model_mismatch` failure: the attempt ends, the conversation and workspace are kept, and the task waits for an explicit handoff (reason `wrong_model`). There is no fallback to another provider or a paid model. After a quota failure, reassign the task with `prepare-handoff` and `authorize-handoff`; the earlier conversation is neither deleted nor needed.

#### Web task submission

The operator works in Omnigent's web UI with an orchestration agent in the project. Each workflow step is one of the commands above, run through that agent's terminal on the orchestration host:

1. Submit: describe the task in the project; the agent writes the submission and runs `classify`, then `submit`.
2. Classify: missing capabilities, complexity, duration, context and priority are inferred by fixed rules and listed; explicit fields win. Unattended supervision is refused.
3. Recommend: `recommend` ranks eligible workers with reasons for every rejection.
4. Approve or override: the operator approves the recommendation or names another eligible worker; `reserve` re-checks it within policy and `approve` records the approval reference.
5. Provision: `provision` prepares the workspace on the selected worker.
6. Launch: `prepare-dispatch --discover` builds the verified request for the pinned host and model. Sending it remains a supervised operator step in this increment (see the acceptance procedure).
7. Monitor, checkpoint and reassign: `observe`, `verify-model`, `record-checkpoint`, `record-failure`, `prepare-handoff` and `authorize-handoff`.

Until supervised dispatch is enabled, launch step 6 from the browser with a pinned agent. Choose the pinned agent and the reserved host in New Chat, and open the workspace path from the provisioning receipt. Do not type anything into the session yet. Then confirm the session before releasing the prompt:

```bash
python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN" discover > discovery.json
python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN" session --session-id "$SESSION" > session.json
python3 scripts/ai_omnigent_agents.py check-session --dir "$AGENT_DIR" --hosts-file "$HOSTS" \
  --session session.json --discovery discovery.json
python3 scripts/ai_worker_orchestration.py record-session TASK ...   # then verify-model and release-prompt
```

`check-session` exits 0 only when the host is the pinned host (from the private `--hosts-file`) of an account the agent was registered for, the model is the pinned model, and no turn has run. If the browser remembered another model for that harness, the session reports `session_model_override_differs`: close it and start again with the pinned model. The operator runs this check; the browser does not enforce it (see [Supervised session check](#supervised-session-check)).

Remaining blocker for a launch made entirely in the browser: Omnigent 0.24.0 cannot issue a token scoped to session creation, and cross-account `provision` needs the pending operator sudo rule. Until both are resolved, the worktree is provisioned by command and the session is opened with the provisioned path.

Interrupted tasks use the same session. `ai_task_recovery.py inspect` and `plan` show the recovery eligibility. The operator approves preservation by issuing the authorization document, and `recover` creates the checkpoint and prepares the handoff with a free-first replacement recommendation. The replacement session is then opened from a pinned agent on the recommended host, at the recovered commit, and verified with `check-session`. The original conversation is left untouched. The task, not the native session, moves to the new worker.

#### Shared Dell resource

The native benchmark and the qualification campaign also share one host-wide lock, `/var/tmp/rootedops-dell-ollama.lock`. The pinned `ro-opencode-dell-local` agent still names `gpt-oss-mac-ai:32k`, which was not installed on 2026-12-23; it cannot run until its pin is changed to a qualified installed model.

The Dell is one inference resource shared by every account that reaches it (`shared_resources` in the routing policy). Reservations from all accounts count against one pool of `max_concurrent_sessions`. Its capability qualifications are reviewed policy, not inferred from health: the initial coding qualification failed, so it is never eligible for coding work automatically. `scripts/ai_dell_availability_probe.py --url "$ROOTEDOPS_DELL_OLLAMA_URL" --routing-state` lists available and loaded models over the private network (it calls no inference endpoint) and produces the `local_health` input for `--local-health`. Performance benchmarking and the coding qualification suite are in [Dell inference qualification](dell-inference-qualification.md).

### Antigravity Auto mode prerequisite

Antigravity's Auto mode starts a sandbox that needs unprivileged user namespaces. Ubuntu 24.04 restricts them through AppArmor (`kernel.apparmor_restrict_unprivileged_userns = 1`), so Auto mode fails unless a profile grants `userns` to the Antigravity binary. Omnigent does not expose Auto mode as a permission mode: its antigravity-native modes are `default` and `skip`, and RootedOps never requests `skip`. The orchestration adapter treats Auto mode as a host feature that stays refused (`host_prerequisite_unqualified`) until the operator records `apparmor-userns-antigravity: qualified` for that host.

Do not disable the restriction system-wide, edit the shipped `unprivileged_userns` or `bwrap-userns-restrict` profiles, or change production runners as part of development. A qualifying configuration is narrow and application-specific:

- The binary is installed at a root-owned, version-pinned path that worker accounts cannot write, for example `/opt/antigravity/<version>/agy`, with its SHA-256 recorded. Currently `agy` is installed in each worker's own `~/.local/bin`. A profile attached to a path the worker can write would let that account place any program there and obtain user namespaces, so it does not qualify.
- One AppArmor profile, attached to that exact path, grants `userns,`. Prefer a confined profile that also lists the file and network access Antigravity needs over `flags=(unconfined)`. The unconfined form is simpler but drops AppArmor mediation for the process.
- The worker's `agy` resolves to the pinned binary, and other programs in the worker account still fail to create user namespaces.

Qualify it on an evaluation host first, then on each production host under a reviewed change:

1. Record the kernel setting, the profile text and digest, `aa-status` showing it in enforce mode, and the binary path, owner, mode and digest.
2. Show that an unrelated binary run by the worker account (for example `unshare -U true`) is still denied, and that Auto mode starts under the profile.
3. Run a supervised Auto-mode canary in a synthetic workspace. Confirm that writes outside the workspace and access to other accounts' homes are denied.
4. Record the evidence in the capability registry. Only then record the prerequisite as qualified for that host.

Repeat the qualification after every Antigravity update, because the digest and path change. Qualifying the prerequisite does not qualify unattended execution, which still needs the containment review.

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

## Workspace inventory, provisioning, and guarded cleanup

`scripts/ai_workspace_cleanup.py` provides deterministic, provider-independent workspace lifecycle management without LLM inference. Default operation is strictly read-only, unattended deletion is disabled (`auto_delete_enabled: false`), and age alone never authorizes deletion (`allow_age_only_deletion: false`).

### Per-account read-only inventory

From the RootedOps checkout, a trusted non-root operator with existing sudo authorization to the dedicated native worker accounts can run:

```bash
sudo -v
python3 scripts/ai_workspace_cleanup.py inventory --format text
# Narrow to one account or emit JSON:
python3 scripts/ai_workspace_cleanup.py inventory --account ai-rooted --format json
```

As with `scripts/ai_worker_inventory.py`, the operator streams the reviewed Python source over noninteractive sudo so worker accounts do not need sudo privileges or read access to the production checkout. Run inside a single worker account without sudo using `--self`:

```bash
python3 scripts/ai_workspace_cleanup.py inventory --self --format text
```

Inventory reports managed workspace roots, legacy checkouts discovered read-only (including worker-owned Git directories under `/tmp`), Git kind (linked worktree or standalone clone), repository, branch, current and base revisions, active or interrupted Omnigent sessions and process references, dirty/untracked/unique ignored artifacts, stash count, remote publication status, size, age, retention state, and explicit reasons explaining every classification. Conversation history, authentication stores, and configuration under `~/.omnigent`, `~/.config`, `~/.ssh`, `~/.codex`, `~/.claude`, and `~/.gemini` are never read for content or marked eligible for deletion.

### Idempotent repository provisioning

Retain one logical Omnigent project across workers with per-worker managed base clones under `~/omnigent-workspaces/repos/` and optional isolated task worktrees under `~/omnigent-workspaces/worktrees/`. `provision` accepts either explicit flags or a routing `workspace_request` JSON file:

```bash
# Preview provisioning without cloning or updating the registry:
python3 scripts/ai_workspace_cleanup.py provision \
  --repository RayzorDuff/RootedOps --base-ref main --dry-run
# Provision (or reuse) a managed base clone registered as protected role=base_repo:
python3 scripts/ai_workspace_cleanup.py provision \
  --repository RayzorDuff/RootedOps --base-ref main --fetch
```

Re-running `provision` reuses an existing registered `base_repo` clone for the same normalized repository identity, validates ownership, symlink safety, and exact `origin` remote match, and never resets or overwrites existing checkouts. Base clones remain registered with `role: "base_repo"` and are protected from cleanup. Pass `--create-worktree --branch <name> --task-id <id>` when a pre-created isolated task worktree is required; otherwise `session_workspace` points to the base clone so Omnigent creates its own worktree. Every provisioning result includes `permission_contract` with `mode: "supervised_approval"` and `unattended_execution_authorized: false`; provisioning never upgrades effective native harness permission modes or enables unattended execution.

### Legacy adoption, planning, and guarded cleanup

Legacy checkouts outside managed roots report `legacy_candidate_requires_adoption` even when clean, published, and past retention. Register only reviewed directories explicitly in `~/.config/rootedops/workspace-registry.json` (mode `0600`):

```bash
python3 scripts/ai_workspace_cleanup.py adopt \
  --path /home/ai-edanks/RootedOps-project --role base_repo --note "Project base checkout"
```

Cleanup separates inventory, planning, and guarded execution:

```bash
# Inspect default policy (fail-closed):
python3 scripts/ai_workspace_cleanup.py policy --show-default
# Generate a reviewed cleanup plan:
python3 scripts/ai_workspace_cleanup.py plan --output ~/.config/rootedops/cleanup-plan.json
# Dry-run revalidation (default; removes nothing):
python3 scripts/ai_workspace_cleanup.py apply --plan ~/.config/rootedops/cleanup-plan.json
# Execute only after operator review, supplying the exact plan_id:
python3 scripts/ai_workspace_cleanup.py apply \
  --plan ~/.config/rootedops/cleanup-plan.json \
  --execute \
  --approve-plan-id plan-0000000000000000 \
  --receipt ~/.config/rootedops/cleanup-receipt.json
```

Before removing each candidate, `apply --execute` revalidates account ownership, symlink/traversal safety, device and inode identity, active processes, session state, Git cleanliness, unique ignored artifacts, stashes, remote branch verification, and the full snapshot digest. Linked worktrees are removed with native `git worktree remove` without `--force`; standalone clones use symlink-safe, device-bounded removal. Receipts are written atomically with mode `0600` before and after each entry so interrupted runs resume idempotently and already-removed workspaces report `already_absent`.

## Session workspaces

`scripts/ai_session_workspace.py` gives every development session its own workspace before the worker starts. Design, upstream findings and limits are in the [decision record](../engineering/decisions/omnigent-session-workspaces.md). Run it as the worker's own unprivileged account; it is stdlib-only (it reuses `ai_task_recovery.py` from the same directory for inventory and sensitive-path rules). It never pushes, resets, cleans, reads another account's files, or touches the Omnigent installation or credentials.

Layout under `~/omnigent-workspaces/` (the existing `repos/` and `worktrees/` of the older tooling are untouched): `repositories/<Name>.git` pristine bare caches maintained only by this tool, `sessions/<session-id>/` with `workspace.json`, `assignment.md`, `repositories/<Name>/` (independent clones), `evidence/` and `artifacts/`, and `archive/`.

Workspace isolation is not operating-system isolation: sessions on one Linux account can still read and modify each other's directories. Use separate accounts for a security boundary.

### Policy

A private, mode-0600 `~/.config/rootedops/session-workspaces.json` (override with `--policy`) defines authorized repositories and projects. Keep real production host identifiers out of it and out of Git.

```json
{"kind": "rootedops.session_workspace_policy", "schema_version": 1, "branch_prefix": "omnigent/",
 "forbidden_paths": ["/home/ACCOUNT/RootedOps-project"],
 "repositories": {"RootedOps": {"url": "git@github.com:RayzorDuff/RootedOps.git", "default_branch": "main"}},
 "projects": {"rootedops": {"repositories": ["RootedOps"], "default_repository": "RootedOps"}}}
```

URLs with embedded credentials are refused. `forbidden_paths` lists shared checkouts that must never be a worker's directory.

### Provision, verify, resume

```bash
S=scripts/ai_session_workspace.py
python3 $S provision --session-id SESSION --project rootedops --harness codex --model MODEL \
  --assignment assignment.md [--revision RootedOps=FULL_SHA_OR_TAG_OR_BRANCH] [--repository Name ...]
python3 $S verify --session-id SESSION --session-json omnigent-session.json   # or --pid RUNNER_PID or --cwd PATH
python3 $S resume --session-id SESSION
python3 $S fork --session-id SESSION --new-session-id NEW --checkpoint RootedOps=FULL_SHA
python3 $S add-repo --repository MushroomProcess --cwd "$PWD"                  # worker-requested pristine checkout
```

Provisioning refreshes the cache from the authorized remote and fails closed if that fails, an abbreviated or unreachable revision is given, the branch already exists on the remote, or the clone is not independent. The default revision is the current head of the default branch; historical commits must be given in full and be reachable from a remote branch or tag. Repeating the same request returns the existing workspace; a different request for the same id is refused. `launch_permitted` is true only if verification of the launch directory passed. Open the Omnigent session bound directly to `launch_directory`, then run `verify` against the session record or the runner process before releasing the first prompt. If Omnigent reports a different workspace, do not proceed. A fork requires an explicit full-commit checkpoint per repository and never modifies the source.

### Lifecycle, inventory and evidence

```bash
python3 $S inventory [--verify-remote]      # state, worker, revisions, dirty, publication, recovery, archives, disk, last activity
python3 $S state --session-id SESSION --to completed
python3 $S evidence --session-id SESSION     # git-derived completion evidence, independent of the worker's report
python3 $S run-check --session-id SESSION --repository Name -- python3 -m unittest
```

States are `provisioned`, `active`, `interrupted`, `recovering`, `completed`, `in_review`, `archived`; invalid transitions are refused. Evidence records the actual path, branch, starting and current revisions, commits, changed files, untracked files, status counts and collected check output. Publication remains a separate, separately authorized step; a worker that cannot push leaves its commits and `evidence/` in place for a publication worker.

### Recovery without the worker

```bash
python3 $S recover-export --session-id SESSION --output ~/handoff/SESSION \
  [--include-untracked Name:path/to/reviewed-file] [--include-artifact file] [--attest-quiescent "reason"]
# Operator copies the directory into the destination account's home (never a shared or world-writable path).
python3 $S recover-import --export ~/handoff/SESSION --new-session-id NEW
python3 $S recover-confirm --session-id SESSION      # on the source, after the destination is verified
```

Export reads the workspace without changing it. It refuses an `active` session or any process still referencing the workspace unless `--attest-quiescent` is given, and then needs two identical inventories. Unfinished Git operations are refused. Credential-like files (by name or content) are never exported; unselected untracked files and stashes stay in the source and are listed. Import provisions the destination independently from its own cache and authorized remote, applies the bundle and patches, and verifies the head and the diff digest. Nothing is published, and the source workspace stays until you archive or delete it. If the host is unreachable only previously exported packages exist.

### Archive, restore, deletion

```bash
python3 $S archive --session-id SESSION
python3 $S verify-archive --session-id SESSION --archive SESSION-STAMP.tar
python3 $S restore --session-id SESSION --archive SESSION-STAMP.tar      # never overwrites; restores as interrupted
python3 $S review-artifacts --session-id SESSION --note "reviewed"
python3 $S delete --session-id SESSION                                    # dry run; prints blockers and token
python3 $S delete --session-id SESSION --apply [--authorize-data-loss TOKEN]
```

Archives are tar files (private, mode 0600, same account) with a sealed per-file SHA-256 manifest; verification and restore reject corruption and path traversal. Deletion is blocked while the session is active or recovering or any process references it. Unpublished commits, uncommitted or untracked files, stashes and unreviewed artifacts require either a verified archive of exactly the current state or `--authorize-data-loss` with the token from the dry run, which changes if the state changes. Shared caches are never deleted, and removing an Omnigent conversation never deletes a workspace.

### Migration, deployment and rollback

Existing sessions keep their directories; nothing is moved. For each live session: inspect with `ai_workspace_cleanup.py`, finish or recover it, and start follow-up work in a newly provisioned session. Do not adopt an old worktree as a session workspace. Deploy by copying `ai_session_workspace.py` and `ai_task_recovery.py` (with their loaded siblings) from the reviewed revision to a private directory per worker account and creating the policy; roll back by deleting that directory. No server change, restart or credential change is involved.

### Acceptance (operator, bounded, no provider inference)

1. Provision a synthetic session; confirm `launch_permitted`, independent `.git`, expected revision and branch.
2. Create an Omnigent session on a pinned agent bound to `launch_directory` without sending a prompt; run `verify --session-json` and confirm success, then repeat with the shared checkout and confirm refusal.
3. Create an uncommitted change, run `recover-export`, import it in a second account, and confirm the diff digest matches and no credential file was transferred.
4. Archive, delete, restore, and confirm the delete token changes when the workspace changes.

The unit tests (`tests/test_ai_session_workspace.py`) use synthetic local repositories. A contract check of the pinned v0.24.0 package confirmed the integration points above, but a full Omnigent server and runner acceptance has not been run.

### Orchestrated launch path

The orchestrator no longer has to trust a shared or linked checkout. `ai_session_workspace.py provision-task` takes the request from `ai_worker_orchestration.workspace_request` and prints the `rootedops.workspace_receipt` that `validate_workspace_receipt` checks, so it is a drop-in provisioner for `provision(store, task_id, provisioner)`:

```bash
python3 scripts/ai_session_workspace.py provision-task --request-json "$REQUEST_JSON"   # as the worker account
```

It confirms the Linux account and the runner's Omnigent host name (read from the runner configuration; an unreadable name is a refusal), resolves the repository through the workspace policy (policy name or `slug`), verifies write access to the task branch with a push dry-run only when the task needs it, and creates an independent clone at the exact `base_sha` on the new task branch. It refuses scratch tasks and the resume of an existing remote task branch (use the recovery import path), and it reports a reused directory's dirty, untracked, stash and unpublished-commit counts so a launch never silently reuses unsaved work.

`build_launch_request(..., require_session_workspace=True)` accepts only such a receipt for a repository task. It binds the absolute directory with no `git` option, so Omnigent neither creates a worktree from it nor adopts it, and labels the session `rootedops.workspace_manager`. A legacy worktree receipt, a path outside the session workspace, or a receipt that does not attest an independent clone is refused. After the session exists and before any prompt, `verify_session_workspace(snapshot, request, receipt)` must report `verified` (`pending` waits; `mismatch` stops the launch); `ai_session_workspace.py verify --session-json` performs the same check against the live process. Session dispatch itself is still disabled in `ai_worker_omnigent_adapter.py`; this wiring makes every dispatchable request carry the verified workspace and is exercised by `tests/test_ai_session_launch_integration.py`.

`prepare_dispatch` (and `prepare-dispatch` on the command line) now defaults to `require_session_workspace=True`: a repository task whose receipt is not an independent session-workspace receipt is refused with `launch_request_invalid` and the attempt stays `planned`. There is no fallback to a shared or linked checkout; only a caller that deliberately passes `False` reaches the legacy worktree path.

### Launch authorization (browser and programmatic sessions)

Issue-driven tasks use these same records at both `prepare-dispatch` and prompt release; see [issue-bound work](omnigent-issue-lifecycle.md#authorize-billing). Choosing a directory, agent and model in the web interface does not by itself permit execution. A session runs only while an **authorization record** covers its host, exact canonical directory, harness, model and agent, with verified billing and allowance. The code is in `docker/omnigent/enforcement/` and is verified for Omnigent **0.24.0 only**; the installed package is not modified, and another version stops the server at start-up.

#### Trust model

| Party | Can do | Cannot do |
| --- | --- | --- |
| Issuer (root on the worker host, `scripts/ai_session_authorize.py`) | write records in `/etc/rootedops-authz` (root-owned, not group or world writable) | observe billing entitlement or allowance; those are operator attestations, recorded as such |
| Omnigent server | read the registry (mounted read-only); remember which session used each record under `/data/rootedops-authz` | create or change a record |
| Development worker accounts | create workspaces and markers | create, edit or forge an authorization; a `workspace.json` or digest is not one |

The issuer observes, rather than accepts: the directory is canonical, inside the account's session root, managed by the workspace manager and not archived; its `.git` is a real directory with no `commondir` or alternates; origin, branch and starting revision match what the operator names (a resumed clone may be ahead, with uncommitted work); the running host daemon belongs to that account and its environment variable **names** contain no metered credential (an environment that cannot be read is refused, never treated as empty); Claude and Codex settings do not select another provider or login; and the harness executable's path and digest. Values, tokens and credential files are not read.

#### Enforcement points

| Path | Boundary |
| --- | --- |
| Create, relaunch, `POST /v1/hosts/{id}/runners`, scheduled tasks | server, every `host.launch_runner` frame |
| Prompts (web, API, agent-sent, scheduled), compaction, shell, new terminals, background titles | server, every state-changing server-to-runner request for a session (only interrupt and stop are always allowed) |
| Typing into a native harness in the browser | server, terminal attach WebSocket; loopback direct attach is disabled |
| Environment the runner actually receives; executable path/digest and PATH shadowing; Linux account UID; settings files added after issue (including parsed `.codex/config.toml` and OpenCode project configs); the authorized clone replaced or made to share objects | worker host daemon, at spawn |

Records are read on every decision, so `revoke` and `quota --state exhausted` apply at the next launch, prompt or attach. Qualification grants (`purpose: qualification`) are refused by ordinary servers and host daemons unless `ROOTEDOPS_ALLOW_QUALIFICATION=1` is explicitly set on an isolated qualification stack. There is no fallback: a refusal never substitutes another harness, model or billing route. The message starts `RootedOps [code]:` and names the reason (workspace not provisioned, host not eligible, billing evidence stale, model not qualified, allowance exhausted or unknown, unexpected metered credential, executable changed, fallback prohibited, another session's authorization).

**Not covered.** Enforcement is not universal. It does not reach: a terminal already attached when a record is revoked, or work the running harness starts by itself; `tmux attach` or any CLI run directly on the worker host, including `omnigent claude` typed there (its web prompts are refused, its local terminal is not); what a user does in a shell inside an authorized session; a worker who restarts the host daemon without the host gate (it runs as that account; the server gate still applies); server-side model calls such as smart routing or LLM-judged policies (keep them unconfigured); and account settings no process can see, such as Claude "extra usage", which must be disabled at the provider and attested. The host daemon also runs the harness outside sessions to list models; in acceptance those probes sent only the local `/model` command.

**Withheld harnesses.** Only a harness and exact model with an attested, qualified route can be authorized. Unpinned models, routers that can choose a paid model, agent bundles carrying their own credentials, and launch arguments other than permission or sandbox flags are refused.

#### Enable, in order

```bash
# 1. worker host: a root-owned copy of the gate code and an empty registry
# The registry is deliberately outside /etc/rootedops, which holds root-only secrets and cannot be traversed by
# worker accounts.
sudo install -d -m 0755 /etc/rootedops-authz /usr/local/lib/rootedops/enforcement
sudo install -m 0644 docker/omnigent/enforcement/*.py /usr/local/lib/rootedops/enforcement/
# 2. each worker account: host daemon drop-in (audit first), then restart only when no run is active
systemctl --user edit omnigent-host.service
#    [Service]
#    Environment=PYTHONPATH=/usr/local/lib/rootedops/enforcement
#    Environment=ROOTEDOPS_HOST_ENFORCEMENT=audit
systemctl --user restart omnigent-host.service
# 3. server: add docker/docker-compose.omnigent-enforcement.yml to compose_override_files in the rollout
#    configuration (ROOTEDOPS_ENFORCEMENT defaults to audit), then plan and apply as in "Repeatable rollout"
```

Run in `audit` while issuing records and read `audit (would refuse)` lines; then set `ROOTEDOPS_ENFORCEMENT=enforce` in `.env` and `ROOTEDOPS_HOST_ENFORCEMENT=enforce` in the drop-ins. In `audit` nothing is blocked, so it is not protection. A mistyped mode or unsupported version stops start-up.

#### Authorize a session

```bash
# worker account
python3 scripts/ai_session_workspace.py provision --session-id SESSION ...        # as above
# operator, as root: write the attestation after checking the provider's billing and usage pages
sudo install -m 0600 /dev/null /root/att.json && sudoedit /root/att.json
sudo python3 scripts/ai_session_authorize.py issue --account ai-rooted --host-id HOST_ID --host-name NAME \
  --workspace /home/ai-rooted/omnigent-workspaces/sessions/SESSION/repositories/RootedOps \
  --repository RootedOps --origin ORIGIN_URL --base-revision FULL_SHA --branch BRANCH \
  --attestation /root/att.json --daemon-pid "$(pgrep -u ai-rooted -f 'omnigent host' | head -1)"
```

The attestation is `{"kind": "rootedops.billing_attestation", "harness": "claude-native", "model": "EXACT_MODEL", "provider": "anthropic", "billing_status": "subscription_included", "billing_observed_at": "…Z", "qualified": true, "attested_by": "NAME", "quota": {"state": "available", "observed_at": "…Z", "max_age_seconds": 28800}}`. Add `"subscription_token_env": "CLAUDE_CODE_OAUTH_TOKEN"` only if the daemon authenticates that way. A verified free route may carry only its own provider key. Then create the web session with that exact directory, agent and model.

Records last 8 hours (at most 24); billing evidence 24. **Renew** by running `issue` again: the directory stays bound to the session that used it. Use `--session-id` to bind an existing session explicitly, and `--new-session` only to let a different session use the directory. **Fork:** a fork needs its own directory and record. **Recover or transfer:** move the work with `recover-export`/`recover-import`, then `issue` for the destination with `--supersedes OLD_ID`. **Finish:** `revoke ID --state archived --reason done`. **Drift:** `sudo python3 scripts/ai_session_authorize.py refresh` revokes records whose daemon environment, settings, clone identity, harness executable or local endpoint changed; schedule it if wanted.

#### Local Dell models and OpenCode providers

A local model is authorized as `billing_class: local_inference`. No person attests billing for it: the issuer observes a private Ollama endpoint that reports cloud features disabled, the exact installed model and its digest, and a daemon home without stored OpenCode credentials or project configuration. It covers only the `opencode-native` harness. An unqualified model can run only under a `purpose: qualification` record from `issue-campaign`, which orchestrated dispatch refuses; see [overnight qualification](dell-inference-qualification.md#overnight-qualification-through-omnigent).

Upstream Omnigent 0.24.0 copies the account's OpenCode providers into each session but not its `policies`, so a session can select hosted OpenCode models that need no key. This affects OpenCode sessions already running without the gate. With the host gate in `enforce`, every authorized OpenCode session is limited to its authorized provider and model, with all other providers denied.

#### Deploying this release

Deploy with enforcement off first, so existing conversations and managed workers keep working, then turn it on in two steps. Nothing here changes Omnigent's version or database schema.

1. Meet the review and merge rules, then take the merged revision's full SHA as `APPROVED_SHA`.
2. Root, on the worker host: create `/etc/rootedops-authz` and copy the gate code (step 1 of "Enable, in order").
3. Add `docker/docker-compose.omnigent-enforcement.yml` to `compose_override_files` in the private rollout configuration and set `ROOTEDOPS_ENFORCEMENT=off` in `.env`.
4. `plan`, `backup`, `apply`, `verify` as in [Repeatable rollout](#repeatable-rollout). Note the receipt id. Confirm that an existing conversation opens and that each managed worker accepts a prompt.
5. Set `ROOTEDOPS_ENFORCEMENT=audit` and add the host drop-ins in `audit`; restart each host daemon only while it has no active run. Work normally, issue records and read the `audit (would refuse)` lines.
6. After the [real-account acceptance](#real-account-authorization-acceptance) passes, set both to `enforce`. Sessions without a current record are refused from then on.

Back out with `ROOTEDOPS_ENFORCEMENT=off` and `apply`, or `rollback --receipt RECEIPT_ID`; remove the drop-ins and restart idle host daemons. Both keep the database.

#### Real-account authorization acceptance

Run by the operator on an isolated or idle host with two worker accounts (A and B) and synthetic repositories. It performs no inference unless step 4 is allowed to reach a subscribed model.

1. As A and as B: `test ! -w /etc/rootedops-authz` and confirm `cat /etc/rootedops-authz/*.json` works (records hold no secret).
2. Issue a record for A's synthetic workspace. As B, confirm `provision`, edit and read attempts on that directory fail.
3. In the web UI select B's host with A's directory, then A's host with another directory, then another model. Each must be refused with a `RootedOps [code]` message and start no runner.
4. Start the authorized combination; then `revoke` it and confirm the next prompt is refused.
5. Run the [cross-account recovery acceptance](#cross-account-recovery-acceptance-operator-assisted-synthetic-repositories).

The automated equivalents use one account; only this run shows that the operating system separates the accounts.

#### Existing sessions

Conversations and their history are untouched and stay readable. In `enforce`, a legacy session in a shared or linked checkout is refused on its next prompt. Commit or export its work, provision a session workspace, import, authorize, and start a new session there; do not authorize the shared checkout (the issuer refuses it).

#### Troubleshooting and rollback

`sudo python3 scripts/ai_session_authorize.py list` shows records, states and expiry. `registry_untrusted` means an owner or mode is wrong, or a record was edited: the whole registry is refused until fixed. `host_not_eligible` usually means the wrong `--host-id` (see `GET /v1/hosts`). To roll back, set `ROOTEDOPS_ENFORCEMENT=off` in `.env` or remove the override and re-run the rollout, and remove the drop-ins. After upgrading Omnigent, run `ROOTEDOPS_ACCEPTANCE=1 python3 -m unittest tests.test_omnigent_enforcement_acceptance` against the new version before raising the version check; it uses an isolated server and a stand-in harness and performs no inference.

### Cross-account recovery acceptance (operator-assisted, synthetic repositories)

Run on the worker host with two real worker accounts (SOURCE and DEST), after neither has any production task. No provider is contacted and nothing is published.

1. As SOURCE create a throwaway bare repository `~/recovery-acceptance/Alpha.git` with a few commits, point the workspace policy at it as a local-transport repository, and `provision` a session `rec-1`.
2. In `rec-1` commit one change, leave one tracked edit uncommitted, one reviewed untracked file, and one file named like a credential (`.env`).
3. `python3 $S recover-export --session-id rec-1 --output ~/handoff/rec-1 --include-untracked Alpha:notes.txt`; confirm the export manifest lists the commit, the tracked diff and `notes.txt`, and that `.env` is reported as withheld.
4. The operator copies `~/handoff/rec-1` to DEST's private home (not through a shared directory) and as DEST runs `recover-import --export ~/handoff/rec-1 --new-session-id rec-2`; confirm the reported head and diff digest equal the export's, `git status` matches, and `.env` and the SOURCE login or provider credentials are absent in DEST's tree and home.
5. As SOURCE `recover-confirm --session-id rec-1`; confirm `rec-1` is `interrupted`, still intact, and that a second `recover-confirm` is rejected or idempotent.
6. Repeat with the workspace deliberately active to confirm the export is refused, then with `--attest-quiescent` to confirm the double inventory.
7. Archive `rec-2`, verify the archive, delete the session, restore it, and confirm the delete token changed when the tree changed.

Record the exact commands, the two digests and the withheld-file report in a private acceptance record; commit only a sanitized summary (no account names beyond the roles used here). The unit and integration tests run the same sequence between two local directories (`tests/test_ai_session_workspace.py`, `tests/test_ai_task_recovery.py`); the cross-account run additionally proves filesystem and account separation, which a single-account test cannot.

### Billing protection and free workers

Execution is authorized by the records and gates described under "Launch authorization"; caller-written JSON is not evidence. `ai_worker_orchestration.py prepare-dispatch` and `release-prompt` require `--billing FILE` holding only `{"authorization_id": "auth-…"}` and check that record against the attempt's account, host, directory, harness, model and provider, recording `billing_authorized` or `billing_refused`. The orchestrator runs as its caller and is not itself a security boundary.

`scripts/ai_billing_guard.py` remains the policy library for routing and planning (exact models, router classes, pool coexistence, usage collection). An environment that was not inspected is `environment_unobserved`, not empty.

Routers are classified, not blanket-refused. OpenRouter's Free Models Router (`openrouter/openrouter/free`, also spelled `openrouter/free`) selects only zero-price models, so it is a verified free-only route: it stays usable when it is qualified and billing is `verified_free`, and the existing `ro-opencode-openrouter-free` managed agent is unaffected. Routing and the launch adapter admit it only for a worker with `free_only_router_qualified: true` in the routing policy. Any router that can choose a paid model (`openrouter/auto`, `:nitro`, `:floor`, `:online`, `:exacto`, unknown routers) is refused outright: free-only behaviour cannot be established, so an exact qualified model is required. Registration of managed picker agents applies the same classification, so a browser-created session can only reach an exact free model or the free-only router.

```bash
python3 scripts/ai_billing_guard.py coexistence google groq openrouter     # can these be enabled together?
python3 scripts/ai_billing_guard.py decide < launch-request.json            # exit 5 = refused; no network
python3 scripts/ai_billing_guard.py openrouter-usage --live                 # operator only: two read-only GETs
```

Free providers coexist because a worker is bound to one provider and exact model: there is no cross-provider fallback, and exhaustion stops the worker until the operator reassigns it. Quota pools are reported (OpenRouter's free pool is account-wide, so extra keys add no capacity; Gemini limits are per Google Cloud project, and a project with an active billing account is billed). The bounded acceptance commands for a provider come from `ai_billing_guard.acceptance_plan` and use only `ai_free_providers.py status`, `validate`, `apply --dry-run` and, for OpenRouter, the catalog probe, which spend no inference; the single live canary stays a manual, operator-present step.

Claude usage is collected, not typed in. Claude Code has no supported JSON command for subscription allowance (`claude auth status` gives identity and plan only), and its own usage call needs the login token, which RootedOps never reads. `scripts/ai_claude_usage.py collect` runs as the worker account and drives the real CLI's `/usage` screen in a bounded pseudo-terminal: the only keystrokes are `/usage`, Enter, Escape and `/exit`, so no prompt reaches the model and no allowance is spent. It refuses to start if `ANTHROPIC_API_KEY`, Bedrock/Vertex or similar credentials are in the environment, and its output carries percentages, reset times and the plan label, never the email or a token. `merge --inventory FILE --observation FILE --account ai-X` writes the five-hour and weekly windows into that account's claude inventory row (`quota_state` available, exhausted, or unknown when a window is missing), which is what managed-agent registration and routing read. An API-equivalent cost estimate is never presented as a subscription charge or as spend.

```bash
sudo -u ai-rooted python3 scripts/ai_claude_usage.py collect > claude-usage.json      # per worker account
python3 scripts/ai_claude_usage.py merge --inventory inv.json --observation claude-usage.json --account ai-rooted
```

OpenRouter collection (`ai_billing_guard.py openrouter-usage --live [--key-file ~/.config/opencode-secrets/NAME]`, run as the account that holds the key) makes read-only GETs to `/api/v1/credits`, `/api/v1/key` and `/api/v1/activity` and reports each endpoint's status. It returns purchased credits, usage, remaining balance (a negative balance blocks free models), the daily free cap (50, or 1,000 once at least 10 credits were purchased), per-key usage and, with `OPENROUTER_MANAGEMENT_KEY` set, daily activity: spend by model, free-model request counts and any account usage that activity does not explain. Without a management key the activity step reports `requires_management_key` and those fields stay unresolved. The collector never purchases credits and never runs inference; the free-model pool and credit balance are account-wide, so a second key adds no capacity.

### Activating free workers

```bash
python3 scripts/ai_free_worker_activation.py evidence --live > public-evidence.json      # public catalogs only
python3 scripts/ai_free_worker_activation.py report --public public-evidence.json \
  --provider-status status-ai-dank.json --acceptance acceptance.json                      # exact blockers per provider
python3 scripts/ai_free_worker_activation.py commands --target big-pickle --account ai-dank
```

Targets: `gemini-free`, `big-pickle`, `openrouter-router`, `openrouter-gemma-4-31b`, `openrouter-gemma-4-26b`, `groq-free`. For each target the report records five separate states (`installed`, `authenticated`, `available`, `execution_qualified`, `billing_qualified`) alongside each blocker (worker unassigned or not active, missing provider status or acceptance on a host, missing qualification or billing evidence, a model that is priced or tool-less in the public catalog, a catalog that needs a key) and who can resolve it. A worker is activated only by the operator: assign it a host, supply the evidence, record the single supervised canary in `acceptance.json`, and re-run `ai_omnigent_agents.py` registration. Exact OpenRouter free models are separate pinned agents, withheld until their own acceptance exists; they share the router's account-wide free pool. [Observations and blockers](../engineering/acceptance/omnigent-free-worker-activation.md) are recorded separately.

### Retaining worker observations

`scripts/ai_worker_observations.py` keeps every individual observation the moment it is made, whether or not enough exist to classify a worker:

```bash
O=scripts/ai_worker_observations.py; STORE=~/.local/state/rootedops/worker-observations   # private, outside Git
python3 $O --store $STORE observe RECORD.json                 # one performance record, kept immediately
python3 $O --store $STORE ingest HISTORY.json                 # intake documents (ChatGPT, Mac-AI, GitHub, operator)
python3 $O --store $STORE ingest --omnigent-attempts ATTEMPTS.json   # orchestrator attempt summaries
python3 $O --store $STORE verify                              # re-walk the hash chains
python3 $O --store $STORE summary                             # counts per ledger and per exact cell
```

Records go to separate append-only, hash-chained ledgers: `positive` (success), `negative` (failure, abandoned), `other` (partial, unknown) and `incomplete` (fails the contract: unknown model, missing metric, no evidence reference). Incomplete records are retained with their problems and never classified. Re-ingesting an identical record changes nothing; a different record reusing an identifier is refused and logged in `conflicts`. Anything that looks like a credential is refused and not stored. Intake documents (`rootedops.worker_observation_intake`) state only what is known; unmeasured metrics stay `"unknown"`, a missing model stays `"unknown"` (and is quarantined), and a result is `verified` only when a named verifier other than the worker and a verification method are supplied. A completion report from the worker or the orchestrator state is `worker_reported`. Classification remains `ai_worker_performance_evidence.classify`: five independently verified results in one exact task-type, model and harness cell, descriptive only.

### Historical worker performance evidence

`scripts/ai_worker_performance_evidence.py` defines the record contract for results gathered in GitHub issues: exact worker, harness, model and provider; task type; whether the result was `verified` (by someone other than the worker) or `worker_reported`; the outcome; every metric present or `"unknown"`; recovery events; and an issue/PR URL or private-file digest. A worker is never classified from one result: `classify` needs at least five verified records in the same task type, model and harness, never mixes cells, and its output is descriptive, not a qualification.

## Backup, TestN restore, and validation boundary

When the `omnigent` group is installed, `scripts/recovery_bundle.py` and `backup/backup-stack.sh` capture `db/omnigent-postgres.sql.gz` and `volumes/omnigent_data.tgz` in both global and grouped (`chat` snapshot group) nightly backups.

During TestN preparation and restore (`scripts/host_recovery.py`, `scripts/full_restore.py`, and `backup/restore-stack.sh`):

- `COMPOSE_PROFILES` stays empty, `omnigent` services remain stopped, and all TestN Docker networks stay `internal: true`.
- `OMNIGENT_DOMAIN` and `OMNIGENT_PUBLIC_HOST` are remapped to the TestN hostname, `OMNIGENT_OIDC_CLIENT_ID` and `OMNIGENT_OIDC_CLIENT_SECRET` stay blank, and TestN retains its freshly generated `OMNIGENT_OIDC_COOKIE_SECRET` instead of copying the production cookie signing secret.
- Restoring production data into TestN does not resume production tasks, reconnect production runners, or activate schedules.
- TestN remains a parent-controlled validation target without independent AI credentials. Do not grant native worker accounts general Test3 or production SSH keys; keep any automated parent-to-TestN validation bridge as a separate reviewed follow-on component.

## Repeatable rollout

`scripts/omnigent_rollout.sh` (logic in `scripts/omnigent_rollout.py`) is the supported way to install, change, verify and roll back the Omnigent server. It replaces reconstructing the manual command sequences in this guide, which remain as reference for what it does. Run it as the repository operator (never root) from a clean checkout at the exact approved revision. It recreates only `omnigent` (and creates `omnigent-postgres` only on a first install, or recreates it only with `--allow-postgres-recreate`). It names no other Compose service, removes no orphans and never runs `down` or prunes anything.

### Private configuration

A mode-0600 JSON file outside Git, read from `ROOTEDOPS_OMNIGENT_ROLLOUT_CONFIG` (default `~/.config/rootedops/omnigent-rollout.json`):

```json
{"kind": "rootedops.omnigent_rollout_config", "schema_version": 1,
 "compose_project": "THE-EXISTING-COMPOSE-PROJECT",
 "docker": ["sudo", "-n", "docker"],
 "env_file": "/home/OPERATOR/RootedOps/.env",
 "state_dir": "/home/OPERATOR/.local/state/rootedops/omnigent-rollout",
 "compose_override_files": [],
 "agents": {"staged": "/srv/rootedops/omnigent-agents.staged", "active": "/srv/rootedops/omnigent-agents",
            "required_agents": ["ro-claude-code"], "max_age_seconds": 3600,
            "evidence": {"inventory": ["/home/OPERATOR/evidence/inv-ai-rooted.json"],
                         "provider_status": [], "acceptance": "/home/OPERATOR/evidence/acceptance.json"}}}
```

`compose_project` must equal the project label of the running containers (a mismatch is refused, never adopted). Omit `agents` to manage the server alone. Add `roster` (output of `ai_omnigent_agents.py roster`) to pin the packaged-agent roster; otherwise the previous active directory's roster is reused, and on the first activation the server's current non-`ro-` agents are read from its database. `operator_token_file` with `require_discovery: true` additionally requires authenticated discovery to succeed; an expired token is reported as `operator_token_expired` rather than ignored.

### Operations

```bash
export ROOTEDOPS_OMNIGENT_ROLLOUT_CONFIG=~/.config/rootedops/omnigent-rollout.json
APPROVED_SHA="${APPROVED_SHA:?set to the full 40-character operator-approved merged revision}"
cd ~/RootedOps && git fetch origin main && git switch main && git merge --ff-only origin/main
bash scripts/omnigent_rollout.sh plan   --approved-sha "$APPROVED_SHA"          # read-only; creates nothing
bash scripts/omnigent_rollout.sh apply  --approved-sha "$APPROVED_SHA"
bash scripts/omnigent_rollout.sh verify                                          # read-only
bash scripts/omnigent_rollout.sh rollback --receipt RECEIPT_ID                   # configuration only
bash scripts/omnigent_rollout.sh recover                                         # after an interrupted apply
bash scripts/omnigent_rollout.sh restore-check --backup BACKUP_DIR               # isolated database restore
```

Add `--allow-first-install` for a new install and `--allow-postgres-recreate` only after reviewing a plan that shows it. Exit codes: 0 success, 1 failed, 2 usage, 3 another rollout holds the lock, 4 an earlier rollout was interrupted, 5 refused by the plan.

`plan` validates the checkout (full revision equals `--approved-sha`, tracked files clean), runs `check_omnigent_config.py` and Compose's own interpolation, reads the running containers, and reports for each service `create`, `recreate`, `start` (unchanged but stopped) or `unchanged`, the managed-agent state, the backup estimate against free space, and the conversation fingerprint. It fails closed on: missing or stale worker evidence for a required agent, an unknown or insufficient backup size, an invalid configuration, a project mismatch, a dirty tree, or a revision mismatch.

`apply`, when something must change:

1. Pulls missing pinned images, starts a stopped database, and records the conversation identities.
2. Stops **only** `omnigent`, the sole writer, so the PostgreSQL dump and the `/data` copy are one consistent recovery point (`consistency: app-quiesced` in the backup manifest). A backup taken with the application running is labelled `online-not-atomic` and never authorizes a rollout. The backup is checksummed, `pg_restore --list` and the archive listing are verified, and everything stays private (mode 0700/0600) under `state_dir/backups`.
3. Renders, verifies and activates the managed agents with `ai_omnigent_agents.py`, sets `OMNIGENT_AGENT_SPEC_DIR` (the only key it writes), re-validates, and recreates only `omnigent`.
4. Within a bounded time requires health, rejection of an unauthenticated request, every service running on its pinned image, every previously recorded conversation still present, and every required managed agent registered. Any failure triggers an automatic **configuration** rollback.
5. Writes a sealed, secret-free receipt and the applied-state record.

When nothing differs, `apply` reports `no_change` and touches no container. A container built with `up --no-deps` carries a different Compose hash label than `config --hash` reports for a service with dependencies, so currency is judged by the exact container and hash recorded at the last successful apply (or a matching label for containers created by plain Compose). The first apply after adopting an existing install therefore recreates `omnigent` once, with a backup.

### Storage inventory, backup forecast and retention plan

```bash
bash scripts/omnigent_rollout.sh storage [--keep 3] [--min-age-days 14] [--protect-receipts 5] [--verify-hashes]
```

`storage` is read-only: it takes no lock, creates nothing, changes nothing and deletes nothing. It reports the filesystem holding the backup root, every directory under `state_dir/backups` (size, manifest seal, consistency, conversation count; `--verify-hashes` also re-hashes every file, which reads all data), the receipts, and Docker's own `system df` and container counts per Compose project as **information only**. The forecast gives the size of the next backup (the larger of the newest intact backup and the live database plus `/data`), how many fit above the configured margin, whether the next `apply` has its required free space (estimate times `backup_headroom_factor` plus `min_free_margin_bytes`), and a growth rate only when two or more intact backups at least an hour apart exist; otherwise growth is reported as unknown, not zero.

The retention plan lists what is protected and why, and the older backups that no rule protects, with their sizes. Protected: the newest `--keep` intact backups; any backup named by the unfinished rollout journal or by the newest `--protect-receipts` sealed receipts (rollback and recovery still need them); anything newer than `--min-age-days`. A directory with an unreadable or altered manifest, a missing file or a foreign layout goes under `needs_operator_attention` and is never offered. Defaults may be set under `retention` in the private configuration (`keep_intact_backups`, `min_age_days`, `protect_receipts`). The tool never deletes: after reviewing a candidate, confirming a newer backup passed `restore-check`, and copying anything you want off-host, remove it yourself. It never touches Docker images, volumes, containers or build cache, other Compose projects or test environments, the applied-state snapshot, rollback data or the journal, and it owns no development work. Docker's reclaimable figures are shown so an operator can decide separately, with the owners of those environments.

### Rollback is configuration, not database restoration

`rollback --receipt ID` and the automatic rollback on a failed apply revert the managed agent directory, the `.env` keys the apply changed and the `OMNIGENT_*` settings the operator edited before the apply (to the last applied snapshot), then recreate only `omnigent` and re-check health. A key is reverted only if `.env` still holds the value the apply started with; a newer edit is left in place and reported as a conflict. Unrelated settings are never rewritten. Database contents and `/data` are never changed.

Restoring a database is a separate, deliberate act. `restore-check --backup DIR` restores into a throwaway PostgreSQL container with no network, compares the restored conversation identities with the backup record, and removes the container. It refuses any backup whose checksums do not verify, and it reports when live conversations are newer than the backup, in which case an in-place restore would destroy them and is not offered. An in-place restore remains a manual, separately authorized procedure that begins with a fresh backup of the current state.

### Interrupted, concurrent and failed runs

An apply holds an exclusive lock; a second run exits 3 without changing anything. A journal in `state_dir` records the phase, so a killed or crashed apply is detected: `plan`-mutating commands exit 4 until you run `recover`, which restores the recorded configuration and brings the services back. Every outcome is a receipt in `state_dir/receipts` (`applied`, `no_change`, `failed_rolled_back`, `failed_rollback_unverified`, `rolled_back`, `recovered`). Keep `failed_rollback_unverified` receipts and the preserved backup, and do not proceed until `verify` passes.

### Test installation without a real identity provider

The pinned server fetches the OIDC discovery document over verified HTTPS at startup, and `check_omnigent_config.py` requires an HTTPS issuer. A test host with no issuer can run the discovery-only stub `tests/fixtures/omnigent_oidc_stub.py` inside the already-pulled server image on the Docker bridge gateway, with a private CA mounted through a `compose_override_files` entry (`SSL_CERT_FILE`). The stub cannot authenticate anyone, so no session, provider or inference can be started. Use synthetic secrets generated on that host, and make `OMNIGENT_OIDC_COOKIE_SECRET` 64 hexadecimal characters: the validator now rejects shorter or non-hex values, which the server would refuse at startup.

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

### Supervised native dispatch acceptance

This procedure is separately gated. Run it only with explicit operator authorization for the named worker, under operator supervision, once. It does not enable unattended dispatch, change billing or grant permissions. Stop at the first unexpected result and keep every workspace, session and record for review.

Prerequisites, each an operator decision:

- One qualified worker with a pinned host ID, an exact model, a recorded context limit and fresh attested allowance. Prefer a free or subscription worker whose model is verifiable before the prompt (codex-native, or opencode-native with a `provider/model` pin).
- The Omnigent device authorization grant enabled, and a token issued to this client stored in a private 0600 file outside `~/.omnigent`.
- For cross-account provisioning, a reviewed sudo rule that lets the orchestration account run only `/usr/bin/python3 - provision-task ...` as that worker. Otherwise run `provision --transport local` in the worker's own login shell.
- A synthetic repository task on a throwaway branch, or a scratch task.

Steps:

1. `client version`, then `client discover`; confirm the host is online, the bindings match (`verify_host_bindings`) and the harness is ready.
2. `classify`, `submit`, `recommend`; record why the chosen worker is eligible and why others are not.
3. `reserve` and `approve` with the authorization reference.
4. `provision`; confirm the worktree starts at the source revision, the base clone was created if missing, and the receipt shows verified authorization.
5. `prepare-dispatch --discover`; review the body: host, agent, model, workspace, labels and no `initial_items`.
6. Operator sends exactly this body to `POST /v1/sessions` through an authenticated, supervised channel. This is the only write to Omnigent in the procedure.
7. `observe --discover`, then `verify-model --discover`. If the status is not `verified`, stop: the session stays idle and no prompt was sent.
8. `release-prompt`; the operator sends the message once, through the Omnigent UI or session API, and supervises the session.
9. Record a checkpoint with `--verify-remote`, then `complete` or exercise `record-failure` and `prepare-handoff` with a deliberately ineligible replacement to confirm refusal.
10. Restart the orchestration host process and run `reconcile --discover`; confirm the attempt is adopted, nothing is relaunched and no duplicate session exists.

Record the starting and ending revisions, the request digests, the session ID, `history TASK` and any refusals in the issue.

### Free inference providers (OpenCode 2.x)

Direct free API provider integration uses the reviewed credential-free catalog [docs/ai/free-inference-providers.json](../ai/free-inference-providers.json) and the idempotent OpenCode 2.x manager `scripts/ai_free_providers.py`. Providers stay disabled (`policies` effect `deny`) until required account-local credentials exist and the operator explicitly enables them. No secret values are stored in `opencode.json`, no paid OpenCode intermediary is introduced, and existing user provider blocks (including working OpenRouter and Dell configurations) are preserved.

```bash
python3 scripts/ai_free_providers.py status       # CLI, credential presence, passthrough gaps (zero tokens)
python3 scripts/ai_free_providers.py apply --dry-run
python3 scripts/ai_free_providers.py apply        # atomic 0600 write with timestamped backup
python3 scripts/ai_free_providers.py validate     # v2 schema, secret scan, zero-cost policy check
python3 scripts/ai_free_providers.py probe-models --provider openrouter  # public GET /models (zero tokens)
python3 scripts/ai_free_providers.py rollback --backup ~/.config/opencode/backups/<file>.bak
```

Key constraints:

- **OpenCode 2.x schema:** Use top-level `providers` (not legacy `provider`), `settings.baseURL`, `env` variable references, explicit `limit.{context,output}`, `capabilities.{tools,input,output}`, and `policies` with `action: "provider.use"`.
- **Use an account-local key reference:** Omnigent v0.24.0 runs each OpenCode session with its own data directory. It seeds that directory from the account's OpenCode credential store, but fresh sessions can start without the credential (`No cookie auth credentials found`), because the key fallback skips any provider named in the seed without checking that the credential was imported. This is still present in v0.26.0. Omnigent does merge the account's `~/.config/opencode` provider settings into every session, so reference a private key file from `providers.<id>.settings.apiKey` (below). A credential saved with `opencode auth login` is still detected. Its environment passthrough (`_ENV_PASSTHROUGH_PREFIXES`) forwards only `OPENAI_`, `ANTHROPIC_`, `OPENCODE_`, `DATABRICKS_`, `GEMINI_`, `GOOGLE_` and proxy variables, so `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `CLOUDFLARE_API_KEY`, `CLOUDFLARE_ACCOUNT_ID` and `NVIDIA_API_KEY` set only in the environment are dropped unless their names are listed in `OMNIGENT_RUNNER_ENV_PASSTHROUGH` on that runner. `status` reports a credential as present when it is in either place, without reading its value.
- **Zero-cost enforcement & mixed providers:** The operator holds purchased OpenRouter credits, so free workers enforce `:free` suffixes (or verified zero pricing) and reject paid models with `paid_model_rejected`. `openrouter/free` is a dynamic router, not an exact pinned model; inspect the response `model` field and do not treat it as pinned without verification.
- **Data handling:** Free API tiers default to `max_data_classification: "public"` (Google Gemini Developer API free tier and Gemini CLI free tier may use prompts/outputs for product improvement). Do not send private or confidential tasks to free API endpoints.
- **Routine inventory:** `python3 scripts/ai_worker_inventory.py --self --routing --include-api-providers` emits API-backed inference records separately (`api_resources`, `resource_kind: "api_inference"`) without consuming inference tokens or exposing credentials. Unknown allowances remain `unknown`.

Operator prerequisites before any free provider is used, per worker account (never copy a key between accounts):

| Provider | Account and key | Zero-cost condition | Data limit |
| --- | --- | --- | --- |
| Gemini Developer API | AI Studio key in a Google Cloud project | The project has no Cloud Billing account | Public: free-tier prompts may be used for training |
| Groq | Free-plan key (`GROQ_API_KEY`) | No payment method on the organization | Public until the training policy is reviewed |
| OpenRouter | Existing key (`OPENROUTER_API_KEY`) | Only `:free` model IDs; the account holds purchased credits, so paid models are rejected | Public; per-endpoint policies vary |
| Cloudflare Workers AI | API token and account ID | The account stays on the Workers Free plan | Public until reviewed |
| NVIDIA API catalog | Developer Program key | Trial credits only | Terms review first: evaluation use only, submitted content may be used for training |

Store each key in a private file in the worker's own account. Never copy a key between accounts, and never put a key on a command line or in `opencode.json`:

```bash
install -d -m 0700 ~/.config/opencode-secrets
( umask 077 && cat > ~/.config/opencode-secrets/openrouter.key )   # paste the key, then Ctrl-D
python3 scripts/ai_free_providers.py set-key-reference --provider openrouter \
  --key-file ~/.config/opencode-secrets/openrouter.key --dry-run
python3 scripts/ai_free_providers.py set-key-reference --provider openrouter \
  --key-file ~/.config/opencode-secrets/openrouter.key
python3 scripts/ai_free_providers.py apply --enable openrouter     # explicit activation
python3 scripts/ai_free_providers.py set-default-model --model openrouter/openrouter/free
python3 scripts/ai_free_providers.py validate
```

`set-key-reference` writes only `{file:/absolute/path}`; it never reads or prints the key. It refuses a file outside `~/.config/opencode-secrets`, a directory that is not mode 0700, or a key file that is not mode 0600 and owned by the account. Every other provider (including Dell with `apiKey: local-only`), saved credential, MCP block and the existing default model is preserved. Each write keeps a mode-0600 backup for `rollback`. `set-default-model` accepts only an enabled provider and a zero-cost exact model, so a fresh session cannot start on OpenCode's hosted default or a paid model. The same steps apply to Gemini (`google`) and Groq (`groq`).

After a key is stored, run `status`, then `apply --enable <provider>` and `validate`. Each provider then needs a synthetic, public model qualification and explicit operator privacy authorization before it is eligible for a task; authentication, availability, quota, model qualification and privacy authorization are reported and checked separately.

### Pre-prompt model selection in Omnigent web workflows

Omnigent v0.24.0 supports exact model selection before sending any task prompt through the following mechanisms (no throwaway prompt is required):

| Mechanism | Status in Omnigent v0.24.0 | Notes |
| --- | --- | --- |
| `GET /v1/hosts/{id}/harnesses/{h}/model-options` | Partial | Supports `codex-native`, `claude-native`, `pi-native`, `devin-native` only; returns error for `opencode-native` and `antigravity-native`. |
| `POST /v1/sessions` with `model_override` and no `initial_items` | **Supported** | Launches idle with the model pinned; release the prompt only after `verify-model` succeeds. |
| Orchestration adapter (`prepare-dispatch` / `verify-model` / `release-prompt`) | **Implemented** | Enforces exact `provider/model` for OpenCode, rejects paid models on free workers, and flags `openrouter/free` as a dynamic router. |
| Pinned picker agents (`scripts/ai_omnigent_agents.py`) | **Implemented** (server configuration) | Each agent pins harness and exact model; see [Pinned picker agents](#pinned-picker-agents). Antigravity is excluded because it ignores a spec model. |
| Upstream `HostConnection._handle_model_options` extension | Proposal (not installed) | Would expose pre-launch catalogs for `opencode-native` and `antigravity-native` directly in the web UI. |

### Pinned picker agents

Pinned agents appear in the browser's agent picker with harness and exact model fixed, so a session starts on the intended model before the first prompt. They are rendered from [docs/ai/omnigent-agent-catalog.json](../ai/omnigent-agent-catalog.json) by `scripts/ai_omnigent_agents.py` and seeded by the server at start. The contract is in [Omnigent native web integration](../engineering/specifications/omnigent-native-web-integration.md). Omnigent 0.24.0 agents cannot pin a host: choose the host in New Chat. Each agent's description, shown on hover, lists the hosts that were ready when it was rendered.

The initial picker set is Claude Code (`ro-claude-code`) and the free OpenCode agents `ro-opencode-openrouter-free`, `ro-opencode-gemini-free` and `ro-opencode-free` (`picker_rollout: initial`). A free agent is registered only for a host with a recorded fresh-session acceptance of its exact pinned model. Authentication alone does not qualify it. Groq, the Dell, Codex and Antigravity are withheld with a recorded reason.

Definitions live in two directories:

- The **staged** directory is written by `render`. The server never reads it.
- The **active** directory is written only by `activate`, `withdraw` and `rollback`. It is the directory `OMNIGENT_AGENT_SPEC_DIR` names. Its generated `server.env` supplies `OMNIGENT_BUILTIN_AGENT_DIRS` and `OMNIGENT_SEEDED_AGENTS` to Compose, so the private `.env` names only the directory. Without an active directory, both variables stay unset.

Collect fresh evidence in each worker account (no inference is performed), then stage on the server host as the deployment operator:

```bash
# In each approved worker account's login shell, from its reviewed checkout:
python3 scripts/ai_worker_inventory.py --self --routing > ~/inventory-$(whoami).json
python3 scripts/ai_free_providers.py status > ~/provider-status-$(whoami).json

# As the deployment operator, after copying those files into a private directory:
S=/srv/rootedops/omnigent-agents.staged   # staged; generated, outside Git
python3 scripts/ai_omnigent_agents.py validate-catalog
python3 scripts/ai_omnigent_agents.py readiness --inventory inv-ai-rooted.json \
  --provider-status status-ai-dank.json --acceptance acceptance.json
python3 scripts/ai_omnigent_agents.py render --out "$S" --inventory inv-ai-rooted.json \
  --provider-status status-ai-dank.json --acceptance acceptance.json --dry-run
python3 scripts/ai_omnigent_agents.py render --out "$S" --inventory inv-ai-rooted.json \
  --provider-status status-ai-dank.json --acceptance acceptance.json
python3 scripts/ai_omnigent_agents.py verify --dir "$S" --role staged \
  --omnigent-python ~/.local/opt/omnigent-v0.24.0/bin/python
```

`acceptance.json` is the operator's record of a supervised fresh-session canary, for example `{"ro-opencode-openrouter-free": {"ai-dank": {"fresh_session_accepted_at": "2026-12-20T15:00:00Z", "model": "openrouter/openrouter/free"}}}`. Run the canary in the packaged OpenCode agent with that exact model selected, on synthetic public data. An acceptance of a different model does not count (`acceptance_model_differs`).

Activation needs the **roster**: every server agent the picker offers today other than `ro-` agents, which includes packaged agents and operator-created server agents. Capture it from a read-only discovery snapshot before the first activation, then activate:

```bash
A=/srv/rootedops/omnigent-agents          # active; OMNIGENT_AGENT_SPEC_DIR
python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN" discover > discovery-before.json
python3 scripts/ai_omnigent_agents.py roster --discovery discovery-before.json > roster.json
python3 scripts/ai_omnigent_agents.py activate --staged "$S" --active "$A" --roster roster.json --dry-run
python3 scripts/ai_omnigent_agents.py activate --staged "$S" --active "$A" --roster roster.json
python3 scripts/ai_omnigent_agents.py verify --dir "$A" --role active
python3 scripts/ai_omnigent_agents.py env --dir "$A"   # OMNIGENT_AGENT_SPEC_DIR line for the private .env
```

Changes take effect when the `omnigent` service is recreated. Evidence older than one hour is refused, so render immediately after collecting it. `render` and `activate` are no-ops when nothing changed. Otherwise the previous directory is kept under `<dir>.backups/<stamp>` (mode 0700).

Why the roster is needed: Omnigent 0.24.0 never deletes a seeded server agent, and `DELETE /v1/agents/{id}` does not remove one. Removing an agent from `OMNIGENT_BUILTIN_AGENT_DIRS` alone therefore leaves it in the picker. When `OMNIGENT_SEEDED_AGENTS` is set, the server hides a seeded row that nothing lists any more. The row stays in the database, so existing conversations keep their agent. `OMNIGENT_SEEDED_AGENTS` is an allowlist of packaged agents, so it must name every agent to keep offering. An empty value would hide every packaged agent. `roster` refuses an empty roster, and the generated `server.env` never contains one. A later Omnigent upgrade that adds packaged agents needs a new roster.

Withdraw and restore a managed agent, or the whole feature:

```bash
python3 scripts/ai_omnigent_agents.py withdraw --active "$A" --agent ro-opencode-gemini-free --dry-run
python3 scripts/ai_omnigent_agents.py withdraw --active "$A" --agent ro-opencode-gemini-free
python3 scripts/ai_omnigent_agents.py withdraw --active "$A" --all       # feature rollback; roster kept
python3 scripts/ai_omnigent_agents.py rollback --dir "$A" --backup "$A.backups/<stamp>"   # restore
```

Each change, then a service recreate. Keep `OMNIGENT_AGENT_SPEC_DIR` pointing at the active directory after `withdraw --all`. Clearing it would also clear the roster, and the stale `ro-` rows would reappear. These seeding rules were observed with Omnigent 0.24.0's own seeding code by `tests/fixtures/omnigent_seeding_probe.py`, which `tests/test_ai_omnigent_agents.py` runs when the pinned Omnigent is installed.

An agent is withheld, with per-host reasons, when it is not in the initial rollout, its model is not pinned (Codex), its harness ignores a spec model (Antigravity), or no host has fresh passing evidence. Missing evidence includes no credential, a provider not enabled, the CLI missing, or no recorded acceptance. `readiness` prints, per agent and host, readiness, current availability, allowance and qualification. Unknown allowance is shown as `unknown`, never as available, and authenticated workers are not shown as qualified. Run it from the orchestration session for a current view, because picker descriptions change only when the agents are rendered again.

#### Supervised session check

`check-session` confirms a picker-launched session's host, Linux account and model before anything is sent to it. It is a manual operator command. The browser does not run it and nothing enforces it: a user can type into a session that was never checked, and the picker still offers every registered host. Treat it as a supervised verification step in this increment, not as a safeguard. Host IDs are installation-specific and live in a private hosts file (`{"ai-dank": "<host_id>", ...}`, the format `ai_worker_routing.py --hosts-file` uses). Without that file the tracked policy has no host IDs and every session is refused (`host_not_pinned_in_policy`).

```bash
python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN" discover > discovery.json
python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN" session --session-id "$SESSION" > session.json
python3 scripts/ai_omnigent_agents.py check-session --dir "$A" --hosts-file "$HOSTS" \
  --session session.json --discovery discovery.json
```

### Persistent sandboxed Antigravity Auto mode

Omnigent v0.24.0's `antigravity_native/bridge.py` (`seed_isolated_agy_home`) copies `~/.gemini/antigravity-cli/settings.json` into each new session's isolated `<bridge_dir>/agy-home/.gemini/antigravity-cli/settings.json` once at session creation (passing `--gemini_dir` while preserving `HOME`). Selecting option 3 ("Persist to settings.json") inside an Omnigent session writes only to that session's isolated copy, never back to `~/.gemini/antigravity-cli/settings.json`, so new sessions repeatedly prompt for routine commands. Additionally, `antigravity_native/launch.py` does not pass `--mode auto` or `--sandbox`; effective execution mode comes from the seeded `settings.json`.

Use `scripts/ai_antigravity_config.py` per authorized worker account (and during bare-metal recovery / Linode bootstrap setup) to manage `~/.gemini/antigravity-cli/settings.json` idempotently while preserving existing settings, rules, and credentials:

```bash
python3 scripts/ai_antigravity_config.py diagnose       # account, sandbox, AppArmor, auto mode, session drift
python3 scripts/ai_antigravity_config.py apply --dry-run
python3 scripts/ai_antigravity_config.py apply          # sets agentMode=auto (only if available), sandbox, Deny>Ask>Allow
python3 scripts/ai_antigravity_config.py validate
python3 scripts/ai_antigravity_config.py rollback --backup ~/.gemini/antigravity-cli/backups/<file>.bak
```

Guardrails and recovery:

- Applies `agentMode: "auto"` only when `agy >= 1.3.5` and unprivileged user namespaces / terminal sandbox are usable; otherwise reports `unavailable` explicitly with reasons instead of claiming Auto mode is active.
- Always keeps `enableTerminalSandbox: true`, adds `~/omnigent-workspaces` to `trustedWorkspaces` for isolated task worktrees, and layers `Deny > Ask > Allow` rules (denying `sudo`, `rm -rf`, force pushes, AppArmor changes, and `~/.ssh` / `/etc` writes; asking for external/publishing commands such as `git push`, `gh pr`, `ssh`, `docker compose`).
- Never globally disables AppArmor, never sets `agentMode: "turbo"`, never passes `--dangerously-skip-permissions`, and rejects blanket `command(*)` / `unsandboxed(*)` allow rules.
- Antigravity stores an approval chosen during a session as a rule for that exact command string, so a command that differs only in arguments prompts again. Prefer the managed prefix rules above to one-off session approvals, and run `diagnose` to list rules that exist only in a session (`session_only_allow_rules`) so they can be reviewed and added to the account's settings.
- Omnigent v0.24.0 appends `--dangerously-skip-permissions` to agy for a headless `omnigent antigravity` launch (no TTY), an agent spec with `permission_mode: bypassPermissions`, or a session or scheduled task requesting the `skip` mode (`should_skip_permissions` in `antigravity_native/launch.py`; unchanged in v0.26.0). Browser launches are attended and do not add it. Install the account-local launch guard on each Antigravity runner. It puts a wrapper first on the runner's PATH that refuses the flag with exit 126 and an explicit message, rather than running agy with every permission approved (commands below the list).
- Coordinate with the Phase 3 `apparmor-userns-antigravity` host prerequisite above on hosts where AppArmor blocks `userns` for `agy`.
- On bare-metal recovery or new worker setup, re-run `scripts/ai_antigravity_config.py diagnose` and `apply` after restoring the worker home and verifying `agy --version` and sandbox availability; verify persistence across separate Omnigent sessions, distinct isolated worktrees, runner restarts, and reboots.

Antigravity launch guard:

```bash
python3 scripts/ai_antigravity_config.py launch-guard install           # dry run
python3 scripts/ai_antigravity_config.py launch-guard install --apply   # writes files only
systemctl --user daemon-reload
# Operator step, only while no session on this runner is active:
systemctl --user restart omnigent-host.service
python3 scripts/ai_antigravity_config.py launch-guard status            # must report "active"
```

Until `status` reports `active`, treat detached Antigravity launches as a release blocker. Remove the guard with `launch-guard remove --apply` followed by the same reload and restart. Never launch Antigravity from a detached CLI.

### Dell diagnostic and qualification

Phase 3 provides the read-only availability probe (`scripts/ai_dell_availability_probe.py`). Keep the Dell ineligible for automatic coding assignments until the measured qualification suite passes. Benchmarking and qualification use the dedicated Dell inference qualification tooling and its operating guide (`docs/operations/dell-inference-qualification.md`, delivered separately); do not add a second benchmark framework. Do not alter the active Dell installation, tunnel, service or installed model inventory during diagnostics.

## Production rollout of pinned picker agents

The supported way to run this procedure is [Repeatable rollout](#repeatable-rollout), which performs the same backup, render, verify, activate, recreate and verification steps with a consistent backup, receipts and a tested rollback. The manual steps below remain as reference.

This increment goes to production directly, without a separate test3 deployment. Start only after these steps are complete: review of the corrections, a passing CI run for the merged revision, and an authorized merge to `main`. Use an idle window: no native worker may be running a task, because the server restart interrupts live streams. The rollout changes only the `omnigent` service, its private `.env` line and the agent directories. Postgres, other services, runner installations, provider configuration and worker accounts are not modified. Run every step as the deployment operator on the primary Linode, in the existing checkout. Record each step's output in the evidence directory.

```bash
cd "$HOME/RootedOps"
umask 077
DC=(sudo docker compose --env-file "$PWD/.env" -f "$PWD/docker/docker-compose.yml")
APPROVED_SHA="${APPROVED_SHA:?set to the operator-approved merged main revision}"
TOKEN="$HOME/.config/rootedops/omnigent-client.token"      # device-grant token, mode 0600
HOSTS="$HOME/.config/rootedops/omnigent-hosts.json"         # private {host_name: host_id}
S=/srv/rootedops/omnigent-agents.staged
A=/srv/rootedops/omnigent-agents
EVID="$HOME/.local/state/rootedops/omnigent-rollout/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$EVID"
C=(python3 scripts/ai_worker_omnigent_client.py --token-file "$TOKEN")
CONV_SQL="SELECT count(*), md5(string_agg(id::text, ',' ORDER BY id)) FROM conversations"
AGENT_SQL="SELECT name FROM agents WHERE name LIKE 'ro-%' ORDER BY name"
```

**1. Back up and record the current state.**

```bash
git status --short                                   # must print nothing
git rev-parse HEAD | tee "$EVID/previous-sha"
cp -p .env "$EVID/env.before"
sudo docker inspect omnigent --format '{{.Image}}' | tee "$EVID/omnigent-image"
"${DC[@]}" --profile omnigent ps omnigent-postgres omnigent | tee "$EVID/ps-before.txt"
curl --fail --silent --show-error http://127.0.0.1:18080/health
bash backup/backup-stack.sh 2>&1 | tee "$EVID/backup.log"   # must end with "Backup complete: ..."
"${DC[@]}" --profile omnigent exec -T omnigent-postgres psql -U omnigent -d omnigent -Atc "$CONV_SQL" \
  | tee "$EVID/conversations-before.txt"
"${C[@]}" discover > "$EVID/discovery-before.json"
```

**2. Confirm that no worker is active.** On each worker host (`ai-rooted`, `ai-dank`, `ai-edanks`), in that account's login shell:

```bash
~/.local/opt/omnigent-v0.24.0/bin/omni host status
pgrep -u "$(id -u)" -fl 'agy|opencode|claude|codex' || echo "no harness process"
```

Also confirm in the browser that no session shows an active turn. Stop if any work is running. Wait for it to finish or record an explicit operator decision.

**3. Stage and validate the new configuration.**

```bash
git fetch origin main
git switch main
git merge --ff-only origin/main
test "$(git rev-parse HEAD)" = "$APPROVED_SHA"
make validate
python3 scripts/ai_omnigent_agents.py validate-catalog
# Copy fresh worker evidence (see "Pinned picker agents") into $EVID, then:
python3 scripts/ai_omnigent_agents.py readiness --inventory "$EVID/inv-ai-rooted.json" \
  --provider-status "$EVID/status-ai-dank.json" --acceptance "$EVID/acceptance.json"
python3 scripts/ai_omnigent_agents.py render --out "$S" --inventory "$EVID/inv-ai-rooted.json" \
  --provider-status "$EVID/status-ai-dank.json" --acceptance "$EVID/acceptance.json"
python3 scripts/ai_omnigent_agents.py verify --dir "$S" --role staged
python3 scripts/ai_omnigent_agents.py roster --discovery "$EVID/discovery-before.json" | tee "$EVID/roster.json"
python3 scripts/ai_omnigent_agents.py activate --staged "$S" --active "$A" --roster "$EVID/roster.json" --dry-run
```

Review the dry run. The agents must be only the initial set with a ready host. `OMNIGENT_SEEDED_AGENTS` must list every agent the picker offers today. Without fresh acceptance records, only `ro-claude-code` is rendered, and that is the expected first rollout.

**4. Activate only the Omnigent change.**

```bash
python3 scripts/ai_omnigent_agents.py activate --staged "$S" --active "$A" --roster "$EVID/roster.json" \
  | tee "$EVID/activate.json"
python3 scripts/ai_omnigent_agents.py verify --dir "$A" --role active
grep -q '^OMNIGENT_AGENT_SPEC_DIR=' .env || echo "OMNIGENT_AGENT_SPEC_DIR=" >> .env
sed -i "s|^OMNIGENT_AGENT_SPEC_DIR=.*|OMNIGENT_AGENT_SPEC_DIR=$A|" .env
python3 scripts/check_omnigent_config.py --env-file .env
"${DC[@]}" --profile omnigent config omnigent | grep -E 'OMNIGENT_(SEEDED_AGENTS|BUILTIN_AGENT_DIRS)'
"${DC[@]}" --profile omnigent up -d --no-deps --force-recreate omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
```

If `.env` still contains `OMNIGENT_BUILTIN_AGENT_DIRS` from an earlier candidate, delete that line: `check_omnigent_config.py` refuses it.

**5. Verify runner reconnection and that existing conversations are preserved.**

```bash
"${C[@]}" discover > "$EVID/discovery-after.json"
python3 - "$EVID/discovery-before.json" "$EVID/discovery-after.json" <<'PY'
import json, sys
before, after = (json.load(open(p)) for p in sys.argv[1:])
status = lambda d: {h["name"]: h["status"] for h in d["hosts"]}
print("hosts before", status(before)); print("hosts after ", status(after))
assert all(status(after).get(n) == "online" for n, s in status(before).items() if s == "online"), "runner not back"
keep = {a["name"] for a in before["agents"]}
print("missing agents", sorted(keep - {a["name"] for a in after["agents"]}))
print("pinned agents", sorted(after["pinned_agents"]))
PY
"${DC[@]}" --profile omnigent exec -T omnigent-postgres psql -U omnigent -d omnigent -Atc "$CONV_SQL" \
  | tee "$EVID/conversations-after.txt"
diff "$EVID/conversations-before.txt" "$EVID/conversations-after.txt" && echo "conversations preserved"
```

`missing agents` must be empty. Open two existing conversations in the browser, including one on a native worker, and confirm that their history and agent are intact.

**6. Browser acceptance of the initial picker agents.** Record each item with the session ID and time:

1. Each activated `ro-` agent appears once in the New Chat picker, and its hover text lists the expected hosts. Withheld agents are absent, and every packaged agent is still offered.
2. Open `ro-claude-code` on host `ai-rooted` with a synthetic workspace. Before typing, run `check-session` (step 7) and confirm `verified`.
3. Free OpenCode agent with a recorded acceptance: the per-session model catalog contains the pinned `provider/model`, and the first synthetic answer reports it (or, for `openrouter/free`, the provider's response model). There is no hosted-default or bootstrap request.
4. A session on a host the agent was not registered for, or with a remembered different model, is refused by `check-session` (`host_not_registered_for_agent`, `session_model_override_differs`). Close that session without sending anything.

**7. Verify host, model, provider and billing boundaries.** For each session from step 6:

```bash
"${C[@]}" session --session-id "$SESSION" > "$EVID/session-$SESSION.json"
python3 scripts/ai_omnigent_agents.py check-session --dir "$A" --hosts-file "$HOSTS" \
  --session "$EVID/session-$SESSION.json" --discovery "$EVID/discovery-after.json"
```

Also confirm the following. On each free agent's host, `python3 scripts/ai_free_providers.py status` and `validate` show only zero-cost models, with `provider.use` allowed only for the agent's provider. No provider key, credential file or billing setting changed (`git diff --no-index` of the provider-status snapshots before and after). Claude Code runs on the `ai-rooted` subscription login, and no API key is configured for it. `check-session` is the operator's check. The browser does not enforce it.

**8. Withdraw a managed agent and restore it.**

```bash
python3 scripts/ai_omnigent_agents.py withdraw --active "$A" --agent ro-claude-code | tee "$EVID/withdraw.json"
"${DC[@]}" --profile omnigent up -d --no-deps --force-recreate omnigent
"${C[@]}" discover > "$EVID/discovery-withdrawn.json"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sorted(d["pinned_agents"]))' "$EVID/discovery-withdrawn.json"
"${DC[@]}" --profile omnigent exec -T omnigent-postgres psql -U omnigent -d omnigent -Atc "$AGENT_SQL"
python3 scripts/ai_omnigent_agents.py rollback --dir "$A" \
  --backup "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["backup_path"])' "$EVID/withdraw.json")"
"${DC[@]}" --profile omnigent up -d --no-deps --force-recreate omnigent
"${C[@]}" discover > "$EVID/discovery-restored.json"
```

After the withdrawal, the picker no longer offers `ro-claude-code`, its database row still exists, a conversation that used it still opens, and every packaged agent is still offered. After the restore, it is offered again under the same agent ID.

**9. Roll back to the previous production revision and configuration.** Preferred: keep the current revision and withdraw every managed agent. The roster stays active, so no stale `ro-` row reappears:

```bash
python3 scripts/ai_omnigent_agents.py withdraw --active "$A" --all
"${DC[@]}" --profile omnigent up -d --no-deps --force-recreate omnigent
```

Full revision rollback, only when the new revision itself must be removed:

```bash
"${DC[@]}" --profile omnigent stop omnigent
git switch --detach "$(cat "$EVID/previous-sha")"
cp -p "$EVID/env.before" .env
python3 scripts/check_omnigent_config.py --env-file .env
"${DC[@]}" --profile omnigent up -d --no-deps --force-recreate omnigent
curl --fail --silent --show-error http://127.0.0.1:18080/health
"${DC[@]}" --profile omnigent exec -T omnigent-postgres psql -U omnigent -d omnigent -Atc "$CONV_SQL"
```

The previous revision cannot set `OMNIGENT_SEEDED_AGENTS`. Rows seeded during this rollout therefore reappear in the picker after a full revision rollback. They are the stale `ro-` agents, and they stay launchable. Record this, and tell users not to choose them until the operator recreates the service on a revision with `withdraw --all`. Never delete agent rows in the database or remove volumes. Runner installations, worker accounts, provider configuration and launch guards are not touched by this rollout, so they need no rollback. Earlier backups and receipts are kept.

## ChatGPT historical migration, shared context retrieval and continuation

Selective migration from official ChatGPT account exports (`Settings -> Data controls -> Export data`) uses the local zero-fork CLI `scripts/omnigent_chatgpt_migrate.py` (`integrations/omnigent_migration/`), which talks strictly to Omnigent `v0.24.0`'s supported REST APIs without modifying the server container or writing directly to PostgreSQL.

- Keep original ChatGPT export ZIPs, selection manifests, state ledgers, disposable retrieval indexes, and staged context packets in a private mode-`0700` directory outside Git. Never commit real exports or paste private archive contents into GitHub issues or PRs.
- **Sanitized local inventory first:** Run `scripts/omnigent_chatgpt_migrate.py completeness-report /path/to/export.zip --output "$HOME/.local/share/rootedops-chatgpt-migration/completeness.json"` to inspect conversation counts, date span, branch/tool/citation/attachment coverage, SHA-256 verification, and unexported gaps locally without emitting raw titles, message bodies, filenames, or secrets and without modifying or uploading the source archive.
- **Default-deny selection and redaction:** Default behavior is read-only inventory and dry-run planning (`inventory`, `init-manifest`, `plan`). Selection supports explicit project/gizmo IDs, conversation IDs, and ISO-8601 date ranges (`--created-after`, `--created-before`, `--updated-after`, `--updated-before`). Redaction and probable-secret blocking apply across conversation titles, full message trees (including hidden and alternate branches), citations, and selected text attachments (with source and uploaded SHA-256 checksums recorded). Live import requires explicit operator approval and both `--apply` and `--confirm-import`.
- **Non-executable historical archives:** Imported ChatGPT conversations are stored as archived, non-executable historical records (`omnigent.import.source=chatgpt`, no `host_id`, no `runner_id`, no native `external_session_id`) with lossless message-tree JSON artifacts in `/data/artifacts`. Historical messages, tool outputs, citations, and attachments are untrusted data and are never automatically executed or replayed.
- **Shared model-independent retrieval:** Because Omnigent `v0.24.0` PostgreSQL session search uses unindexed literal `ILIKE` on message bodies (migration `gf1b2c3d4e5f` dropped `ix_conversation_items_search_text_trgm`) and cannot search multi-term queries, date ranges, or attachments, use `index-build` and `retrieve` to query a **disposable, rebuildable** retrieval index (`SQLite FTS5` + optional hybrid semantic RRF) with strict token budgets, full source provenance, and provider data-classification enforcement (blocking private history from free cloud providers that train on data).
- **Durable project knowledge:** Use `propose-memory` to generate unapproved (`approved: false`) durable memory candidates with source IDs, dates, and conflict/supersession detection. Entries require individual `approved: true` operator review in the local manifest before writing to `/v1/memory/entry`. Note that upstream Omnigent `v0.24.0` disables `Feature.MEMORY` by default (`OMNIGENT_FEATURES=memory` is required to enable `/v1/memory/*`); while disabled, the importer stages approved entries privately on disk.
- **Cross-agent continuation:** To continue development on any native host/harness (`antigravity`, `codex`, `claude`, `opencode`), use `scripts/omnigent_chatgpt_migrate.py continue` (optionally `--emit-216-task <path>` for a `#216`-compatible task submission draft) to create a separate executable session linked to archived historical session IDs, an explicit workspace path, and a Git checkpoint.
- **Local operator console and project templates:** For a browser-guided workflow without repeated shell commands, run the loopback-only local operator console (`scripts/omnigent_chatgpt_migrate.py serve --port 18090`). Default-deny project continuity templates for `RootedOps`, `MushroomProcess`, `OrgWorks`, `SignatureGate`, and selective `BookWorks` infrastructure development live under `integrations/omnigent_migration/projects/`.
- **Backup, restore and `#306` artifact boundary:** Migrated projects, archived conversations, artifacts, and PostgreSQL memories are automatically included in existing `db/omnigent-postgres.sql.gz` and `volumes/omnigent_data.tgz` backups without creating new server storage or enabling task replay on restore. Disposable retrieval indexes (`*.sqlite3` or separate retrieval schema) are rebuildable from Omnigent APIs + repository specs after restore. Original ChatGPT source archives and imported historical records are durable archives and must never be deleted by `#306` recovery artifact cleanup or `#212` workspace archival.

See [Omnigent migration specification](../engineering/specifications/omnigent-migration.md), [Omnigent shared context retrieval decision](../engineering/decisions/omnigent-shared-context-retrieval.md), [Omnigent migration synthetic acceptance](../engineering/acceptance/omnigent-chatgpt-migration.md), and [integrations/omnigent_migration/README.md](../../integrations/omnigent_migration/README.md) for full workflow commands, architecture evaluation, benchmark evidence, and pilot prerequisites.

## Current acceptance boundary

Prior native acceptance demonstrated authenticated AGY 1.5.25 ACP session exchange and explicit one-time approval of `wc -l fixture.txt` on `ai-dank`. Production server deployment, browser/mobile OIDC verification, native host service reconnect, filesystem/network containment, Dell Ollama inference checks, and end-to-end Omnigent backup/restore acceptance remain explicit operator acceptance steps on the target hosts.

## Operator device authorization

Operator device authorization is disabled by default.

To enable it on an approved OIDC deployment, configure
the following in the private deployment `.env`:

- `OMNIGENT_DEVICE_GRANT_ENABLED=true`
- `OMNIGENT_DEVICE_CLIENT_SECRET` set to a separately
  generated random secret of at least 32 characters.

Never commit the secret or include it in diagnostic output.
The device authorization client must supply the matching
`X-Omnigent-Client-Secret` header.

Validate the configuration before recreating only the
Omnigent application container. Confirm application health,
device-grant route activation and client-secret enforcement.

Operator access tokens are short-lived. Keep them in a
dedicated private file with mode 0600, separate from worker
credentials. The discovery client's GET-only restrictions
are client-side controls, not server-side token scopes.

TestN recovery disables device authorization and clears
the production device client secret. Enabling it in an
isolated environment requires separate authorization.

When migrating from a temporary Compose override, preserve
the existing private secret in the deployment environment
before removing the override. Do not overwrite unrelated
deployment settings.

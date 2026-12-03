# Full-stack clean-Linode rehearsal — issue #22

This is the full-stack procedure. The deliberately smaller commerce procedure in
`test-environment-restore.md` is unchanged. Run from a fresh Ubuntu 24.04 Linode
and a clean checkout in your own sudo-enabled user's home directory. No `/opt`
path or particular username is assumed. Do not run this against production.

## Prepare a new host

```bash
cd ~
git clone https://github.com/RayzorDuff/RootedOps.git
cd RootedOps
sudo bash linode_bootstrap.sh
sudo python3 scripts/host_recovery.py validate "$PWD/.test-deployment"
```

Bootstrap prompts for a hostname suffix before installing packages. Accept the default prompt for `-test`, or answer `n` to enter `-test2` for a second rehearsal or leave the next prompt blank for an **empty suffix** (unsuffixed hostnames). Unsuffixed names do not disable test isolation, and this procedure is **not** a production deployment procedure. The chosen suffix is saved in the private deployment receipt and used for generated service URLs, live DNS validation, NGINX vhosts and TLS certificates. Create matching Cloudflare records before the DNS/publish phase.

Bootstrap installs Docker/Compose, NGINX/Certbot, rclone, OpenSSL and Python/YAML.
It generates `.test-deployment/.env` and a root `.env` symlink, with private
permissions and distinct local secrets. Existing runtime `.env` or deployment
directories cause refusal; credentials are never replaced. The caller regains
ownership after sudo. The generated Compose files resolve paths from this exact
checkout. Minecraft is explicitly excluded. All other core services, both
WordPress projects, Tymeslot and pinned upstream Rallly are included.

All Docker ports bind to loopback. Networks are internal, so restored services
cannot send production email, payments, OAuth callbacks or webhooks. A local
Mailpit SMTP sink is included; it is not a delivery account. A temporary
self-signed **test-only** Documenso signing certificate is generated. It must
never be used for production documents. Core/HRMS/ESS build arguments remain
operator-selectable; ERP initialization installs the commerce application too.

`validate` checks Compose interpolation (without printing secrets), boolean env
formats, duplicate/occupied ports and missing bind files. `start` builds first,
waits for ERP MariaDB health, initializes its app volume/config/site in order,
then starts the independent projects. This is a large workload; the existing
4 GiB commerce host is not evidence that the whole stack fits or builds reliably.
Use a disposable host with capacity for concurrent databases, Appsmith and builds.

For **fresh empty deployment acceptance A**:

```bash
sudo python3 scripts/host_recovery.py start "$PWD/.test-deployment"
sudo python3 scripts/host_recovery.py status "$PWD/.test-deployment"
```

Do not run `start` first if you intend to restore data: restore refuses existing
containers/volumes. Generated `receipt.json`, `README.txt` and
`startup-receipt.json` identify source revisions, project states and remaining
operator checks. After restart/reboot, rerun `status` and compare the inventory.
A successful CLI exit is not application acceptance: verify authenticated setup,
HTTP responses, database contents and reboot behavior for every service.

### Optional native Codex operator tooling

For a fresh operator-managed test Linode, bootstrap can also install Node.js,
npm, tmux and the reviewed Codex CLI version:

```bash
sudo bash linode_bootstrap.sh "$PWD/.test-deployment" --with-codex
```

The flag is opt-in; omit it for offline guest preparation and unattended
recovery targets. New host installations use official checksum-pinned Node
24.23.0 (Krypton LTS, supported through April 2028), bundled npm 11.21.3 and
locked `@openai/codex@0.172.0` including its platform-package integrity hashes.
Root installs prerequisites/tmux only. Node/npm/Codex installation and version
execution run as the invoking non-root operator, under a private versioned
`$HOME/.local/share/rootedops-native-tools` prefix and managed `$HOME/.local/bin`
wrappers. Bash profiles receive an idempotent PATH block; an existing tmux
server still retains its earlier environment, so open a new login shell/socket.

The optional package path waits for dpkg locks and boundedly retries only an
apt **index-lock acquisition** failure. It never deletes locks or kills package
owners. The installer serializes user-local installation, verifies artifacts and
versions before publication, preserves failures privately and refuses to replace
unmanaged local tools. Repeat installation verifies the existing bundle. No
sign-in, token copying, sudoers or sandbox/approval changes are performed.

[Native operator acceptance](native-codex-operator-acceptance.md) records official
sources, fresh Ubuntu non-root CI, known Test3 behavior and the small remaining
interactive procedure. Historical Test3 used Node18.19.1/npm9.2.0 successfully,
but Node18 is upstream EOL and is not the new bootstrap default. CI does not
establish initial interactive authentication or future approval behavior. Do not
rerun full bootstrap on an already restored host just to install tooling.

Start the operator session from the repository:

```bash
cd ~/RootedOps
tmux new -s rootedops-recovery
codex
```

Authenticate interactively as the operator. Detach tmux with Ctrl-b d and
reattach with `tmux attach -t rootedops-recovery`. Retain normal sandbox and
approval controls. Do not expose private recovery files, raw logs or credentials
to model inputs; use sanitized diagnostic summaries. Do not enable guest
networking for Codex. Update the pinned version through a reviewed change.
Do not rerun full bootstrap on an already restored host just to install tooling.

Codex authentication and GitHub write authentication are separate. Check
`codex login status` locally and verify the intended GitHub write channel before
publishing. Test3 had working Codex login and GitHub connector publication.
Native HTTPS Git publishing lacked a GitHub credential.

On December 1, Test3 ran Node 18.19.1, npm 9.2.0, tmux 3.4 and Codex CLI
0.172.0. The pinned npm package declares Node >=16 and published the Linux x64
binary package. Two installs in the same separate operator-owned prefix and
execution in a detached tmux session each returned CLI version 0.172.0.
`bash -n` validated the bootstrap script. That historical run did not validate the new installer. The new fresh-user
Ubuntu CI and synthetic package-lock contention tests cover repository-side
installation; initial interactive sign-in and a complete new-host Linode
bootstrap remain separately scoped operator observations.

The earlier resumed native conversation repeatedly requested command approvals
with Full Access and ask-for-approval never selected. In the fresh December 1
conversation, routine commands, authorized noninteractive sudo and the offline
guest-agent validator ran without interactive Codex approvals. A recursive
cleanup command was rejected by the runtime. This observation covers the fresh
conversation and does not establish the cause of the earlier behavior or the
behavior of a future resume. Keep the bootstrap approval defaults.

### Persistent native recovery sessions

On the authorized Test3 host, start the terminal with
`tmux new -s rootedops-recovery` and reattach it with
`tmux attach -t rootedops-recovery`. Confirm Node.js, npm, the pinned Codex
CLI and tmux are available as the operator. Confirm Codex authentication
and Git write access independently. Test3 used the connected GitHub
publication channel because native HTTPS Git lacked write authentication.
Keep private evidence on the host, and publish reviewed summaries only.

Use a persistent native process for work that must survive a terminal
disconnect. Before starting it, check the exact host, VM, image and input
identities, isolation, available RAM and disk, and any existing controller.
An exclusive start marker or lock prevents duplicate execution. Store host
and guest PIDs, target identifiers, UTC timestamps, and a named stage in
private machine-readable files. Capture full diagnostics in an owner-only
directory. A completion receipt should record the exact exit status or signal,
the failed stage if applicable, and each acceptance assertion. Write it
atomically after the corresponding process has exited.

On reconnect, inspect the existing controller and guest receipts first.
A vanished terminal or missing result does not authorize relaunching a
stage. If a process failed, preserve its logs, disks and markers. Verify
the completed prerequisites and the first unapplied step before selecting
a bounded continuation. Keep data restoration, application checks, input
checksum checks and graceful shutdown as distinct receipts. A follow-on
controller may advance only after the matching prerequisite receipts pass.
On Test3, this kept Candidate B stopped after Candidate C failed and kept
host reboot gated while recovery was active.

Software-emulated guests can spend hours loading images and minutes
validating archives. Confirm progress using phase receipts, PID state and
bounded read-only probes. Use measured host resources to sequence heavy
guests. In the Test3 rehearsal, MariaDB's temporary startup exceeded the
stock wait before credential setup. A restart then reported healthy while
root authentication still failed. The approved isolated retry preserves
the failed volume, uses the exact pinned image on a separate volume with
a longer startup allowance, and requires an authenticated readiness check
before SQL import. Keep this recovery adjustment scoped to the guest.
No fresh bootstrap, approval override, or host reboot is needed to recover
the terminal connection.

### Private first-run access

On the deployment host, use the generated Compose project to locate the
Appsmith container's address on its internal network. Some Docker installs
do not activate the host-side port mapping for an internal network, even if
Compose lists it in the configuration.

```bash
deployment="$PWD/.test-deployment"
core=(sudo docker compose --env-file "$deployment/.env" -f "$deployment/core.yml")
appsmith_container=$("${core[@]}" ps -q appsmith)
sudo docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$appsmith_container"
```

From your workstation, forward a local-only port to the returned container
address using the Linode as the SSH endpoint.

```bash
ssh -N -L 127.0.0.1:18080:APPSMITH_CONTAINER_IP:80 SSH_USER@TEST_LINODE_IP
```

Open `http://127.0.0.1:18080` to claim the Appsmith account. For n8n or NocoDB,
look up the corresponding service address and use container port `5678` or
`8080`. Repeat the lookup after recreating a container. Confirm the
intended upstream responds before running public HTTPS acceptance.

## Correcting an uninitialized test deployment

Do not rerun bootstrap to change a suffix. Use the supported regeneration
operation before image preparation/restoration:

```bash
sudo python3 scripts/host_recovery.py regenerate "$PWD/.test-deployment" --hostname-suffix=-test3
```

This requires a marked test deployment with a nonempty previous suffix and no
containers (including stopped ones), volumes, startup/restore markers or image
preparation receipt. A production runtime `.env` is refused. The repository
`.env` may be absent or a symlink to this deployment, including a dangling link
left by an interrupted operation. Previous private configuration is retained in
an adjacent `-prior-...` directory. Failed attempts retain diagnostics privately
and roll back configuration; a journal permits retry after an interrupted swap.
No services start. Compose validation must pass before success is reported.
Keep all archived configuration private; never add it to Git.

Bootstrap creates the pinned Rallly checkout as the invoking sudo user and
repairs ownership only within an existing upstream checkout. It does not add
Git safe.directory exceptions. Regeneration retains the original deployment
owner, including when invoked through sudo.

## Full backup restore acceptance B

Download the **complete** timestamp directory using the Unix account with the
configured rclone remote, before running privileged recovery. Example:

```bash
install -d -m 700 "$HOME/restore-input"
# Substitute the selected real timestamp. Do not merge snapshots.
rclone copy signaturegate-gdrive-free:SignatureGateBackups/rootedops/SELECTED_TIMESTAMP "$HOME/restore-input"
cd "$HOME/restore-input"
sha256sum --check SHA256SUMS
cd "$HOME/RootedOps"
```

Keep `db/`, `volumes/`, `bind_mounts/`, `meta/.env` and `SHA256SUMS` together.
Do not source a backup `.env` into a shell. Recovery parses it literally and
copies only required encryption keys, not production API/SMTP/OAuth credentials.
The Authentik secret key, MailFlow encryption/session keys, original Frappe site encryption key, n8n encryption key, Appsmith encryption
material, Rallly storage keys and Tymeslot data encryption key must survive.

A full recovery now requires a **format-2 nightly snapshot** produced by the
repaired `backup/backup-stack.sh`. Its checksummed `meta/recovery-bundle.json`
identifies installed groups, every required payload, actual mounts and immutable
runtime image IDs, platforms and recovery methods. Published images use verified
immutable registry digests; their bytes are omitted. The optional
`images/runtime-images.tar.gz` contains only required local/custom images with
no verified published source, such as locally built ERPNext/Documenso. No separate manual image
export, floating-tag rebuild or `IMAGE_COMPATIBILITY_REVIEWED` marker substitutes
for this bundle. Older snapshots remain available for explicitly scoped subset
recovery; they cannot prove complete full-stack acceptance.

Review the inventory and `meta/frappe-app-versions.txt`, then load and verify the
public digests and necessary custom images and pin the **generated isolated**
Compose files. This step starts
no containers and preserves their internal networks, loopback ports and generated
test credentials. The source ERP backend image also supplies the initializer and
bootstrap services. Source groups explicitly recorded as not installed remain
behind an inactive profile, rather than becoming misleading fresh installations.

```bash
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --prepare-images
sudo python3 scripts/host_recovery.py validate "$PWD/.test-deployment"
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --source-site erp.danks.store --check-only
sudo python3 scripts/full_restore.py "$PWD/.test-deployment" "$HOME/restore-input" --source-site erp.danks.store
```

Image preparation verifies snapshot checksums/completeness, pulls pinned public
images, loads only the archived custom bytes, checks exact local IDs and removes
floating builds from restored runtime
services and sets `pull_policy: never`. Its private receipt binds source inventory
to the generated Compose files. Restore refuses missing service payloads even when
a hand-edited SHA256SUMS would otherwise pass. Source bind mounts (including Board
supplements and LibreChat configuration) are restored into private local quarantine
and remounted there; original external paths are not contacted. The production
Documenso signing certificate/passphrase stay archived and the generated TEST-only
certificate/passphrase remain active in the test configuration.

See [nightly-recovery-bundle.md](nightly-recovery-bundle.md) for the producer-side
repair, maintenance pause, image selection/size report and operator rerun.

Replace `--source-site` with the actual site directory in `erpnext_sites.tgz`.
Restoration requires a fresh project, checksum verification, safe/nonempty archive
validation and an exact-image preparation receipt. Unknown volume/database archives
fail instead of being silently skipped. A `RESTORE_STARTED` marker prevents
silent retry after failure; inspect partial state and use a fresh environment.

The restorer maps original archive names into isolated destination projects.
PostgreSQL logical dumps stop on errors. MariaDB restores only the application
DB, retaining fresh system users; production MariaDB system accounts are never
imported. ERP gets the test hostname and maintenance/scheduler pause. Rallly's
raw cluster retains its PostgreSQL major and original encryption/storage keys.
Authentik and MailFlow logical databases use their fixed Compose database identities,
with PostgreSQL errors stopping restoration and COPY table counts checked. Authentik
data and certificate volumes retain signing/media state; optional empty directories
and the exact media symlink follow the producer's existing archive validator.
Missing original Authentik or MailFlow encryption/session keys refuse recovery
before creating the restore marker. Both optional service networks remain internal,
and explicit database targeting leaves their application servers/workers stopped.
Appsmith/n8n/NocoDB, WordPress, scheduling and any backed-up LibreChat volumes are
mapped. Bind archives are retained privately; production NGINX is **not**
installed. Production Documenso signing material stays quarantined; Listmonk uploads and
other runtime bind payloads are remapped to restored private paths. Historical Grav/Minecraft data is retained, not started.

For read-only data acceptance while restored application writers remain stopped:

```bash
sudo python3 scripts/recovery_acceptance.py "$PWD/.test-deployment" "$HOME/restore-input" \
  --source-site erp.danks.store --volumes --report "$HOME/PRIVATE_EVIDENCE/data-acceptance.json"
```

This checks original recovery keys without displaying them, exact image/platform
identities, native MariaDB table row counts, original ERP encryption/database
identity, and optionally exact regular-file bytes/symlinks in restored archive
volumes and quarantined runtime binds. ERP sites are deliberately renamed and
placed in maintenance; that tree receives semantic key/identity checks instead
of an inaccurate whole-tree equality claim. The report path must be new and is
written privately. Database rows, credentials and document contents are never
printed. These checks do not replace application/security acceptance.

Applications remain stopped after recovery. `restore-receipt.json` lists recovered
archives. This is deliberate: **do not run the fresh-install `start` command after
restoring production data**, because it starts workers and scheduling.

Rallly uses the local Mailpit service on port 1025 without SMTP authentication.
Leave both `SMTP_USER` and `SMTP_PWD` absent from the generated Rallly
`.env`. An older generated configuration with only `SMTP_USER` set causes
Rallly to fail environment validation and return HTTP 500. For an existing test
deployment, remove both fields and recreate only the Rallly web container.

Before launching restored apps, inspect/repoint Appsmith/NocoDB datasource URLs,
disable all n8n workflows with its version-matched CLI, disable ERP outbound email,
webhooks and scheduled jobs, and rewrite each WordPress `home`/`siteurl` plus
serialized internal URLs using its matching WP-CLI. Review embedded production
widgets/callbacks. Restore routes only to the local test databases. Keep all
networks internal throughout the rehearsal. Start only the reviewed services with
the generated Compose files; leave ERP workers/scheduler stopped until verified.
Record SQL/table counts, app record counts, authenticated UI checks, a second
backup/restore round-trip and a host reboot under #22.

Earlier migration-only archives and the November 10 pre-repair snapshot cannot
prove complete full-stack recovery. Use the repaired nightly job and a new
format-2 snapshot. Installed LibreChat/WordPress/scheduling groups require their
complete data; an empty fresh install cannot substitute for a missing payload.

## DNS and HTTPS

Generate new test hostnames under `dankmushrooms.net` and `rootedpsyche.org`.
The `-test3` rehearsal uses `172.234.222.160`; verify live A/AAAA resolution
before any TLS request. Existing production hostnames, ERP site directories and
historical integration identities are separate and must remain intact.

- dankmushrooms.net: `auth-test3`, `appsmith-test3`, `erp-test3`, `n8n-test3`,
  `nocodb-test3`, `documenso-test3`, `listmonk-test3`, `ai-test3`, `kids-ai-test3`,
  `qr-test3`, `shop-test3`, `mail-test3`.
- rootedpsyche.org: `www-test3`, `schedule-test3`, `poll-test3`.

The operator also prepared `mushroomprocess-test3.dankmushrooms.net` and
`signaturegate-test3.rootedpsyche.org`. Their application ingress needs review;
these are not automatically published by the full-stack vhost publisher.
Check those two DNS records separately. Correct `nocodb-teest3` to `nocodb-test3`
if the live record still has the earlier typo. Do not create new danks.store records.

```bash
python3 scripts/host_recovery.py dns --deployment "$PWD/.test-deployment" --expected-ip 172.234.222.160 --live
```

Keep restored production data behind SSH tunnels. `publish` is a separate
operator action after access-control acceptance; it installs public vhosts and
requests certificates. Claimed initial accounts alone do not prove safe access
to restored production data. No DNS changes are made by the scripts.

## External accounts and keys

Missing external keys do not grant production access or enable outbound jobs:

| Integration | Operator action after local service validation |
| --- | --- |
| n8n, Appsmith, NocoDB, WordPress | Claim/restore administrator accounts over SSH tunnels; create test API tokens in the application's account settings; repoint datasources to test service names. |
| ERPNext | Administrator password is in the private generated `.env`; configure companies and dedicated integration user/API credentials only after restore review. |
| LibreChat | Enable registration locally only while claiming the first account, then disable it. Obtain an OpenRouter server API key from its account console if cloud inference is desired; no inference works without it. GitHub MCP needs a separately scoped read-only token. |
| SMTP | Fresh tests use a local sink. Real delivery needs provider SMTP credentials; Gmail uses a separately labeled app password. Never copy production SMTP into the rehearsal. |
| Tymeslot/Rallly OAuth | Create test Google OAuth clients and register the exact test callback URLs from `doc/SCHEDULING.md`; do not reuse production authorization grants. |
| Documenso | Claim admin through the version's documented admin setup, review test certificate and email routing. Signing links/delivery and legal signatures require separate acceptance. |
| Clover/Ecwid | Merchant/store API credentials come from their account consoles. Keep them absent here. Clover remains the immediate live gateway; no Moov implementation or merchant changes. |
| rclone | Configure the intended user's remote with `rclone config`; sudo may use a different configuration. Securely download the selected snapshot, then verify checksums locally. |

## Acceptance record

Automated checks validate generation, isolation, secret formats, source recovery,
Compose configuration and native PostgreSQL/MariaDB smoke checks. They do not
prove a complete restored production stack. Issue #22 owns the manual clean-host
acceptance and is the shared restore gate for #11/#17/#20. Keep it open until
service/data checks, outbound isolation, reboot and round-trip results are recorded.

## Commerce-only restore scope

When using a complete verified snapshot for the ecommerce rehearsal, keep the
already prepared `.test-deployment` and pass explicit `--components` to
`scripts/full_restore.py`. Supported selections are `mushroomprocess`, `erpnext`,
`appsmith`, `n8n` and `dank-wordpress`; the default without this flag remains full
recovery. `--check-only` runs all prerequisites without creating volumes or markers.
See `commerce-staging-handoff.md` for the current owner-selected scope/commands.

Partial restoration does not satisfy this document's full-stack #22 acceptance.
Selected ERP recovery excludes production Redis data and logs. Unselected volumes,
binds, databases and secrets remain untouched. Wait for backup transfer completion,
verify the full manifest and app/image compatibility, and leave restored apps stopped
until production callbacks/credentials/workflows are disabled and targets rebound.

Selected restores do not parse a production env file. Use a private `--key-file`
containing exactly the chosen Appsmith/n8n encryption keys if those volumes are
selected. MP/ERP need no separate source env. Explicit
`--allow-removed-secret-metadata` permits only operator-removed meta/.env and the
Rallly env archive to be absent; all other original hashes and selected payloads
remain mandatory and the original manifest is preserved. Full recovery retains
its complete-snapshot requirements. See the handoff for examples and scope limits.

## Internal service routing (production and test deployments)

Use Docker Compose service DNS and container ports for **server-to-server calls** between RootedOps services on the same Compose network. Do not route those requests through the public NGINX hostname or another deployment's `-test` host. Public HTTPS addresses remain necessary for browser navigation, OAuth redirects, webhook ingress, email links, and Appsmith page links. Never indiscriminately rewrite all URLs.

| Calling service | Internal destination | Public-facing counterpart |
| --- | --- | --- |
| n8n to NocoDB API | `http://nocodb:8080` | `NC_PUBLIC_URL` for browser links |
| n8n to Documenso API | `http://documenso:3000` | `DOCUMENSO_PUBLIC_URL` for users/callbacks |
| n8n to Listmonk API | `http://listmonk:9000` (`LISTMONK_API_BASE_URL`) | `LISTMONK_PUBLIC_URL` for email/user links |
| n8n to ERPNext API | `http://erpnext-backend:8000` (`ERPNEXT_INTERNAL_URL`) | `ERPNEXT_PUBLIC_URL` |
| Appsmith to n8n | `http://n8n:5678` for server-executed API datasources | `WEBHOOK_URL`/editor URL for external callbacks/browser links |

Appsmith API datasources, n8n workflow nodes and credentials can store URLs **in restored application data**, not in Compose environment variables. An environment-level change does **not** rewrite them. Inventory those saved destinations, classify whether a request executes server-side or in the browser, and migrate only same-network API requests. Preserve query strings, credentials, workflow IDs and public callback/link URLs. If services are in distinct Compose projects or networks, DNS service names alone will not resolve; explicitly provision and validate a dedicated shared internal network before using them. No automatic production migration or test2 application startup is authorized by these defaults.

For test2, update only generated `.test-deployment/core.yml` n8n server-side URL values after recording a private backup. Validate Compose and the internal network, audit restored Appsmith/n8n connections, and keep background automation disabled during acceptance.

## Test2 scheduling restore closeout (2026-11-03)

The clean-Linode test2 exercise used the original 2026-10-30 02:30:01 backup
at `~/backups/20261030-023001`. `sha256sum -c SHA256SUMS` passed,
including both Tymeslot volumes and the three Rallly PostgreSQL/Garage volumes.
Restoration into separate `tymeslot-test_*` and `rallly-test_*` volumes
was already complete; **never rerun a destructive volume extraction against
those populated volumes**. The database versions on disk were Tymeslot
PostgreSQL 17 (`pgdata/PG_VERSION`) and Rallly PostgreSQL 18
(`18/docker/PG_VERSION`). Both Tymeslot data encryption values and the five
reviewed Rallly storage/DB secrets matched their private source backup.
No secrets should be printed or copied into published host configuration.

The isolated generated Compose files validated with internal-only networks and
loopback-only declared/preserved host bindings. Tymeslot 1.6.0 recognized its
restored DB, completed migrations and started Phoenix; an in-network HTTP GET
at `http://tymeslot:4000/` served an HTML page. Its SMTP probe could not
resolve `mailpit` because the separate local sink was not running; do not
switch to production SMTP for acceptance. Start the isolated test Mailpit service
if email-sink validation is ever required.

Rallly PostgreSQL 18 and Garage v2.3.0 started and were healthy; Garage opened
its restored SQLite metadata. Rallly web v4 found 166 migrations with none
pending. Initially the web failed validation due to a missing `SUPPORT_EMAIL`.
Generated test Rallly environment now supplies `SUPPORT_EMAIL=support@example.invalid`.
After a test-only manual addition, the web container started, but in-network
`http://web:3000/` returned HTTP 500. This remains **unaccepted** application
recovery and should be inspected for a specific runtime error in private logs
before any future full-stack acceptance claim. No restored poll-level data check
or authenticated scheduling journey was completed.

A host `curl` to 127.0.0.1:4000 or 127.0.0.1:3003 returned connection refused
although Docker HostConfig reported correct loopback port bindings. Docker
`compose ps` displaying `4000/tcp` / `3000/tcp` alone does not establish
missing bindings. Prefer in-network HTTP probes for recovery diagnosis, then
separately debug host-network access if public ingress is needed. In-network
probes must not be treated as proof of external DNS/TLS routing.

The SSH session dropped during the operator exercise. Shell variables/Compose
arrays did not persist across reconnect, so subsequent shell commands on the
operator's local Mac did **not** inspect or stop test2. Always confirm hostname,
`TEST_ENVIRONMENT`, and restore-specific Compose project before commands;
reconstruct shell variables after reconnect. Private evidence was saved at
`~/test2-closeout-20261103-203604`; scheduling service stop and any final
shutdown must be checked on the **test2 Linode**, not the local workstation.

This is a documented partial full-stack restore rehearsal, not proof that
LibreChat, every WordPress/scheduling service, public DNS/TLS, reboot or backup
round-trip were fully accepted. Future recovery work must explicitly verify
these if required; do not reuse production OAuth/SMTP/payment credentials or
run the unrestricted production `backup/restore-stack.sh` on test2.

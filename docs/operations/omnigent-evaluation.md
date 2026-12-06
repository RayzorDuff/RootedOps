# Omnigent disposable evaluation

This is a review candidate for an isolated evaluation deployment. It is not enabled by the RootedOps production Compose stack and has not been run against production. Do not copy its environment file, volumes, DNS, or runner credentials into production.

## Separation and pinned components

The stack is the upstream Omnigent server image `ghcr.io/omnigent-ai/omnigent-server:v0.24.0` with PostgreSQL `16.14-alpine3.22`, following the upstream [Docker deployment](https://github.com/omnigent-ai/omnigent/tree/v0.24.0/deploy/docker). Release tag changes require a reviewed change to Compose and the upgrade procedure. Before relying on a release, record and verify the registry manifest digests from the official registries; the source candidate pins release tags and does not claim digest verification.

The evaluation server binds only to `127.0.0.1:18080`, uses separate Compose volumes/project name, requires OIDC, drops capabilities, has a read-only root filesystem, and mounts only its persistent `/data` volume. It has no Docker socket or host home/source mount. The native runner is a separately installed per-user service, outside the central container. Subscription credentials remain in their existing native account profiles.

## Prepare a disposable server

Use a disposable Linode or isolated evaluation VM, never the current production Compose project. Clone/check out this candidate and run:

```bash
bash deploy/omnigent-eval/bootstrap.sh
```

Edit `deploy/omnigent-eval/.env` using a private editor; the bootstrap creates it with mode 0600 and does not print its generated secrets. Configure a dedicated disposable Authentik OIDC application:

- Redirect URI: `https://<evaluation-hostname>/auth/callback`
- Issuer: the provider's HTTPS discovery URL.
- Client ID and client secret: this evaluation application only.
- Allowed email domain: one explicit operator-controlled domain.

Set `OMNIGENT_DOMAIN` to the hostname only (no scheme), and set the OIDC values in the private `.env`. Do not use a production client secret. The checked-in route example is a location snippet for an already-reviewed TLS virtual host; do not enable it on a live public hostname.

Validate and start only this project:

```bash
python3 scripts/check_omnigent_eval_config.py
cd deploy/omnigent-eval
docker compose config --quiet
docker compose up -d
docker compose ps
docker compose logs --tail=100 omnigent
```

Keep the host reachable only through the evaluation private route (Tailscale/private mesh preferred initially). Test the Authentik login and WebSocket transport from a browser and phone/tablet. If Cloudflare Access is used as an additional gate, validate the OIDC callback, WebSocket, CLI host registration, and header spoofing boundary end to end. Keep native OIDC enabled; do not trust a forwarded identity header from an origin reachable outside the proxy.

The actual registry digests must be verified before a longer-lived installation. No production NGINX or DNS file should be modified as part of this candidate.

## Install a native host per account

Start with ai-dank only. Run from a strict SSH login as that account, after the disposable server is reachable:

```bash
EVAL_SERVER_URL="https://omnigent-eval.example.net"  # replace with the private evaluation hostname
bash scripts/install_omnigent_eval_host.sh "$EVAL_SERVER_URL"
```

The script installs upstream Omnigent from the `v0.24.0` tag in a version-specific virtual environment, uses a separate `~/.local/share/omnigent-eval-v0.24.0` data directory, performs that account's interactive sign-in, and asks upstream to enable its per-user host service. Existing Omnigent profiles remain separate. It refuses root. Do not run it with sudo or pass provider tokens. Review the service definition and file permissions before relying on it. Confirm the host reconnects after a server restart and after a per-user service restart. Use the upstream host controls from the same account: `omni host stop`, `omni host enable`, then `omni host status`. Repeat on ai-edanks and ai-rooted only after the first account passes; do not share their homes or host credentials.

### Antigravity ACP

Operator evidence already establishes that AGY 1.5.25 supports authenticated ACP sessions and structured allow-once/deny-once decisions on ai-dank. That does not prove Omnigent v0.24.0 uses ACP for its packaged Antigravity entry. Check the selected harness and actual process command in the evaluation. Where the upstream custom ACP harness supports it, configure the exact `agy acp --stdio --sandbox` command and preserve the structured permission request; do not silently substitute print mode or dangerously-skip-permissions.

For the first tool turn, use a disposable `fixture.txt` containing one line and request `wc -l fixture.txt`. Confirm the UI shows the exact requested command, require explicit one-time approval, verify the tool result and exit status, then deny a second request and confirm no command ran. Reconnect the client and resume the same session. Repeat for Codex and Claude Code only where their native account installation is already authorized.

## Independent containment

ACP consent is not filesystem containment. Before any unattended shell or workspace-write use:

1. Confirm the worker runs under the expected Linux account and that Bubblewrap/AppArmor are enabled by the existing per-account policy.
2. Run only a synthetic read-only fixture and record the observed UID, mount namespace, and allowed workspace.
3. Verify an allowed fixture read and scoped edit.
4. Attempt harmless reads and writes against synthetic files outside that workspace; require denial and verify the canaries are unchanged.
5. Verify network access is limited to the approved server/model endpoints and that the worker cannot access the Docker socket, host secrets, other accounts, or production paths.
6. Stop and restart the Omnigent host service; verify session/checkpoint recovery and that interrupted work is not silently accepted.
7. Verify cancel interrupts the correct process group and that partial artifacts remain recoverable.

Fail closed if the exact OS boundary cannot be demonstrated. Keep supervised per-command approval separate from unattended qualification.

## Dell inference and Test3

The Dell's Windows Ollama service is an inference endpoint, not automatically an execution runner. First use a qualified Omnigent harness on a Linux host and connect to Ollama only over the existing private network. Do not publish Ollama's port. Confirm the exact model identity, context, output bounds, and returned usage before using real assignments. A WSL2 host is optional and requires a demonstrated need for tools on the Dell itself.

Test3 is required as a parent-controlled validation target, not as an AI runner. Keep SSH credentials with the parent validation service. The native worker returns a reviewed patch and evidence; the parent checks scope, transfers the accepted candidate, runs the authorized Test3 validation commands, and returns logs/screenshots into the originating session. Do not give an agent a general SSH key, production service credential, or direct Test3 deployment authority. Register Test3 as an Omnigent host only as a separate optional experiment with a new identity and explicit task scope. Do not access or modify the interrupted OrgWorks checkout or PR #181 during this evaluation.

## Backup and isolated restore

Back up the evaluation stack to an existing private parent directory:

```bash
PRIVATE_BACKUP_PARENT="/var/backups/rootedops-omnigent"
mkdir -m 700 -p "$PRIVATE_BACKUP_PARENT"
bash scripts/backup_omnigent_eval.sh "$PRIVATE_BACKUP_PARENT"
```

The script stops only the evaluation Omnigent server while it captures a PostgreSQL logical dump and the artifact volume; it records the private config and revision, verifies checksums, then restarts the evaluation server. The destination parent must already be private. The backup contains authentication/session records and secrets; protect it as sensitive data.

Prepare a restore into a new private directory:

```bash
bash scripts/restore_omnigent_eval.sh /private/backup/rootedops/omnigent-eval-<UTC> /var/lib/<private-parent>/omnigent-eval-restore
```

The script verifies the manifest, rotates the database and cookie secrets, switches the copied config to isolated local accounts, assigns port 18081, restores the database/artifacts into volumes for a distinct Compose project, then stops PostgreSQL. It does **not** start the Omnigent server or any runner. Inspect recovered sessions and host registrations before manually starting the restored server, and keep it loopback/private. Never point original native hosts at the restore URL. Validate conversation/history search, artifacts, interrupted sessions, and backup checksums before considering recovery accepted.

Do not use `docker compose down -v` on either project except after explicit data-retirement approval and verified export.

## Upgrade procedure

Treat every upstream Omnigent release as a reviewed evaluation change:

1. Read the release notes and migration requirements for the exact version.
2. Create and verify a private backup with `scripts/backup_omnigent_eval.sh`.
3. Update the Omnigent and PostgreSQL tags in `compose.yaml` in a review branch. Keep the application version explicit; do not use `latest`.
4. Verify the official registry manifest digests and record them in the review before using the release for a longer-lived deployment.
5. Validate the private configuration, then pull and update only the evaluation project:

```bash
python3 scripts/check_omnigent_eval_config.py
cd deploy/omnigent-eval
docker compose config --quiet
docker compose pull
docker compose up -d --wait
docker compose ps
docker compose logs --tail=100 omnigent
```

6. Recheck login, mobile/browser access, native host reconnect, session history, artifacts, cancellation, and the approved permission flow. Restore into a new isolated project if the release fails. Do not downgrade PostgreSQL data files in place; restore a verified backup into separate volumes.

## Regression checks

```bash
python3 -m unittest discover -s tests -p 'test_mac_ai_omnigent_deployment.py' -v
python3 scripts/check_omnigent_eval_config.py --help
bash -n deploy/omnigent-eval/bootstrap.sh scripts/backup_omnigent_eval.sh scripts/restore_omnigent_eval.sh scripts/install_omnigent_eval_host.sh
```

CI also runs the existing Mac AI regression matrix for the new deployment and recovery checks. Native tests above remain operator acceptance; passing Python checks do not qualify agent behavior or OS confinement.

## Decommissioning the evaluation

Stop only the evaluation project and preserve its volumes/backups:

```bash
cd deploy/omnigent-eval
docker compose stop
docker compose ps -a
```

Keep both LibreChat instances and their separate data volumes until a child-safe replacement has passed independent acceptance and the history/account migration has been approved.

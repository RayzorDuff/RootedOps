# Isolated AgentWorks workers

`docker/agentworks-workers/` runs each worker account's Omnigent host in its own container (#335). It is a release candidate: it has not been run against a real Omnigent server, provider sign-ins or a production host.

## What a worker gets

- Its session and sign-in directories at the same paths as on the host, and the broker's socket. Same UID, so the broker identifies it as before and provider sign-ins and session identities are unchanged.
- An internal network of its own. The only way out is the `egress` container: TLS tunnels to the [allowlist](../../config/agentworks/egress-allowlist.txt), and a fixed forward to the Omnigent server. Private, loopback and link-local addresses are refused, so host services, other workers and cloud metadata are unreachable. Providers not listed, including paid fallbacks, cannot be reached.
- No other worker's home or processes, no Docker socket, sudo or systemd, no capabilities, no privilege escalation, a read-only image, and limits on memory, CPU and process count.

Mounted from the account's home: `.omnigent`, `.claude`, `.codex`, `.gemini`, `.config/opencode`, `.local/share/opencode`, `omnigent-workspaces`, and read-only `.local/opt` and `.local/bin`. The rest of the home, including other checkouts and their `.env` files, is not there. Legacy worktrees whose Git directory lives elsewhere will not work until moved into `omnigent-workspaces`.

The controller (Omnigent server) keeps its own containers. The credential broker stays a root service on the host: it identifies callers through their host processes, which a container could only do with access to the host's process namespace.

## What it does not isolate

- **Allowed destinations**: a worker can send data to any allowlisted service, for example a repository on GitHub. Scope is enforced by its broker assignment, not the network.
- **Kernel**: containers share the host kernel. Use a separate machine or VM where that is not enough.
- **Harness sandboxes**: a `bwrap` sandbox needs user namespaces that Docker's default profile withholds; CI records whether it starts. The container is then the sandbox. The AppArmor provisioning proposed in [#200](https://github.com/RayzorDuff/RootedOps/pull/200) is for hosts, not adopted here.
- Harness programs are not in the image; they are used from the mounted `.local`. None has been qualified this way, and each may need another allowlist entry.

## Acceptance

CI runs `scripts/agentworks_worker_acceptance.py` on a disposable runner: it builds the images, gives them synthetic homes and a real broker with a fake GitHub, and checks the limits above. Run it only on a host with nothing on it that matters.

## Trial on a test host

Do this on a test host first. One worker at a time:

1. Hold new work and check nothing is running for that account (`drain-status`, and the web UI).
2. Stop its host service (`systemctl --user stop omnigent-host`). Two hosts must never run with one identity.
3. Export `OMNIGENT_SERVER_URL` (for example `https://omnigent.example`), `OMNIGENT_SERVER_HOST` (its host name), `OMNIGENT_UPSTREAM` (address and port of the server as the egress container reaches it; an IP address, not that host name), and for each account `AI_ROOTED_UID`, `AI_ROOTED_GID` and `AI_ROOTED_HOME` (likewise `AI_DANK_*`, `AI_EDANKS_*`). Compose needs all three sets even to start one. As the account, create any missing mounted directory (`mkdir -p`; Compose refuses to create them). Copy `~/.claude.json` to `~/.claude/.claude.json` if Claude Code is used.
4. From a checkout at the approved commit: `docker compose -f docker/agentworks-workers/docker-compose.yml up -d --build worker-ai-rooted`.
5. In the web UI, check the host reconnects under its existing name, then run one harness.

To go back, `docker compose -f docker/agentworks-workers/docker-compose.yml stop worker-ai-rooted` and start the host service again. The home directory is the same, so no work has to be moved.

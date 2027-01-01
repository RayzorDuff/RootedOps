# Isolated AgentWorks workers

`docker/agentworks-workers/` runs each worker account's Omnigent host in its own container (#335). **Disabled by default and not part of the 0.1.0 deployment.** CI connects the three containers to a real 0.24.0 server and runs turns against a fake model; no provider sign-in, native harness or production host has been qualified.

## What a worker gets

- Its session and sign-in directories at the same paths as on the host, and the broker's socket. Same UID, so the broker identifies it as before and provider sign-ins are unchanged. Its host identity is its own (`AI_*_HOST_ID`), never the one in `config.yaml`.
- An internal network of its own. The only way out is the `egress` container: TLS tunnels to the [allowlist](../../config/agentworks/egress-allowlist.txt), and a fixed forward to the Omnigent server. Private, loopback and link-local addresses are refused, so host services, other workers and cloud metadata are unreachable. Providers not listed, including paid fallbacks, cannot be reached.
- No other worker's home or processes, no Docker socket, sudo or systemd, no capabilities, no privilege escalation, a read-only image, and limits on memory, CPU and process count.

Mounted from the account's home: `.omnigent`, `.claude`, `.codex`, `.gemini`, `.config/opencode`, `.local/share/opencode`, `omnigent-workspaces`, and read-only `.local/opt` and `.local/bin`. The rest of the home, including other checkouts and their `.env` files, is not there. Legacy worktrees whose Git directory lives elsewhere will not work until moved into `omnigent-workspaces`.

The controller (Omnigent server) keeps its own containers. The credential broker stays a root service on the host: it identifies callers through their host processes, which a container could only do with access to the host's process namespace.

## What it does not isolate

- **Allowed destinations**: a worker can send data to any allowlisted service, for example a repository on GitHub. Scope is enforced by its broker assignment, not the network.
- **Kernel**: containers share the host kernel. Use a separate machine or VM where that is not enough.
- **Inside one worker**: a harness command runs as the account that owns that account's sign-ins, as it does on the host today. The container separates workers from each other and from the host, not a worker's commands from its own credentials ([#332](https://github.com/RayzorDuff/RootedOps/issues/332)).
- Harness programs are not in the image; they are used from the mounted `.local`. Each may need another allowlist entry.

## Harness sandboxes and migration

A `bwrap` sandbox needs user namespaces, which Docker's default seccomp profile withholds from an unprivileged process (and Ubuntu's AppArmor setting restricts). CI records that it does not start here. Do not work around this with `privileged`, `seccomp=unconfined`, `apparmor=unconfined` or `SYS_ADMIN`: each trades the boundary between workers and the host for one inside a worker.

| Harness | Depends on `bwrap` | Container status | Before an account moves |
| --- | --- | --- | --- |
| Omnigent SDK agents with an OS environment | Yes: the Linux default is `linux_bwrap`, which fails to start rather than run unsandboxed (from source, not exercised here) | Stays on host workers | A reviewed profile that allows user namespaces for one root-owned binary, or a VM per worker |
| Codex (`codex-native`) | Its command sandbox normally uses it | Unqualified; expect sandboxed commands to fail. Do not switch it to full access to compensate | Sign-in, then a supervised canary showing approvals and denial outside the workspace |
| Antigravity (`antigravity-native`) | Its sandbox and Auto mode need user namespaces | Unqualified; Auto mode stays refused | As above, without Auto mode |
| Claude Code (`claude-native`) | Only if its optional sandbox is enabled | Unqualified | Sign-in and canary; approvals stay on |
| OpenCode (`opencode-native`) | No OS sandbox of its own | Unqualified | Canary with an approved free model ([#299](https://github.com/RayzorDuff/RootedOps/issues/299)) |

Qualify one harness on one account at a time, on a test host, and keep its host worker until that passes.

## Acceptance

CI runs `scripts/agentworks_worker_acceptance.py` on a disposable runner: it builds the images, gives them synthetic homes and a real broker with a fake GitHub, and checks the limits above. Run it only on a host with nothing on it that matters.

## Trial on a test host

Do this on a test host, one worker at a time. The production host workers keep running and are not changed.

1. Prepare a trial home for the account: the mounted directories (`mkdir -p`; Compose refuses to create them), owned by the account, with its own provider sign-ins. Do not point it at a home whose host service is running.
2. Export `OMNIGENT_SERVER_URL` (for example `https://omnigent.example`), `OMNIGENT_SERVER_HOST` (its host name) and `OMNIGENT_UPSTREAM` (address and port of the server as the egress container reaches it; an IP address, not that host name). For each account set `AI_ROOTED_UID`, `AI_ROOTED_GID`, `AI_ROOTED_HOME` and `AI_ROOTED_HOST_ID` (`openssl rand -hex 16`, kept for later restarts), likewise `AI_DANK_*` and `AI_EDANKS_*`. Compose needs all three sets even to start one.
3. From a checkout at the approved commit: `docker compose -f docker/agentworks-workers/docker-compose.yml up -d --build worker-ai-rooted`.
4. In the web UI, check that a new host `container-ai-rooted` appears and the existing hosts are unchanged, then run one harness in a synthetic workspace.

To go back, `docker compose -f docker/agentworks-workers/docker-compose.yml stop worker-ai-rooted`.

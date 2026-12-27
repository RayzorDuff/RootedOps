# Isolated AgentWorks workers

`docker/agentworks-workers/` runs each worker account's Omnigent host in its own container (#335). It is a release candidate: it has not been run against a real Omnigent server, provider sign-ins or a production host.

## What a worker gets

- Its own home directory at the same path as on the host, its own network, and the broker's socket. Same UID, so the broker identifies it as before and provider sign-ins and session identities are unchanged.
- No other worker's home or processes, no Docker socket, sudo or systemd, no capabilities, no privilege escalation, a read-only image, and limits on memory, CPU and process count.

The controller (Omnigent server) and the credential broker stay where they are.

## What it does not isolate

- **Network**: a container can still open connections to the internet and to services the host publishes on its bridge addresses. Add host firewall rules before treating it as separated from production services.
- **The home itself**: everything in the mounted home stays reachable, including any production checkout or secret the account keeps there. Move those out first.
- **Kernel**: containers share the host kernel. Use a separate machine or VM where that is not enough.
- Harness command sandboxes that need user namespaces may not start inside these containers.
- Harness programs are not in the image; they are used from the persistent home. None has been qualified this way.

## Acceptance

CI runs `scripts/agentworks_worker_acceptance.py` on a disposable runner: it builds the images, gives them synthetic homes and a real broker with a fake GitHub, and checks the limits above. Run it only on a host with nothing on it that matters.

## Trial on a test host

Do this on a test host first. One worker at a time:

1. Hold new work and check nothing is running for that account (`drain-status`, and the web UI).
2. Stop its host service (`systemctl --user stop omnigent-host`). Two hosts must never run with one identity.
3. Export `OMNIGENT_SERVER_URL` and, for each account, `AI_ROOTED_UID`, `AI_ROOTED_GID` and `AI_ROOTED_HOME` (likewise `AI_DANK_*`, `AI_EDANKS_*`). Compose needs all three sets even to start one.
4. From a checkout at the approved commit: `docker compose -f docker/agentworks-workers/docker-compose.yml up -d --build worker-ai-rooted`.
5. In the web UI, check the host reconnects under its existing name, then run one harness.

To go back, `docker compose -f docker/agentworks-workers/docker-compose.yml stop worker-ai-rooted` and start the host service again. The home directory is the same, so no work has to be moved.

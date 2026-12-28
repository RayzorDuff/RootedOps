# AgentWorks deployment and upgrade

Operator record and interim runbook, 2026-12-26. See #333 and #337. Keep Omnigent v0.24.0 pinned.

## One command for the whole deployment

Write `/etc/agentworks/deploy.json` once, as root:

```json
{"operator": "OPERATOR", "workers": ["ai-rooted", "ai-dank", "ai-edanks"], "source": "/home/OPERATOR/RootedOps",
 "server": "https://omnigent.example", "control_plane": true,
 "readiness_urls": ["http://127.0.0.1:18080/health"]}
```

Then, from a clean checkout at the approved commit:

```bash
sudo python3 scripts/agentworks_deploy.py deploy --approved-sha SHA
sudo python3 scripts/agentworks_deploy.py rollback      # return to the state before it
```

It exports the commit to a root-owned `/var/lib/agentworks/releases/SHA` and runs each step under the identity that owns it: preflight, hold and drain, backup, Omnigent rollout, broker, orchestration store, worker host settings, readiness (add your Authentik discovery URL to `readiness_urls`), security acceptance, resume. It stops while work is active (`--allow-active` accepts interrupting checkpointed work). A failed or interrupted run keeps new work held; run the same command again, or roll back. It never restarts a worker host: the result lists the ones to restart when idle. Only this software is touched; no other RootedOps service is upgraded or restarted.

Security acceptance includes the GitHub App: deployment fails if the installation cannot be reached for an authorized repository, or lacks a permission that a repository policy or active assignment scope asks for. Fix the installation permissions or narrow the scope, then run the command again.

Rollback restores the broker files, unit, boot retry and worker drop-ins saved before that deployment. If it applied an Omnigent rollout, it also runs the configuration rollback for that receipt (environment and agent directory). Compose definitions come from the operator's checkout, so to restore those, check out the previous revision and apply it with `omnigent_rollout.sh`. Databases are kept as they are; verified copies from before are in the backup directory.

CI runs this on a disposable host with real systemd and accounts: upgrade from the first deployed release, fresh installation, repetition, service restart, interruption and resume, a failed step, rollback and a newer-schema refusal. It then runs the pinned Omnigent and PostgreSQL images with OIDC enforced against a stand-in issuer: rollout, repetition, rollback, a failure after the rollout, and that an existing conversation survives each. App permissions are checked against a fake GitHub. It does not run a real reboot, the production identity provider or GitHub.

## One command per identity

`scripts/agentworks_deploy.py` (#344) shows where a deployment stands and applies the steps that belong to whoever runs it. It composes the tools in the manual sequence below; it has not yet been qualified on a real host.

Use a clean checkout at the approved commit that the operator, root and each worker can read, and `SHA=$(git rev-parse HEAD)` after checking it is the approved one.

| Who | Command |
| --- | --- |
| Anyone, read-only | `python3 scripts/agentworks_deploy.py status --approved-sha "$SHA" --role ROLE` (`plan` lists only unfinished steps; `verify` exits 3 while any remain) |
| Operator | `python3 scripts/ai_worker_orchestration.py hold --reason upgrade`, then `python3 scripts/agentworks_deploy.py apply --approved-sha "$SHA" --role operator` |
| Root | `sudo python3 scripts/agentworks_deploy.py apply --approved-sha "$SHA" --role root` |
| Each worker account | `python3 scripts/agentworks_deploy.py apply --approved-sha "$SHA" --role worker`, then restart its host service when idle |
| Operator, afterwards | `python3 scripts/ai_worker_orchestration.py resume-work` |

- `apply` skips finished steps, so run it again after any interruption. For an interrupted control-plane rollout use `recover`.
- A worker host service is never restarted for you, because that ends its sessions.
- `rollback` restores the previous rollout configuration (operator), nginx drop-in (root) or host drop-in (worker). To roll back broker files, check out the previously deployed commit and `apply` it. No rollback restores a database.
- The nginx drop-in retries for a bounded time when the Docker bridge address is not there yet at boot (#338). It takes effect at the next start of nginx and has not been reboot tested. Omnigent already restarts until its sign-in endpoint answers, so it needs no change.
- Login renewal, orchestration store initialization, enforcement mode changes and repository authorization are still the manual steps below.

## Manual sequence
1. Preserve interrupted work, private transcripts and verified Git bundles; drain workers before changing their hosts. Do not clean or merge into the dirty production checkout.
2. Check memory, swap and storage. Use an isolated clean release checkout at the approved merged SHA (PR #336: 254d1751734cf54c1c44bf4081344a9f2e6726ad).
3. Configure private mode-0600 ~/.config/rootedops/omnigent-rollout.json with compose project docker, sudo -n docker, production env path and private rollout state directory. Initially omit enforcement overlay and agent publication. Run bash scripts/omnigent_rollout.sh plan --approved-sha "$SHA", apply --approved-sha "$SHA", then verify. Preserve PostgreSQL and conversation identities.
4. Install GitHub broker with sudo bash scripts/install_omnigent_github_broker.sh; verify health after startup. Preserve App key and existing credentials. Grant repository/account profiles explicitly. Render host drop-ins as the target worker with explicit server URL, validate successful output before atomic installation, reload user systemd and restart only idle intended hosts. Preserve host identities.
5. Initialize orchestration using project-add (project-list does not initialize a missing store). Register exact repository, classification, access, account, beneficiary, GitHub App auth and CI policy; verify project and routing separately.
6. Back up rollout config and production env. Add docker/docker-compose.omnigent-enforcement.yml to compose_override_files with ROOTEDOPS_ENFORCEMENT=off. Plan/apply/verify. Then change to audit and repeat. Worker drop-in adds PYTHONPATH=/usr/local/lib/rootedops/enforcement and ROOTEDOPS_HOST_ENFORCEMENT=audit without replacing broker ExecStart. Verify live environment, not merely file contents.
7. Authenticate operator discovery. If public device grant returns 403, use local listener http://127.0.0.1:18080 with correct Host, X-Forwarded-Proto and privately obtained client secret; approve via public browser URL. Poll /oauth/token with form-encoded device grant, not JSON. Validate token with client discover before atomically replacing private token file. Observed lifetime 3600 seconds. Discover container by compose labels rather than assumed name. Never log secrets or device codes.
8. Verify native execution, broker health, commerce standing authorization, no fence, containers, worker state and timers. Capture baseline before controlled reboot and compare after. Do not run privileged recovery tests on production. Never enable mandatory enforcement before isolated positive and negative qualification.

## Installer follow-up
#337 should coordinate these existing component tools with plan/apply/verify/status/resume/rollback, exact SHA, validated atomic config, backup capacity, idempotence, interruption recovery, login renewal, worker identity and service-state preservation. Distinguish missing endpoint, expired token and rejected grant. Handle startup races, CLI compatibility and failed renderer output without overwriting live config. No upstream upgrade or unrelated commerce changes.

## Qualification disposition
Operator directed streamlined acceptance and continuation of BookWorks on 2026-12-26. Retain audit mode; operational use is not evidence of mandatory enforcement. Native Claude Sonnet 5.6 execution and manual allow/deny passed on ai-rooted; original fixture unchanged. UI Manual selection before launch resulted in server permission_mode auto; Shift-Tab in native terminal enabled manual and approval/denial worked. Investigate propagation, do not mark it passed. Defer other harnesses, full assignment lifecycle, routing and isolated enforcement/revocation tests. Keep existing credentials until live broker qualification.

See docs/operations/omnigent.md, docs/operations/omnigent-github-app.md and docs/operations/omnigent-issue-lifecycle.md for detailed supported interfaces.

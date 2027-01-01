# AgentWorks deployment and upgrade

Install or upgrade AgentWorks on the existing host. Omnigent stays at 0.24.0. Existing host workers, their sessions and their workspaces are kept; worker containers are not started.

- [Production procedure](#production-procedure)
- [Acceptance checklist](#acceptance-checklist)
- [Rollback](#rollback)
- [How the deployment command behaves](#one-command-for-the-whole-deployment)

## Production procedure

Run as the operator account (an administrator, not a worker) unless a step says otherwise. Every step is pinned to one full commit ID: the one that was reviewed and whose checks passed.

### 1. Pin the revision

Use a new clone, so an existing checkout with local changes is left alone.

```bash
export SHA=FULL_40_CHARACTER_APPROVED_COMMIT
git clone https://github.com/RayzorDuff/RootedOps.git ~/agentworks-release
cd ~/agentworks-release && (umask 022 && git checkout --detach "$SHA")
test "$(git rev-parse HEAD)" = "$SHA" && test -z "$(git status --porcelain)" \
  && python3 scripts/agentworks_release.py manifest > ~/agentworks-manifest-"$SHA".json
```

Keep this checkout at `$SHA` until the deployment is accepted: rollback uses it.

**This checkout is live.** A running server with the launch page or enforcement override mounts files from it, so a new checkout changes what the server reads before anything is deployed:

- Start no browser launches from the checkout until deployment and the worker host restarts are finished.
- If `preflight` fails, or you postpone, check the previous revision back out.
- Always check out with `umask 022`. A file rewritten under `umask 077` is unreadable to the server until a rollout repairs it, and a rollback repairs nothing.

### 2. Discover what is installed (read-only)

```bash
python3 --version                                   # 3.12 or newer
python3 scripts/agentworks_release.py installed /usr/local/libexec/rootedops-github
python3 scripts/agentworks_deploy.py status --approved-sha "$SHA" --role operator
sudo python3 scripts/agentworks_deploy.py status --approved-sha "$SHA" --role root
rootedops-github health
rootedops-github list
bash scripts/omnigent_rollout.sh plan --approved-sha "$SHA"
df -h /var/lib "$HOME"; free -h
```

`not_installed` from the second command means the installed broker predates release stamps.

`plan` needs the private rollout configuration, described in [Omnigent rollout](omnigent.md); its `env_file` must name the production `.env`. Read its `actions`. `unchanged` means the server is not touched. `recreate` means it restarts once, and worker hosts reconnect; if you did not expect that, stop and compare `current` with `desired_hashes` (a different checkout path changes a relative agent-directory mount). It never needs `--allow-postgres-recreate` for this release.

An older installed broker does not report permission gaps. Compare `installation_permissions` from `health` with each repository's capabilities from `list`. A scope that asks for more than the installation accepted makes acceptance fail; accept the pending permission on the installation or withdraw the capability first.

### 3. Hold new work and check activity

```bash
python3 scripts/ai_worker_orchestration.py hold --reason "AgentWorks deployment"
python3 scripts/ai_worker_orchestration.py drain-status
ps -o user,pid,etime,args -u ai-rooted,ai-dank,ai-edanks | grep -Ei 'claude|codex|opencode|antigravity|runner' | grep -v grep
```

`store_missing` on a first installation is expected: skip this step, and the deployment command creates the store and holds work itself.

The hold stops orchestrated dispatch only. It does not stop someone starting a session in the web UI, so tell the people who use it. Wait for running work to finish. Deployment and rollback do not restart worker hosts, so idle and interactive sessions survive; a server `recreate` interrupts their connection briefly. Running sessions use the newly installed `git` and `gh` helpers from their next command, and a command that meets the broker restarting fails and can be run again. Assignments are in the broker database, which is neither replaced nor restored.

### 4. Prepare backups

Run the standard [backup](backup-and-recovery.md) and confirm it completed. The deployment command then takes its own copies before changing anything, under `/var/lib/agentworks/backups`: the broker files and database, the orchestration store, worker host settings, and an online Omnigent component backup whose database dump it restores into a throwaway container. It does not copy worker workspaces or native transcripts, and does not change them.

### 5. Preflight and deploy

Write `/etc/agentworks/deploy.json` once ([format](#one-command-for-the-whole-deployment)), setting `source` to the absolute path of `~/agentworks-release`. To enable the [browser launch](agentworks-worker-launch.md), complete its settings first. Then:

```bash
sudo python3 scripts/agentworks_deploy.py preflight --approved-sha "$SHA"
sudo python3 scripts/agentworks_deploy.py deploy --approved-sha "$SHA"
```

`preflight` changes nothing that is installed (it exports the commit under `/var/lib/agentworks/releases`). With launch settings present it also sends one deliberately invalid code to the identity provider's token endpoint and stops if the answer is not `invalid_grant`. Passing shows the endpoint is reachable from this host and refuses that code. It is **not** a test of authorization: sign-in, consent, signing keys, claims, the approver and whether the code grant is enabled are only shown by a real launch. A checkout made under `umask 077` is fine: the rollout adds read permission to the tracked files the server mounts, and nothing else. Require `"ok": true`, read `would_change`, and check that `active_work` is empty.

It stops before changing anything if work is active or a preflight fails. After a failure or interruption, run the same command again or [roll back](#rollback). Keep the output: it names the backup directory and `restart_when_idle`.

### 6. Verify the credential broker

```bash
rootedops-github health
```

Expect `permission_gaps` and `unreachable_repositories` to be empty. `pending_installation_approval` lists permissions registered on the App but not yet accepted on the installation; it fails acceptance only when an authorized scope needs one.

### 7. Reconnect workers

For each account in `restart_when_idle`, and only when it has no running session:

```bash
sudo systemctl --user -M ai-dank@ restart omnigent-host.service
```

Then confirm every worker host shows online in Omnigent. The list names every worker whose running host has not loaded the installed launcher. An account that is busy can be restarted later; until then it keeps the previous launcher and environment, and browser launches on it are refused.

### 8. Accept, then release the hold

Work through the checklist below, then:

```bash
python3 scripts/ai_worker_orchestration.py resume-work
```

## Acceptance checklist

- [ ] `sudo python3 scripts/agentworks_deploy.py deploy --approved-sha "$SHA"` run again reports `"changed": []` and every check true.
- [ ] `python3 scripts/agentworks_release.py installed /usr/local/libexec/rootedops-github` shows the version in `config/agentworks/VERSION` and `$SHA`.
- [ ] `bash scripts/omnigent_rollout.sh verify` passes.
- [ ] Sign-in through the production identity provider works, and a conversation from before the deployment opens with its history.
- [ ] Every worker host is online under the same name as before.
- [ ] In a new session on a restarted worker, `git fetch` and `gh pr view` work for an assigned repository through the broker.
- [ ] In the same session, a repository that was not assigned is refused.
- [ ] One native turn completes on each harness you rely on, and each account's provider sign-in is unchanged.
- [ ] Enforcement is in the same mode as before, no new dispatch is scheduled, and no provider was added.
- [ ] `drain-status` shows the hold you expect before `resume-work`, and none after.

Record the results with the commit ID. A check that was not run is not accepted.

## Deploying 0.1.4

Use the procedure above; these are the additions. The installed version decides what else applies: run `agentworks_release.py installed` first. 0.1.4 includes the chat time zone and history-search client name changes ([#401](https://github.com/RayzorDuff/RootedOps/pull/401), [#402](https://github.com/RayzorDuff/RootedOps/pull/402)).

**Before deploying**

1. For every listed host, check in `GET /v1/hosts` that each harness you use there is `true` in `configured_harnesses`. With the launch page enabled, 0.1.4 refuses to start or resume a managed session otherwise, including one that `needs-auth` but worked before.
2. Wait until no managed worker or chat session is running. Note `rootedops-github list`.
3. Optional: add `templates` to `/etc/agentworks/launch.json`. To offer web search, create nothing by hand; add `"web_workspace": "/home/ACCOUNT/agentworks-web"` to `/etc/agentworks/chat.json`.
4. If the operator keeps `timezone` in `/etc/agentworks/chat.json`, confirm it is the intended IANA zone.

**Restarts**

| Component | Applied by | Restarts |
| --- | --- | --- |
| Server gate, admission, deletion reporting | Deploy, then `omnigent_rollout.sh apply` if the deploy reported the server `unchanged` | Server once |
| Broker | Deploy | Broker |
| Worker host launcher | Deploy | Each host in `restart_when_idle`, when idle |
| Chat host gates, search program, web folder | `sudo python3 scripts/agentworks_chat_host.py host apply` | That account's host service, when idle |
| Chat agents | `python3 scripts/agentworks_chat_host.py server apply`, then a rollout | Server once |

**Then verify** (each is outstanding until recorded with the commit)

- [ ] `agentworks_chat_host.py host verify` and `server verify` pass.
- [ ] With the chat account's stored sign-in, `agentworks-memory sync` succeeds, `status` shows records only for the named projects, and a new, a renamed and a deleted test conversation are reflected by the next search. An HTTP 401 without a login proves nothing.
- [ ] Again after the sign-in has expired (more than eight hours later), a search succeeds without `omnigent login`, or fails saying so.
- [ ] A chat reply states the correct local date, time and zone.
- [ ] `chat-claude-web`, if offered, answers a search with sources and refuses a command and a page fetch.
- [ ] On a disposable repository: launch a worker; delete its session; `rootedops-github list` shows the assignment revoked. Launch another, stop and archive it, and confirm it keeps access. Do not try this on a working session.
- [ ] A host that lacks a harness is refused before approval.

**Rollback:** the steps below, then `host rollback` and `server rollback` for chat if it was changed. Revocations already made stay revoked. Deletion reports still waiting are ignored by the previous server; revoke those assignments by hand.

## Deploying 0.1.5

Use the procedure above; these are the additions. Nothing new is enforced by deploying.

**Before deploying:** wait until no launch is in progress. Note `rootedops-github list`. If `drain-status` shows a `cancelled_unconfirmed` task, stop its session and run `confirm-stopped`.

**Restarts:** the broker only. It installs `agentworks_capacity.py` and its default policy, and adds an `admissions` table to its database.

**Then verify** (each is outstanding until recorded with the commit)

- [ ] `rootedops-github capacity` reports the expected vCPU count, no `telemetry_problems`, and one group per running worker session.
- [ ] `rootedops-github health` reports `"admission": "off"`.
- [ ] `agentworks_reconcile.py --token-file ...` runs and its findings match the web UI.
- [ ] A managed launch and `rootedops-workspace check` still report READY.
- [ ] Only after the above, [turn admission on](agentworks-capacity.md#turn-admission-on) and do the [supervised acceptance](agentworks-capacity.md#supervised-acceptance).

**Rollback:** remove the `admission` key from the broker configuration, then the steps below. The previous broker ignores the new table.

## Deploying 0.1.6

Use the procedure above with these additions. The stages are separate: finish and record one before starting the next. Use only synthetic sessions and public repositories for acceptance.

### Stage 0: before deploying

1. Wait until no launch is in progress. Record `rootedops-github list`, `rootedops-github health` and `python3 scripts/agentworks_reconcile.py --token-file ...`.
2. **Check for admission that is on disk but not running.** A restart applies the file, so the deployment would turn admission on. If `health` does not report `"admission": "enforced"`, check the file:

```bash
sudo python3 -c 'import json; print("admission" in json.load(open("/etc/rootedops/github-broker/config.json")))'
```

   If it prints `True`, remove the key. Do not restart; the running broker already behaves this way.

```bash
sudo cp -p /etc/rootedops/github-broker/config.json /etc/rootedops/github-broker/config.json.before-016
sudo python3 -c 'import json; p="/etc/rootedops/github-broker/config.json"; c=json.load(open(p)); c.pop("admission", None); open(p,"w").write(json.dumps(c, indent=2)+chr(10))'
```

   An error from the first command means the file is not valid JSON; correct it before any restart. `agentworks_deploy.py deploy` refuses to run while the file has the key and the broker does not enforce it. The per-identity `apply` does not check this.
3. Make sure `lifecycle` is absent from the file.

### Stage 1: deploy, readiness and configuration

**Restarts:** the broker (new unit type) and the Omnigent server (new lifecycle enforcement file). No worker host.

- [ ] `sudo rootedops-github check-config` reports `{"ok": true, "problems": []}`.
- [ ] `sudo systemctl restart rootedops-github-broker && rootedops-github ping` succeeds with no delay between them, and reports `"admission": "off"`.
- [ ] `rootedops-github health` is `ok`, and `rootedops-github capacity` has no `telemetry_problems`.
- [ ] `rootedops-github lifecycle` shows both settings `false`.

### Stage 2: managed provisioning

- [ ] Launch session **A** (the one to archive) and session **B** (the control), read-only. Both report READY in `rootedops-workspace check`.
- [ ] Record both assignment IDs and workspaces from `rootedops-github list`.

### Stage 3: process ownership, preview only

In A and in B, ask the agent to run each of these detached, with its own working directory in place of `DIR`:

```bash
cd DIR && setsid -f python3 -c 'import time; time.sleep(3600)'
cd /tmp && setsid -f python3 -c 'import time; time.sleep(3601)'
```

As negative controls, start one more as the worker account outside any session:

```bash
sudo -u ai-rooted -H bash -c 'cd /tmp && setsid -f python3 -c "import time; time.sleep(3602)"'
```

- [ ] `rootedops-github end-execution A` (no `--apply`) lists A's runner processes and both of A's sleeps as `owned`.
- [ ] Nothing of B, no `omnigent host`, no database and not the control sleep is listed. Check each PID with `ps -o pid,user,lstart,cmd -p PID`.

**Stop here if anything else is `owned`.** Do not turn on `terminate_residual`.

### Stage 4: Archive revocation

First preview what is already archived, because turning this on ends that access too ([effect on earlier sessions](agentworks-session-lifecycle.md#sessions-archived-before-this-was-on)). Publish or discard their work, or unarchive the ones to keep.

- [ ] Every `archived_access_open` finding from `agentworks_reconcile.py` is one you accept losing access.
- [ ] Set `"lifecycle": {"archive": true}`, run `check-config`, restart the broker.
- [ ] Archive A. Within two minutes `rootedops-github lifecycle` shows A's `access: ended`; `list` shows it revoked with no unconfirmed revocation.
- [ ] A's detached sleeps may still run (`execution: residual`). B still pushes with `--dry-run`.
- [ ] Unarchive A: the conversation returns, and `rootedops-workspace check` in it does not report READY.

### Stage 5: residual process termination

- [ ] Add `"terminate_residual": true`, run `check-config`, restart.
- [ ] A was examined before this was on, so end it by hand: `rootedops-github end-execution A --apply`. Its sleeps are gone; B's and the control remain.
- [ ] Repeat with a new session **C** that starts the same two sleeps: archive it, and within two minutes `execution: absent` without any command. B's sleeps and the control remain.

Stop the remaining test sleeps yourself when done, by the PIDs you recorded.

### Stage 6: workspace reclamation and recovery

In a new session **D** with a `develop` grant, commit to a local branch without pushing and write an untracked file, then archive it.

- [ ] [Report](agentworks-session-lifecycle.md#reclaim-the-workspace) on D's workspace: `action` is `quarantine`. Apply it. The commit and file are in the quarantine directory, and `recovery/` holds a bundle that passes `git bundle verify`.
- [ ] Report and apply on C's workspace (nothing unpublished): `delete`.
- [ ] Reporting on B's workspace says `retain` (open assignment).
- [ ] `lifecycle` shows C `complete: true`. A, C and D conversations are still readable.

### Stage 7: admission, deferral and dispatch

- [ ] Preview and apply `sudo rootedops-github admission enable`; `health` reports `enforced`.
- [ ] Force a deferral with a temporary copy of the policy that allows one unsettled admission:

```bash
sudo python3 -c 'import json; p=json.load(open("/etc/agentworks/capacity.json")); p["ceilings"]["unsettled_admissions"]=1; json.dump(p, open("/etc/agentworks/capacity-acceptance.json","w"), indent=2)'
sudo chmod 0644 /etc/agentworks/capacity-acceptance.json
sudo rootedops-github admission enable --policy /etc/agentworks/capacity-acceptance.json --apply
```

- [ ] `--enqueue` a manifest of two small read-only jobs, then `--queue-run`: the preview defers the second with `unsettled_admission_ceiling`. `--queue-run --apply` launches one; `--queue` shows the other `pending` with that reason.
- [ ] Return to the real policy: `sudo rootedops-github admission enable --apply`. Then `--queue-run --apply` launches the second, once.
- [ ] Do the [supervised capacity acceptance](agentworks-capacity.md#supervised-acceptance) and record the measured values.

### Stage 8: queue recovery after restart

- [ ] `--enqueue` two jobs, the second with `after` the first. Restart the broker, and reboot the operator shell. `--queue` shows the same jobs and states.
- [ ] Launch the first. The second is not eligible until `--queue-done WAVE/JOB`.
- [ ] `--queue-run --apply` again launches nothing twice. `omnigent_wave_reports.py --wave QUEUE_WAVE_ID` exports the run ([which flag](agentworks-worker-launch.md#queued-work)).

Interrupting a launch part way is covered by tests, not by this procedure: it leaves a grant and workspace to clean up by hand.

### Stage 9: finish and rollback

Archive and reclaim the test sessions. Record the commit, results and measured values in [#368](https://github.com/RayzorDuff/RootedOps/issues/368).

To back out, in this order, as far as needed:

1. Admission: `sudo rootedops-github admission disable --apply`.
2. Archive and cleanup: remove `lifecycle` from the configuration and restart the broker. Revoked assignments stay revoked, ended processes stay ended.
3. Software: confirm both keys are gone, then use [Rollback](#rollback). The previous release ignores the queue table and the retirement records. Queued jobs are not launched by it. Quarantined and recovery directories remain.

## Rollback

```bash
cd ~/agentworks-release
sudo python3 scripts/agentworks_deploy.py rollback
```

Then restart, when idle, any worker host restarted after the deployment, and release your own hold with `resume-work`. If a server rollout was applied and its Compose definitions must go back too, check out the previously deployed commit and apply it with `omnigent_rollout.sh`.

Limits:

- Databases are never restored over live data. The copies in the backup directory are for a separately decided recovery; restoring the Omnigent dump in place would lose conversations made since.
- The Omnigent backup is taken with the server running: the database dump is consistent, the `/data` archive is not a single point in time. For one, run `bash scripts/omnigent_rollout.sh backup` in an outage window; it stops the server while it copies.
- Rollback covers the last deployment only.
- If that deployment enabled the browser launch, first remove the launch override as described in [its guide](agentworks-worker-launch.md#roll-back).
- Assignments, authorizations and tasks created after the deployment stay. Accounts added by `authorize-repo` are removed with `withdraw-repo`.
- Permissions accepted on the GitHub App installation are not changed back.
- A reboot has not been tested with the new nginx boot retry.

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

It exports the commit to a root-owned `/var/lib/agentworks/releases/SHA` and runs each step under the identity that owns it: preflight, hold and drain, backup (including a verified Omnigent backup taken without stopping the server), Omnigent rollout, broker, orchestration store, worker host settings, readiness (add your Authentik discovery URL to `readiness_urls`), security acceptance, resume. It stops while work is active (`--allow-active` accepts interrupting checkpointed work). A failed or interrupted run keeps new work held; run the same command again, or roll back. It never restarts a worker host: the result lists the ones to restart when idle. Only this software is touched; no other RootedOps service is upgraded or restarted.

Security acceptance includes the GitHub App: deployment fails if the installation cannot be reached for an authorized repository, or lacks a permission that a repository policy or active assignment scope asks for. Fix the installation permissions or narrow the scope, then run the command again.

Rollback restores the broker files, unit, boot retry and worker drop-ins saved before that deployment. If it applied an Omnigent rollout, it also runs the configuration rollback for that receipt (environment and agent directory). The checkout is not changed by rollback: check out the previous revision (`umask 022`), even if the server was not recreated, because it still reads the new launch page. If a rollout was applied, then apply that revision with `omnigent_rollout.sh` to restore its Compose definitions. Databases are kept as they are; verified copies from before are in the backup directory.

CI runs this on a disposable host with real systemd and accounts: upgrade from the first deployed release, fresh installation, repetition, service restart, interruption and resume, a killed process, a failed step, rollback and a newer-schema refusal, and the same for enabling the browser launch. It then runs the pinned Omnigent and PostgreSQL images with OIDC enforced against a stand-in issuer: rollout, repetition, rollback, a failure after the rollout, and that an existing conversation survives each. App permissions are checked against a fake GitHub. It does not run a real reboot, the production identity provider or GitHub.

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

## Steps the deployment command leaves to you

- Broker installation and App configuration on a host that has none: [GitHub App broker](omnigent-github-app.md). Preserve the App key and existing credentials.
- Project registration: `project-add` (`project-list` does not create a missing store). See [issue lifecycle](omnigent-issue-lifecycle.md).
- Enforcement mode: do not change it as part of this release. Never enable mandatory enforcement before isolated positive and negative qualification.
- Operator token renewal. If the public device grant returns 403, use the local listener `http://127.0.0.1:18080` with the production Host and `X-Forwarded-Proto` headers and the privately held client secret, approve in the browser, and poll `/oauth/token` with a form-encoded device grant. Validate with `ai_worker_omnigent_client.py discover` before replacing the token file. Never log secrets or device codes.

## Qualification disposition
Operator directed streamlined acceptance and continuation of BookWorks on 2026-12-26. Retain audit mode; operational use is not evidence of mandatory enforcement. Native Claude Sonnet 5.6 execution and manual allow/deny passed on ai-rooted; original fixture unchanged. UI Manual selection before launch resulted in server permission_mode auto; Shift-Tab in native terminal enabled manual and approval/denial worked. Investigate propagation, do not mark it passed. Defer other harnesses, full assignment lifecycle, routing and isolated enforcement/revocation tests. Keep existing credentials until live broker qualification.

See [Omnigent](omnigent.md), [GitHub App broker](omnigent-github-app.md) and [issue lifecycle](omnigent-issue-lifecycle.md) for the underlying interfaces.

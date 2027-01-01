# Start a worker from the browser

**Start a worker**, a button in the Omnigent web application (or `https://<omnigent>/agentworks/launch`), takes a project, a worker host, an agent, repositories, an issue and a task, shows the exact access, and after approval does the rest: assigns the repositories in the [GitHub App broker](omnigent-github-app.md), clones them at the approved commits, creates the Omnigent project and session, binds the access to that session, checks `git` and `gh` inside it and only then sends the task. Normal use needs no SSH, personal login, session ID copying or environment settings.

It is an [AgentWorks](../engineering/specifications/agentworks.md) function. It is **not deployed or accepted** until the steps below are done and checked.

## Approval

Approval is given at the identity provider. Being signed in to Omnigent is not approval. The broker builds each plan, keeps it, and accepts one authorization code for it (authorization code flow with PKCE), which it redeems itself and checks for signature, issuer, audience, the plan digest, a recent sign-in and a named approver. A preview lapses after 15 minutes and works once.

Access that **persists** (authorizing a repository for a worker account, or widening it) is approved first and on its own. The launch is a second approval.

### What this does not protect

- **Shared accounts.** Sessions under one Linux account are not isolated from each other: they can read the same files and use each other's repository access.
- **Omnigent's own authorization.** Omnigent sign-in and session permissions are not a boundary between worker accounts and the operator. Do not rely on them for that; approval here does not.
- **Plugin skills.** Skills from account-synced plugins still load in managed sessions. Connectors of harnesses other than Claude Code are not turned off.

## Which hosts and agents can be chosen

The agent's harness must be reported ready by the chosen host (`configured_harnesses` in `GET /v1/hosts`). Omnigent's own **New session** list treats a harness that is not signed in as a warning; AgentWorks refuses it. The server checks this before the preview, again before approval takes effect, and when any session, including one created through the API, starts in a managed workspace (`RootedOps [incompatible_host]`). The browser is not trusted for it. An agent whose harness cannot be determined is refused. Readiness does not show remaining quota or that a provider request will succeed.

Requirements that keep a worker from approving its own access:

- No approver password, passkey or identity-provider browser session on a worker account, or in a browser a worker can drive.
- No worker account with administrative access to this host or to the identity provider.
- Approve only a plan you have just previewed on the page. Never follow an approval link from a message or a session.

## Authentik configuration

In the Authentik admin interface. Labels can differ slightly between versions.

1. **Flows and Stages → Stages:** create a **Consent stage** `agentworks-consent` with mode **Always require consent**.
2. **Flows and Stages → Flows:** create `agentworks-approval-authorize`, designation **Authorization**, requiring authentication; bind `agentworks-consent` to it. Use a dedicated flow so that no other application changes.
3. **Applications → Providers → Create → OAuth2/OpenID Provider:**

   | Setting | Value |
   |---|---|
   | Name | `agentworks-approval` |
   | Authorization flow | `agentworks-approval-authorize` |
   | Client type | **Public** |
   | Redirect URI | **Strict**, `https://<omnigent>/agentworks/launch` |
   | Signing Key | an **RSA** certificate (without one the token is not RS256 and is refused) |
   | Grant types (if shown) | **Authorization code** only |
   | Scopes | `openid` only |
   | Issuer mode | each provider has a different issuer (default) |
   | Access code validity | `minutes=1` |

4. **Applications → Applications → Create:** name and slug `agentworks-approval`, that provider. Under **Policy / Group / User Bindings**, bind **only the operator's user**. With no binding, every user is allowed.
5. Require multi-factor authentication for that user's sign-in.
6. From the provider page note the **issuer** and, in **Preview**, the operator's `sub` value. Download the signing certificate and export its public key: `openssl x509 -in certificate.pem -pubkey -noout > approval.pub.pem`.

No Authentik API token or client secret is needed.

## Enable it

Operator, with no worker session active on a host that will be restarted. Use the standard [deployment](agentworks-deployment.md) command; there is no separate installer.

**1. Install the public key and launch settings as root.**

```bash
install -o root -g root -m 0644 approval.pub.pem /etc/rootedops/github-broker/approval.pub.pem
install -d -m 0755 /etc/agentworks
install -o root -g root -m 0600 /dev/null /etc/agentworks/launch.json
```

```json
{
  "issuer": "https://<authentik>/application/o/agentworks-approval/",
  "client_id": "<client id>",
  "authorization_endpoint": "https://<authentik>/application/o/authorize/",
  "token_endpoint": "https://<authentik>/application/o/token/",
  "redirect_uri": "https://<omnigent>/agentworks/launch",
  "public_key": "/etc/rootedops/github-broker/approval.pub.pem",
  "approvers": ["<operator sub>"],
  "hosts": {"<omnigent host id>": "ai-rooted"},
  "max_hours": 12
}
```

`GET /v1/hosts` lists host IDs. Optional: `max_login_age` (seconds since sign-in, default 900), `require_amr` (authentication methods that must appear in the token; set it only after seeing the values your provider sends), `bind_minutes` (how long a launch may wait for its session, default 30), `server_uid` (the host user ID the Omnigent server uses on the launcher socket, default 0) and [`templates`](#automation-requests).

**2. As the operator, configure the rollout.** Add `docker/docker-compose.omnigent-launch.yml` from the deployment checkout to `compose_override_files` in the private [rollout configuration](omnigent.md#repeatable-rollout).

**3. Run the preflight, deploy the approved commit, then restart each worker host when it is idle.**

```bash
sudo python3 scripts/agentworks_deploy.py preflight --approved-sha "$SHA"
sudo python3 scripts/agentworks_deploy.py deploy --approved-sha "$SHA"
# in each worker account, with no active session:
systemctl --user restart omnigent-host.service
```

Deploy writes the broker's `launch` section, installs and restarts the broker, applies the server override and checks that the page is served. The [launcher drop-in](omnigent-github-app.md#omnigent-host-launcher) must already be in place. After a later update that changes only server code, apply the rollout once more (`bash scripts/omnigent_rollout.sh apply --approved-sha "$SHA"`) so that the server reloads it.

## Roll back

To stop new launches at once without rolling back: `rootedops-github hold-launches --reason <why>`.

To undo the deployment that enabled the launch, keep this order. The server is rebuilt from whatever overrides are listed, so the override must be removed **first**:

1. Revoke anything still open: `rootedops-github list`, then `rootedops-github revoke ID`. Checkouts and sessions are left alone.
2. As the operator, remove `docker/docker-compose.omnigent-launch.yml` from `compose_override_files`.
3. As root, `python3 scripts/agentworks_deploy.py rollback`, then `rm /etc/agentworks/launch.json`.
4. Restart each restarted worker host again when it is idle.
5. Confirm that `https://<omnigent>/agentworks/launch` no longer shows **Start a worker**. If it does, run `bash scripts/omnigent_rollout.sh apply --approved-sha "$PREVIOUS_SHA"` from a clean checkout of the previous revision.

Rollback restores the broker files and configuration saved before that deployment. Databases are kept, so assignments survive. It covers the last deployment only: after a later one, remove the override and `launch.json`, delete the `launch` section from the broker's `config.json`, restart the broker and apply the rollout.

## Use

The plan lists the account, workspace, expiry, each repository's permissions and starting commit. If a step fails, **Retry** (completed steps are not repeated and the task is never sent twice) or **Revoke access**. The task is not sent before the checks pass. The agent process may not exist until then, so the page checks it after sending the task and says if it could not verify it, or if it started without the connector restrictions. Before the task is sent the session is checked for the right account and assignment, a standalone checkout at the approved commit, the managed credential helper, fetch, `gh` and, where the plan allows writing, a **dry-run push** that authenticates the push path and writes nothing. Commits use the Git identity already configured for the account; with none, the clone records the account name and a GitHub noreply address.

A clone left half-finished is never overwritten: revoke and start again. Keep the tab open until "Ready"; a closed tab leaves an assignment that is revoked after `bind_minutes` if no session was bound to it, and otherwise expires by itself. **Renew** needs another approval, keeps the repositories, permissions, workspace and session, and is offered in the tab that started the worker. Expired assignments are not revived.

A maintenance `ai_worker_orchestration.py hold` (including the one `deploy` takes) also holds new launches and renewals until `resume-work`; its output says `launch_page: updated`, or why not. Running sessions are not touched.

## What ends access

Delete, archive and the rest are Omnigent's own controls. The server reports a deletion to the broker, and an archive where [lifecycle cleanup](agentworks-session-lifecycle.md) is turned on; nothing else ends a lease early.

| Event | The session's assignment |
| --- | --- |
| Delete the session (or a parent of it) | Revoked; its GitHub tokens are revoked and no more are issued |
| Stop | Kept until it expires |
| Archive | Kept until it expires; revoked with `lifecycle.archive` |
| Resume | Same session, same assignment; nothing is extended |
| Fork | The new session gets nothing |
| Switch host or Linux account | Nothing moves; the other account has no assignment |
| Disconnect, server or host restart | Nothing is revoked |
| Launch that never got a session | Revoked after `bind_minutes` |
| Expiry | No new credentials. Renewal needs a new approval; an expired assignment is not revived |

A deletion the broker could not be told about is kept on the server's data volume and retried. If GitHub does not confirm a token revocation, no further token is issued, the broker retries, and `rootedops-github health` lists `unconfirmed_revocations`; such a token still expires within an hour. A session that is missing without a reported deletion, for example after restoring an older database, is only flagged (`session_missing_since` in `rootedops-github list`). Confirm it, then run `sudo rootedops-github end-session SESSION_ID`.

## Automation requests

A template lets an authenticated client ask for a worker for one issue. A request grants nothing: it waits for the same approval as any launch, on the page opened as `/agentworks/launch?request=ID`.

   ```json
   "templates": {"rootedops-issues": {"host_id": "<host id>", "repositories": {"OWNER/NAME": ["develop"]},
                                      "primary": "OWNER/NAME", "hours": 4, "max_open": 1}}
   ```

`POST /agentworks/launch/api` with `{"op": "request", "args": {"template": "rootedops-issues", "repository": "OWNER/NAME", "issue": 12}}`, signed in to Omnigent. The template alone decides repositories, permissions, host and lifetime; issue text is never read. The same template and issue is one request, so a repeated event adds nothing and does not restart finished work. `max_open` limits open requests per template, and a maintenance hold refuses new ones. `request-status` reports `awaiting-approval`, `active` or `ended`. `sudo rootedops-github requests` lists them and `clear-request ID` removes one so that it can be asked again.

Nothing here watches GitHub, starts a session unattended or reports back to the issue. Omnigent 0.24.0's GitHub automation template is a polling agent session and cannot yet submit these requests; see [0.1.6](../agentworks/releases/0.1.6.md#correction-omnigent-0240-has-a-github-trigger).

## Sign-ins and leases

Four things expire separately. Renewing one never renews or widens another.

| What | Renewal |
| --- | --- |
| Omnigent sign-in (browser, CLI, host) | The browser signs in again. A CLI sign-in with a refresh token renews itself until the server ends the grant; then `omnigent login` |
| Model provider (`claude`, `codex` and so on) | The harness's own sign-in on that account. AgentWorks never copies it |
| GitHub App token | Issued on demand, at most an hour, only while the assignment is active |
| Assignment | A person approves **Renew** |

## Check a worker session

In the checkout, in any managed session, including one started by hand, run `rootedops-workspace check`.

Each line is `OK` (verified), `UNKNOWN` (could not be verified), `FAIL`, `WARN` or `NOTE`, and the last line is the verdict:

| Verdict (exit) | Meaning |
| --- | --- |
| `READY` (0) | Verified: managed environment, current launcher, connector settings in the shell and in this session's running Claude process, active assignment bound to this session, approved checkouts, commit identity, broker-issued Git credential, fetch and `gh` read |
| `UNVERIFIED` (4) | Nothing failed, but something could not be established, such as an assignment opened by hand, no agent process found, or a harness other than Claude |
| `DEGRADED` (3) | A condition is missing. Do not treat the session as managed |

It never checks the live connector list (run `/mcp`), other MCP servers, plugin skills or write access. It is a report from inside the session, not a security boundary: anything under the same Linux account can change what it reads. It prints no credentials.

## Recover by hand

Use this only when the page cannot launch. It gives less than the page does: there is no identity-provider approval or approved starting commit, and nothing withholds the task until the checks pass. Its verdict is at best `UNVERIFIED`, never `READY`.

1. As the operator, [grant an assignment](omnigent-github-app.md#assignments-by-hand) with `--pending-session` and `--task`, on a new folder under the worker's `omnigent-workspaces/managed/`.
2. As that worker, prepare the checkout in that folder, then `rootedops-workspace setup . OWNER/NAME`.
3. Start an Omnigent session on that folder, then repeat the grant with `--session-id` and `--apply`.
4. In the session, run `rootedops-workspace check` before giving it work. Do not give work to a `DEGRADED` session. For `UNVERIFIED`, read each `UNKNOWN` line and decide.

### Recover or renew an assignment

Run these in order and stop at the first that resolves it. None widens access without your approval.

| What you need | Command or action |
| --- | --- |
| See what is wrong, in the worker session | `rootedops-workspace check` |
| Access ends soon, launch page tab still open | **Renew** on that page, with a new approval |
| Ended, revoked or hand-made assignment | [Recover by hand](#recover-by-hand): a new assignment on the same folder and session. A deleted session is never bound again |
| List or stop assignments | [Inspect and revoke](omnigent-github-app.md#inspect-and-revoke) |

Recovery never moves or resets the folder, so unpublished work stays. A single recovery command does not exist yet.

## Operator CLI smoke test (Omnigent 0.24.0)

Use the supervised [CLI smoke launcher](../../scripts/omnigent_cli_smoke.py) from the authorized Linode operator's account, not from a worker, to qualify only one fresh, read-only RootedOps session on the configured `ai-rooted` host. This is an explicitly limited manual-grant diagnostic, not the browser's Authentik-approved launch; the optional wave mode below is also supervised; its readiness verdict remains UNVERIFIED for the absent browser launch receipt. Do not proceed with unexpected unknowns or degraded readiness. Confirm there is no maintenance hold before applying; the manual broker grant does not enforce the browser launch hold. Sessions share the Linux UID, not a security boundary.

From the checked-out reviewed revision:

```bash
sudo -v
python3 scripts/omnigent_cli_smoke.py
```

The default is a broker grant preview and authenticated read-only discovery. On HTTP 401, the operator access token may be expired, revoked, or otherwise rejected by the server. The pinned device grant issues short-lived (one-hour) access tokens. A nonempty mode-0600 file alone is not proof of validity. If the deployment already has the device grant enabled, obtain a fresh token by explicitly initiating browser consent:

```bash
python3 scripts/omnigent_cli_smoke.py --authorize
```

Enter the configured device client secret at the hidden prompt, locally, never in a chat or on the command line. Alternatively, on the existing production operator host only, pipe the secret from the running Omnigent container directly to the launcher (no secret in arguments or terminal output):

```bash
sudo -v
(
  set -o pipefail
  sudo -n docker exec omnigent sh -c '
    test -n "${OMNIGENT_DEVICE_CLIENT_SECRET:-}" || exit 1
    printf "%s\n" "$OMNIGENT_DEVICE_CLIENT_SECRET"
  ' |
    python3 scripts/omnigent_cli_smoke.py --authorize --client-secret-stdin
)
```

Open the exact verification URL displayed by the launcher in your own browser and approve the matching client and code. It verifies the new token against `/v1/hosts` before atomically saving it to the operator-owned mode-0600 token file. It does not retain the refresh token, read internal Omnigent credential stores, change provider credentials, or resume/replace existing sessions. If consent is refused or the endpoint is unavailable, stop; do not disable authentication or restart services merely to run this smoke test.

Repeat preview, then explicitly apply:

```bash
python3 scripts/omnigent_cli_smoke.py
python3 scripts/omnigent_cli_smoke.py --apply
```

Review and confirm LAUNCH, SESSION and SEND individually. This creates only a one-hour read grant, independent checkout, bound session, and one no-tool Claude smoke prompt. Inspect the reply and printed lease metadata, then revoke the exact assignment using the command printed by the script. It does not automatically delete sessions or workspaces. A lost write response is not retried; on failure inspect the preserved state and verify revocation. Do not interpret the test as production development authorization or complete isolation.

Run focused mock tests with `python3 -m unittest discover -s tests -p 'test_omnigent_cli_smoke.py' -v`. Actual operator consent, native session creation and process verification require the supervised live smoke test.

## Operator CLI wave manifests

After the one-hour smoke test has passed, the same script can preview and launch a bounded batch without creating Omnigent sessions in the UI. The read-only smoke remains the default when no manifest is supplied. This manual operator path is still distinct from Authentik-backed browser launch approval; it creates native sessions but not Omnigent projects or issue-lifecycle records.

Create a private JSON file as the Linode operator. Example (replace the IDs, handoff and repositories for each new wave):

```json
{
  "version": 1,
  "wave_id": "example-wave",
  "sessions": [
    {
      "id": "example-job",
      "worker": "ai-rooted",
      "lease_hours": 6,
      "description": "Example development job",
      "repositories": [
        {"name": "RayzorDuff/RootedOps", "branch": "main", "profiles": ["develop", "issues"]}
      ],
      "handoff": "Read AGENTS.md and the assigned issue. Work on a topic branch, run tests, and publish a draft PR."
    }
  ]
}
```

- One to twelve sessions; the first repository is the session working directory. Each checkout is a sibling under its own managed assignment directory. Only the live-qualified `ai-rooted` Claude host is supported; grants are shared-UID, not isolation. Do not launch confidential/untrusted workloads alongside public work on that account.
- Each job has a unique ID, lease of 1–12 whole hours (or the lesser configured limit), description and handoff. Each repository has an explicit branch and capability profiles: `read`, `develop` (contents and pull requests), `issues`, or `workflows` (only when necessary). The launcher does not broaden standing GitHub policy. For public repositories without an explicit `sha`, the preview resolves the branch head without operator credentials. Supply a reviewed 40-character commit SHA explicitly for private repositories; the checkout must match it and the named branch. No secrets belong in the manifest.
- Preview the entire wave with `python3 scripts/omnigent_cli_smoke.py --manifest ~/wave.json`. Resolve any missing standing repository eligibility separately. Confirm the public work and existing sessions are compatible; check the maintenance hold with the operator. Then use `python3 scripts/omnigent_cli_smoke.py --manifest ~/wave.json --apply`. This regenerates the plan and pins the exact revisions shown for the interactive `LAUNCH <wave_id>` confirmation.
- The default native Claude permission mode is `acceptEdits` (Bash may request operator approval). To explicitly select native Auto for every session in a wave, append `--permission-mode auto` to both the preview and apply commands. The requested mode is shown in the plan, approved with the batch and recorded in its private receipt. Auto is not a bypass of the Claude permission policy, does not guarantee prompt-free execution and is not an isolation boundary. Check the effective mode in Omnigent; the launcher requests it, but does not independently verify native mode activation. No manifest schema change, unsafe permission bypass or change to the read-only smoke path.
- Each job is dispatched serially (the workers then run concurrently): exclusive workspace creation, pending broker grant, checkouts, native session creation and binding, exact checkout and scope checks, managed Claude readiness, read checks per repository and dry-run push for contents-write repositories, and one prompt. A dry-run push does not establish that branch rules permit publication. Browser approval remains UNVERIFIED; all other required checks must pass. Leases expire automatically; this does not stop the Claude process or delete its work.
- A mode-0600 operator receipt in `~/.local/state/rootedops/omnigent-cli/<wave_id>.json` records the plan and each job's stage/session before effects. Keep it private (it contains handoffs). The same wave ID cannot be applied twice; held jobs are launched with `--resume`. On failure, later jobs are not started, the current incomplete grant is targeted for revocation, and prior dispatched jobs are untouched. Inspect broker state, the receipt and Omnigent for uncertain operations; do not delete the receipt and rerun, or automatically resend a prompt. For other unstarted jobs, prepare a new wave ID after reconciliation. No automatic resume, cleanup, maintenance release, production deployment or permission widening.
- A fresh one-hour operator access token may be necessary before applying the wave; the worker's independent repository lease can outlast that token. The supervised read-only smoke and live write-capable multi-repository launches have been exercised. For a new host or deployment, start with a supervised small batch and inspect the sessions. Check `rootedops-github capacity` before starting additional waves. Priority, dependencies, deferral and resume are described in [host capacity and admission](agentworks-capacity.md#supervised-waves); the launcher enforces capacity only when admission is on.

## Export wave completion reports

Run as the operator from a RootedOps checkout. If the dedicated device token
has expired, renew it using `python3 scripts/omnigent_cli_smoke.py --authorize`.
The collector reuses that token and the pinned Omnigent API; it issues GETs only.
No worker GitHub lease or active worker process is required to read accessible
session history.

```bash
python3 scripts/omnigent_wave_reports.py --wave wave04-public
python3 scripts/omnigent_wave_reports.py --all-public --completed-only
```

The exporter discovers dispatched jobs from the private operator receipts in
`~/.local/state/rootedops/omnigent-cli/`. Non-dispatched jobs are not queried.
It reads up to 12 recent assistant text messages per session (oldest first
within the returned window; `--max-reports` accepts 1–50). User messages,
tool calls, tool results, raw receipt handoffs and other item types are not
exported. Reports and status are observations, not proof that the assigned
work is finished or accepted. `--completed-only` selects idle, failed or
completed candidates without observed pending approval/input; it does not
establish that background processes stopped, work was published, or CI passed.

Public exports require a public-labeled wave and only repositories on the
reviewed public allowlist (RootedOps, MushroomProcess, SignatureGate,
SignatureGate-Appsmith, BookWorks and mailflow under the existing owner).
Review current repository visibility before adding another repository with
`--public-repo OWNER/REPO`. Receipt scope is the original launch scope;
it cannot prove the session never received additional access. Public labels,
the allowlist and basic secret redaction **do not certify content for
disclosure**. Review the full report before sharing or feeding it to another
worker, particularly if an assignment changed or a session handled private
data.

For one confidential wave, explicitly select it and mark the output private:

```bash
python3 scripts/omnigent_wave_reports.py --wave WAVE_ID --private
```

Do not combine private waves into public reports or publish raw reports to
GitHub. The default destination is the operator's home directory
(`--output-dir` changes it). Files are created atomically with mode 0600,
named `wave-reports-public-YYYYMMDD-HHMMSS.json` or the corresponding
`private` name (UTC). An existing export is not overwritten. The JSON
records collection status separately from the observed session status.
Deleted/unavailable sessions and API errors are reported without raw
response bodies; a failed collection or exhausted page budget returns
a nonzero exit status even when a partial file was written. An idle
session with no assistant reports is not evidence of completion.

## Troubleshooting

| What you see | What to do |
|---|---|
| "Refused before any access was granted" or `[incompatible_host]` | Choose a host that reports the harness ready, or install and sign it in on that account. |
| "could not be exchanged: … HTTP 403 without an OAuth answer" | Something in front of the provider refused the server. Check the edge's security events for the server's address. |
| "… invalid_client" | Client ID wrong, provider not **Public**, or redirect URI differs from `redirect_uri`. |
| "… invalid_grant" on a real approval | The code expired or was used twice: preview and approve again. If it repeats, check the server's clock. |
| "host service runs an older launcher" | Restart `omnigent-host` for that account when idle, then start another launch. |
| The page is not served (HTTP 200, different page) | Run `bash scripts/omnigent_rollout.sh verify`; it reports mounted files the server cannot read. |

`rootedops-github check-approval` sends a deliberately invalid code to the token endpoint at any time and expects `invalid_grant`. A pass shows the endpoint is reachable from this host as AgentWorks and refuses that code. It does **not** show that authorization works: sign-in, consent, the signing key, claims and the approver are not exercised, and Authentik also answers `invalid_grant` when the authorization-code grant is not enabled. Only a real launch shows it.

Change an edge rule only if the versioned request itself is refused, and review it first: allow `POST` to the provider's `/application/o/token/` from the server's public address only, skipping only the single rule that the security event names. That rule lets this address reach the token endpoint unfiltered by it; authentication, PKCE and TLS are unchanged. Verify with `check-approval`; roll back by disabling the rule.

## External connectors

Managed sessions start with claude.ai connectors and the MCP servers of account-synced plugins turned off (`ENABLE_CLAUDEAI_MCP_SERVERS=false`, `CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS=1`). The second setting is not in the published Claude Code reference; it was checked with `claude mcp list` on Claude Code 2.1.358, so recheck after upgrades. Plugin **skills** still load, and other harnesses' connectors are not covered. Start a managed worker and confirm that `/mcp` lists no unrelated server.

## Recovery

The [backup](backup-and-recovery.md) captures the broker's `launch` section and public key. To restore, copy the section to `/etc/agentworks/launch.json`, write `launch_public_key_pem` to the `public_key` path, review host IDs for the rebuilt host, and deploy. Pending previews and assignments are never restored.

## Limits

- The button is added to the web application's page by a small script tag: Omnigent 0.24.0 has no supported way to link to a server page from its navigation.
- Checks run through the session's shell, in the runner environment every harness inherits. They do not drive the harness's own shell tool. The dry-run push does not test branch rules.
- You can still type into the session before its checks finish; the page only withholds the task.
- Workspaces are standalone clones under `~/omnigent-workspaces/managed/`. The issue is recorded on the assignment, project and session, but these launches are not in the [issue lifecycle](omnigent-issue-lifecycle.md) registry: no automatic completion, issue closure, checkpoint or cleanup.
- Sessions sharing a Linux account are not isolated from each other.
- The Dell is an inference endpoint, not a worker host, so the host list does not show it ([#286](https://github.com/RayzorDuff/RootedOps/issues/286)).

## Acceptance

Use a disposable repository first. Record the commit and each result.

1. Sign in to Omnigent, open **Start a worker**, and preview a launch for the disposable repository. Confirm that the first approval only authorizes the repository and the second starts the worker.
2. Cancel one consent; approve with a user who is not the operator; approve a preview left longer than 15 minutes; reload the page after an approval. Each must grant nothing.
3. In the worker: push a disposable branch, open and close a pull request, read checks, and confirm that a repository outside the plan is refused. Confirm `/mcp` shows no unrelated connector.
4. Confirm that nothing available in a worker session can approve a launch.
5. `hold` shows `launch_page: updated` and a preview is refused; `resume-work` restores it.
6. Confirm that expiry and **Revoke access** stop `git` and `gh`, and that an existing session and a restarted host are unaffected.

## Queued work

The supervised launcher keeps jobs across waves in the orchestration store (`~/.local/state/rootedops/ai-orchestration.db` of the operator). It is not a scheduler: nothing is launched until you run it and approve.

```bash
python3 scripts/omnigent_cli_smoke.py --manifest wave.json --enqueue   # queue; launches and grants nothing
python3 scripts/omnigent_cli_smoke.py --queue                          # states, reasons and what is eligible
python3 scripts/omnigent_cli_smoke.py --queue-run                      # preview
python3 scripts/omnigent_cli_smoke.py --queue-run --apply              # approve and launch what is eligible now
python3 scripts/omnigent_cli_smoke.py --queue-done WAVE/JOB            # you confirm it is finished
python3 scripts/omnigent_cli_smoke.py --queue-cancel WAVE/JOB
```

- Jobs take the same fields as [wave manifests](#operator-cli-wave-manifests). `after` may also name `WAVE/JOB` of an earlier submission.
- Eligible jobs go by priority, then age. A dependency is met only by `--queue-done`.
- A job refused for capacity or a provider cooldown (`--failures`) stays `pending` with the reason.
- A queued job lapses after 7 days. Submitting the same job again changes nothing; a changed job needs a new `wave_id`.
- A job that may have reached provisioning is `uncertain` and never dispatched again. Inspect it, then mark it done or cancelled and submit new work under a new `wave_id`.
- One run takes jobs from public-labelled waves, or from a single other wave; the rest wait for the next run. The first eligible job decides.
- `--status --manifest` does not apply to a queue run; its receipt path is shown by `--queue`.
- A run's receipt is wave `queue-public-…` or `queue-…`, with job IDs `WAVE-JOB`. [Export](#export-wave-completion-reports) the first like any public wave, and the second with `--wave ID --private`.

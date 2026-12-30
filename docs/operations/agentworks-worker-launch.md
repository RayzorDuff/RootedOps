# Start a worker from the browser

`https://<omnigent>/agentworks/launch` takes a project, a worker host, an agent, repositories, an issue and a task, shows the exact access, and after one approval does the rest: authorizes and assigns the repositories in the [GitHub App broker](omnigent-github-app.md), clones them at the approved commits, creates the Omnigent project and session, binds the access to that session, checks `git` and `gh` inside it and only then sends the task. No SSH, personal login, session ID copying or environment settings are needed.

It is an [AgentWorks](../engineering/specifications/agentworks.md) function. It is **not deployed or accepted** until the steps below are done and checked.

## Why approval is at the identity provider

Every worker account holds the operator's Omnigent login token, so that its host can connect. A worker can therefore call any Omnigent API as the operator, and being signed in to Omnigent cannot count as approval. The broker grants only when given an ID token that the identity provider signed for this purpose, whose `nonce` is the digest of the exact plan. The page and the server route are conveniences and are trusted for nothing except showing you the plan.

This holds only while **no worker can sign in as an approver**. Do not store an approver's password, passkey or identity-provider browser session on a worker account or in a browser that a worker can drive. A compromised Omnigent server could show one plan and ask you to approve another; the broker's audit records what was actually granted.

## One-time setup

Operator only, with no worker session active on a host being restarted.

1. **Identity provider** (Authentik): create an OAuth2/OpenID provider and application used for nothing else.
   - Public client, implicit grant (`id_token`), scopes `openid` and `email`.
   - Strict redirect URI `https://<omnigent>/agentworks/launch`.
   - An **explicit consent** authorization flow, so every approval is a deliberate click.
   - RS256 signing key. Export its certificate's public key: `openssl x509 -in certificate.pem -pubkey -noout`.
   - Restrict the application to the operator. Turn on including claims in the ID token.
2. **Broker** (as root): [reinstall](omnigent-github-app.md#install) from the approved commit, save the public key as `/etc/rootedops/github-broker/approval.pub.pem` (root-owned, not group or world writable) and add to `config.json`:

   ```json
   "launch": {
     "issuer": "https://<authentik>/application/o/<slug>/",
     "client_id": "<client id>",
     "authorization_endpoint": "https://<authentik>/application/o/authorize/",
     "public_key": "/etc/rootedops/github-broker/approval.pub.pem",
     "approvers": ["<sub claim, or a verified email>"],
     "hosts": {"<omnigent host id of ai-rooted>": "ai-rooted"},
     "max_hours": 12
   }
   ```

   Take `issuer` and `sub` exactly from the provider's token preview. An email counts only if the token does not mark it unverified. `GET /v1/hosts` lists host IDs. Restart `rootedops-github-broker`; with no `launch` section it behaves as before, and with an incomplete one it refuses to start.
3. **Worker hosts:** restart each account's `omnigent-host.service` so the [launcher](omnigent-github-app.md#omnigent-host-launcher) picks up managed cloning. The launcher drop-in must already be installed.
4. **Server:** add `docker/docker-compose.omnigent-launch.yml` to the rollout's `compose_override_files` and [roll out](omnigent.md#repeatable-rollout). The broker must be running first. Only its `launch` socket directory is mounted.

Roll back by removing the override and the `launch` section. Revoke anything still open with `rootedops-github revoke ID`; checkouts and sessions are left alone.

## Use

Open the page while signed in to Omnigent. The plan lists the account, workspace, expiry, each repository's permissions and starting commit, and marks any **new or expanded repository authorization**, which the same approval creates and which stays after the assignment ends.

If a step fails, the task has not been sent. Read the message, then **Retry** (completed steps are not repeated) or **Revoke access**. Commits use the Git identity already configured for the account; with none, the clone records the account name and a GitHub noreply address.

A clone left half-finished is never overwritten: revoke and start again. Keep the tab open until "Ready"; a closed tab leaves an assignment that expires by itself.

**Renew** needs another approval and keeps the repositories, permissions, workspace and session. It is offered in the tab that started the worker; otherwise start again. Expired assignments are not revived. GitHub tokens inside an active assignment renew by themselves.

## External connectors

Managed sessions start with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, so Claude Code does not load the signed-in account's claude.ai connectors (mail, calendar, files). This does **not** cover MCP servers installed by Claude Code plugins, or the connectors of other harnesses. Before assigning managed work, check `/mcp` in a worker on each account and disable or uninstall unrelated plugin servers. It takes effect after the broker reinstall and host restart, and is not yet verified in a live session.

## Limits of this increment

- The page is reached by its address; there is no sidebar entry in the Omnigent web application yet.
- Readiness checks run through the session's shell, in the runner environment every harness inherits. They do not drive the harness's own shell tool, and they **do not test a write**.
- Nothing stops you typing into the session before its checks finish; the page only withholds the task.
- The Dell is an inference endpoint, not a worker host, so the host list does not show it. Its agent stays withheld until it passes qualification ([#286](https://github.com/RayzorDuff/RootedOps/issues/286)).
- Workspaces are standalone clones under `~/omnigent-workspaces/managed/`, not tracked by the [issue lifecycle](omnigent-issue-lifecycle.md) registry: no automatic completion, issue closure, checkpoint or cleanup.
- Sessions sharing a Linux account are not isolated from each other.
- A maintenance `hold` does not block this page. Stop using it, or stop the broker, during maintenance.
- Recovery captures neither the `launch` section nor the public key. After a rebuild, set them up again.

## Acceptance

Use a disposable repository first, then one real project. Record the commit and each result.

1. Start a worker for a new repository and for an already authorized one, on each worker account and harness you intend to use.
2. In the worker: `git push` a disposable branch, open and close a pull request, read checks, and confirm that a repository outside the plan is refused.
3. Confirm that expiry and **Revoke access** stop `git` and `gh`, and that a restarted host keeps the session's access.
4. From a worker shell, confirm the Omnigent token cannot approve a launch.

# Keep conversations away from worker accounts

A worker account that signs in to Omnigent as you can read every conversation you can. This guide gives each worker its own identity and has the server hold to it. Why and what it does not cover: [decision](../engineering/decisions/agentworks-conversation-isolation.md). Every step that changes an installation needs operator approval.

> Until this is active, treat every conversation as readable by every worker session. Do not import more private history.

## What you get

| Who | Can see | Can run |
| --- | --- | --- |
| Operator identity | Everything it could before, plus every worker session | Chat agents, on a chat host |
| Worker identity | Its own sessions and what you share with it | Any agent, on its own hosts |
| Anyone else signed in | Their own sessions | Chat agents |

## What changes for you

- You can no longer start or relaunch a development session as yourself. Sign in as the worker identity (a separate browser profile) to start one, or use the [wave launcher](agentworks-worker-launch.md#operator-cli-wave-manifests) with one token file per worker identity, approved while signed in as it, and one wave per identity.
- Development sessions you created earlier keep their history but do not run again. To discuss one, fork it to a chat agent.
- Worker sessions appear to you under **Shared with me**. You can open, search, message and delete them. You cannot start a new runner for them.
- Finish or checkpoint active work first. Activation restarts the server and every host.

CI runs the [launch page](agentworks-worker-launch.md) script from preview to revocation signed in as a non-administrator worker identity with isolation enforced, with a stand-in browser and identity provider. Not yet tried: a real browser and Authentik. There, the approval redirect must be signed in as an approver even though that browser profile is signed in to Omnigent as the worker; confirm this in step 6 before relying on it.

## Set up

### 1. Identities

In Authentik, create one user per worker account (for example `ai-dank`), bound to the Omnigent application only, with an address in `OMNIGENT_OIDC_ALLOWED_DOMAINS`. Never add them to `/data/admins` or to the approval application used by the launch page.

The operator can prepare disabled internal identities from the command line using [the staging script](../../scripts/agentworks_authentik_identities.py). Run from a reviewed checkout on the Authentik host. Supply explicit worker email addresses, which may belong to different organizations. Each domain must be deliberately allowed by Omnigent before activation; the domain is not a grant of application access, repository privileges, provider credentials or historical recall:

```bash
sudo docker exec -i \
  -e AGENTWORKS_IDENTITY_EMAILS=ai-worker1@one.example,ai-worker2@two.example \
  -e AGENTWORKS_IDENTITY_ACTION=plan \
  authentik-server ak shell -c 'exec(compile(__import__("sys").stdin.read(), "agentworks_authentik_identities.py", "exec"))' \
  < scripts/agentworks_authentik_identities.py
```

The plan reports application bindings and checks the initial operator-only Omnigent configuration. After reviewing it, repeat with `AGENTWORKS_IDENTITY_ACTION=stage` to create disabled workers with unusable passwords and a dedicated nonprivileged group, `agentworks-workers`. No application bindings or existing users are changed. Repetition is a no-op for the exact staged state; unexpected existing identities, privileges or bindings are refused. The script uses the Authentik ORM; qualify the complete procedure against a disposable instance before relying on it for recovery.

Before enabling sign-in, separately review every application (including expression policies that grant access by email domain or source), enrollment and recovery flows, and the scope of the Omnigent and approval applications. For the initial single-group Omnigent configuration, repeat the command with `AGENTWORKS_IDENTITY_ACTION=bind-plan` to preview, then `AGENTWORKS_IDENTITY_ACTION=bind` after approval. It preserves the original operator binding, adds only the worker group as a separate positive binding and changes the application to **Any** evaluation in a transaction. Both operations require the exact disabled staged identities, no unexpected group membership, inherited groups, roles or other group bindings. A repeat of `bind-plan` or `bind` confirms the exact bound state without changes. Before any worker is enabled or given a password, `AGENTWORKS_IDENTITY_ACTION=unbind` restores the initial operator-only configuration and leaves the staged identities disabled; it refuses after activation. Do not modify the approval application. The binding step must still be qualified against Authentik and real login policy evaluation. Verify that worker accounts cannot access unrelated applications; configure unique credentials through a protected operator procedure. Do not enable workers or rely on isolation until these checks and the remaining steps below are complete. This staging command does not stop any workers or rotate credentials. Do not store passwords or instance-specific configuration in Git.

If you use chat, give it a Linux account of its own with no repositories, worktrees or worker assignments. It signs in as you. The chat host is independent of the worker identities and their organizational email domains. An operator may converse about any authorized organization or personal topic. Select the project for organization and the explicitly scoped `chat-PROVIDER-SCOPE` agent for recall, or an unscoped `chat-PROVIDER` for no recall (see [chat configuration](agentworks-chat.md)). Do not infer scope from the provider, host, or email domain. The desired native flow should permit scope and provider selection independently; the current managed activation only configures one scope. The current isolation boundary is the authenticated identity, not a conversation topic: a project or recall filter is not a separate security principal. Provider-independent, per-session scope enforcement and fail-closed cross-scope recall are follow-up requirements, not delivered by identity staging. Never copy the operator login to a development worker to obtain this functionality.

### 2. Name them

Copy [the example](../../config/agentworks/isolation.example.json) to a private path on the server and list each identity exactly as `GET /v1/me` reports it. In the server's `.env`:

```text
AGENTWORKS_ISOLATION_POLICY=/home/OPERATOR/.config/rootedops/isolation.json
ROOTEDOPS_ISOLATION=audit
```

The file holds no secret, but the host backup does not include it: keep a copy.

### 3. Audit

Add `docker/docker-compose.omnigent-isolation.yml` to `compose_override_files` and [roll out](omnigent.md#repeatable-rollout). `audit` changes nothing and logs `audit (would refuse)` for each session that `enforce` would stop:

```bash
"${DC[@]}" logs omnigent | grep rootedops.isolation
```

### 4. Sign each worker host in as itself

For one account at a time, after its sessions have ended:

```bash
omni host stop
pgrep -u "$USER" -af omnigent              # nothing of the old host or its runners may remain
cp -p ~/.omnigent/config.yaml ~/.omnigent/config.yaml.before-isolation
omnigent logout https://omnigent.example.net
```

Omnigent refuses a host ID registered to another owner, so remove `host.host_id` from `~/.omnigent/config.yaml` to get a new one. Then sign in as the worker identity and start the host:

```bash
omnigent login https://omnigent.example.net
omni host enable --server https://omnigent.example.net
```

Delete search indexes built with your login, then rebuild from the worker's own sessions:

```bash
rm -rf ~/.local/state/agentworks-memory/scopes
agentworks-memory sync
```

Update everything that names the old host ID: chat agents (`--claude-host`, `--provider-host`), launch authorizations and assignments.

### 5. Enforce and end old logins

Set `ROOTEDOPS_ISOLATION=enforce`. In the same rollout replace `OMNIGENT_OIDC_COOKIE_SECRET` (`openssl rand -hex 32`). This signs everyone out and ends every refresh grant, including copies of your login left on a worker account. Sign in again on your own devices, the chat host and each worker host, and authorize launcher tokens again. A device client secret kept on a worker account must be replaced too.

Rotation does not affect runner binding tokens. The server refuses them for sessions that may no longer execute, but only while enforcement is on.

### 6. Check

On each account:

```bash
python3 scripts/agentworks_isolation.py check --server https://omnigent.example.net \
  --role worker --policy isolation.json        # chat account: --role chat
```

It asks the server only who the login is. Then, with a synthetic conversation created as yourself, confirm that under each worker identity the sidebar, search and its direct URL show nothing; that you see a worker's new session under **Shared with me**; and that choosing a chat agent on the wrong host is refused.

In **Settings → Sharing**, turn public sharing off. The server ignores public grants either way; this keeps the interface honest and holds if you roll back.

## Give a worker some history

Open the conversation, **Share**, add the worker identity with **Read**. That identity can read that conversation and nothing else of yours; remove the share to take it back. Every session of that account can read it while the share stands.

## Roll back

Set `ROOTEDOPS_ISOLATION=off` or remove the override and roll out. Conversations, shares and imports are kept. **This restores no protection to anything**: old public grants work again, and a host signed in as you has your access again. Worker hosts can stay on their own identities. To return one to your login, restore its saved `config.yaml` and sign in.

## Verify a change to this code

```bash
python3 scripts/agentworks_isolation_acceptance.py --omnigent /path/to/bin/omnigent
```

It starts a throwaway server and hosts with synthetic identities, reproduces the exposure, then tries every route the server publishes under each worker identity.

## Limits

- One identity is one boundary. Sessions of the same worker account can read each other.
- The server administrator, database, backups and model providers are outside this control.
- Verified for Omnigent 0.24.0 only; the server refuses to start `audit` or `enforce` on another version. Run the acceptance test before any upgrade.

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

CI runs the [launch page](agentworks-worker-launch.md) script from preview to revocation signed in as a non-administrator worker identity with isolation enforced, with a stand-in browser and identity provider. CI also runs the identity script against a disposable Authentik of the deployed version, with Omnigent signing in through it. Not yet tried: your installation's own applications, mappings, sources and policies, a real browser, and launch approval from a browser profile signed in as a worker; steps 2 and 6 check these.

## Set up

Do the steps in order. Each is a separate production approval. Until step 7 nothing is protected, and until step 4 nothing you already use changes.

### 0. Before you start

- Take a verified backup of Omnigent and Authentik, and keep a copy of the server's `.env`.
- Keep the remaining private imports withheld.
- Deploy from a clean checkout of the approved commit. Set `SHA` to it.
- Have an Authentik recovery administrator that is not one of the identities below.

Worker identities need **no mailbox**. The address is the name Omnigent knows the identity by. Nothing is sent to it, and recovery is done by you, not by email. Create no mailbox, license or paid account for them.

### 1. Identities and the application binding

[The identity script](../../scripts/agentworks_authentik_identities.py) runs inside Authentik's shell on the Authentik host, one action at a time, each in one transaction. Define a helper from the reviewed checkout. The script is passed as an argument so that standard input stays free for a password:

```bash
EMAILS=ai-dank@dank.example,ai-rooted@psyche.example,ai-edanks@edanks.example   # your three
identity() {   # identity ACTION [extra docker exec options]
  sudo docker exec -i -e AGENTWORKS_IDENTITY_EMAILS="$EMAILS" -e AGENTWORKS_IDENTITY_ACTION="$1" "${@:2}" \
    authentik-server ak shell -c "$(cat scripts/agentworks_authentik_identities.py)"
}
```

| Action | Changes |
| --- | --- |
| `plan`, then `stage` | Creates disabled users with unusable passwords in the nonprivileged group `agentworks-workers` |
| `bind-plan`, then `bind` | Adds that group to the Omnigent application beside your operator group; nothing else |
| `status` | None. Shows each worker's UUID and state |
| `access` | None. Evaluates every application and the Omnigent email claim for each worker |

Staging and binding again is a no-op. An identity, group or binding that differs from what the script would have made is refused, not adopted or repaired. Organizations keep the addresses you staged; the script never matches or links an account by address.

### 2. Make each worker acceptable, and only to Omnigent

```bash
identity access
```

`ACCESS: BLOCKED` names the reason per worker. Resolve each before going on:

| Reported | Do |
| --- | --- |
| `also admitted to: APP` | `APP` admits the worker, usually because it has no binding. In Authentik, bind it to the people who should have it, then check that you still can open it |
| `mapping … does not report this address as verified` | Omnigent accepts only a verified address. Run `identity claims-plan`, then `identity claims`, which replaces authentik's stock email mapping on the Omnigent provider only. If the provider already has its own mapping, the script will not replace it, because your login may depend on it: add the rule in [`omnigent_verified_email.py`](../../config/authentik/omnigent_verified_email.py) to it yourself, keeping your own case working |
| `sources that link accounts by matching address or name` | Change the source to match by identifier, or, if you need it and control that provider's accounts, rerun with `-e AGENTWORKS_ACCEPT_SOURCE_LINKING=slug` |
| `can change its own email` | Turn off self-service address and username changes in Authentik's system settings |

The report evaluates policies without a real sign-in, so a policy that depends on the request or the source can behave differently. Step 7 checks the real thing. Do not bind a worker to `agentworks-approval`.

Sign in to Omnigent yourself, in a private window, after any change here. To undo `claims`, select the provider's original email mapping again in Authentik.

### 3. Passwords

Generate one password of at least 24 characters per worker in your password manager, which is its only other copy. The script reads it from standard input, so it is in no command line, environment, file or log:

```bash
identity status
read -rs -p "Password for ai-dank: " PASSWORD; echo
printf '%s\n' "$PASSWORD" | identity set-password -e AGENTWORKS_IDENTITY_USER=ai-dank -e AGENTWORKS_IDENTITY_UUID=UUID
unset PASSWORD
```

The identity stays disabled.

### 4. Server preparation

Back up `.env`, then set, keeping your existing domain:

```text
OMNIGENT_OIDC_ALLOWED_DOMAINS=edanks.com,dankmushrooms.net,rootedpsyche.org
AGENTWORKS_ISOLATION_POLICY=/home/OPERATOR/.config/rootedops/isolation.json
ROOTEDOPS_ISOLATION=audit
```

Allowing a domain admits nobody by itself: Authentik's application binding still decides, and it lists your operator group and the workers. Never add a worker to Omnigent's `/data/admins`.

The policy file is a copy of [the example](../../config/agentworks/isolation.example.json) with each identity exactly as `GET /v1/me` will report it. It holds no secret and the host backup does not include it. Add `docker/docker-compose.omnigent-isolation.yml` to `compose_override_files`, then [roll out](omnigent.md#repeatable-rollout). This recreates the server:

```bash
bash scripts/omnigent_rollout.sh plan  --approved-sha "$SHA"
bash scripts/omnigent_rollout.sh apply --approved-sha "$SHA"
bash scripts/omnigent_rollout.sh verify
sudo docker logs omnigent 2>&1 | grep rootedops.isolation
```

`audit` changes nothing and logs `audit (would refuse)` for each session `enforce` would stop. Use your server container's name if it differs.

### 5. Chat account and private import files

Create an account used for nothing else, with no repositories, worktrees, assignments or GitHub access:

```bash
sudo adduser --disabled-password --gecos "AgentWorks chat" ai-chat
sudo loginctl enable-linger ai-chat
sudo install -d -o ai-chat -g ai-chat -m 0700 /home/ai-chat/agentworks-chat
```

Install the pinned Omnigent for it as for a worker host, sign it in **as yourself** (`omnigent login SERVER`), and sign in the providers you want there (for Claude chat, `claude auth login` with your existing subscription). Then follow [chat setup](agentworks-chat.md#managed-activation-claude-subscription) with `"account": "ai-chat"`, and bind providers to hosts with `--provider-host`. A provider is available only where it is signed in.

Omnigent's authorization does not protect files on a Linux account. The ChatGPT import's private directory, holding the export, manifests, **import state ledger** and staged context, and any chat transcripts left from earlier chat on a worker account, must not stay readable by a worker. Move the import directory to `ai-chat` or to your own account, keeping it mode `0700`, and do not open its contents:

```bash
sudo cp -a /home/ACCOUNT/PRIVATE_DIR /home/ai-chat/agentworks-import
sudo chown -R ai-chat:ai-chat /home/ai-chat/agentworks-import
sudo chmod 0700 /home/ai-chat/agentworks-import
sudo diff -rq /home/ACCOUNT/PRIVATE_DIR /home/ai-chat/agentworks-import   # no output before removing the original
```

Remove the original only after that check and your backup. The ledger is what prevents duplicate imports; never recreate it.

### 6. Move one worker, then the others

Start with an account that has no active session. Record what names its host:

```bash
omni host status; grep -n host_id ~/.omnigent/config.yaml
sudo rootedops-github list            # as the operator: open assignments, by account
```

Activate that identity only:

```bash
identity activate -e AGENTWORKS_IDENTITY_USER=ai-rooted -e AGENTWORKS_IDENTITY_UUID=UUID
```

Then on that account, signing in to Authentik **as the worker** in a separate browser profile:

```bash
omni host stop
pgrep -u "$USER" -af omnigent              # nothing of the old host or its runners may remain
cp -p ~/.omnigent/config.yaml ~/.omnigent/config.yaml.before-isolation
omnigent logout https://omnigent.example.net
```

Omnigent refuses a host ID registered to another owner, so remove `host.host_id` from `~/.omnigent/config.yaml` to get a new one. Then:

```bash
omnigent login https://omnigent.example.net
omni host enable --server https://omnigent.example.net
rm -rf ~/.local/state/agentworks-memory/scopes    # search indexes built with your login; not the import ledger
agentworks-memory sync                            # only if this account uses recall
```

Replace the old host ID everywhere it is named: the broker's `launch.hosts` and `launch.templates` ([launch setup](agentworks-worker-launch.md)), chat `--claude-host` and `--provider-host`, and any private runner file. Assignments are tied to sessions you own, which will not run again: `revoke` them and start replacements signed in as the worker. Their workspaces and unpublished changes stay on disk.

Launch one worker from the launch page with real Authentik. Approval must be given as **yourself** although that browser profile is signed in to Omnigent as the worker; if Authentik reuses the worker's sign-in, stop and resolve it before the other accounts. Then repeat this step for each account.

### 7. Enforce and end old logins

Set `ROOTEDOPS_ISOLATION=enforce`. In the same rollout replace `OMNIGENT_OIDC_COOKIE_SECRET` (`openssl rand -hex 32`). This signs everyone out and ends every refresh grant, including copies of your login left on a worker account. Sign in again on your own devices, the chat host and each worker host, and authorize launcher tokens again. A device client secret kept on a worker account must be replaced too.

Rotation does not affect runner binding tokens. The server refuses them for sessions that may no longer execute, but only while enforcement is on.

### 8. Check

On each account:

```bash
python3 scripts/agentworks_isolation.py check --server https://omnigent.example.net \
  --role worker --policy isolation.json        # chat account: --role chat
```

It asks the server only who the login is. Then create a synthetic conversation as yourself and confirm, under each worker identity:

- the sidebar, search and its direct URL show nothing;
- opening Authentik's library shows Omnigent only, and the admin interface is refused.

And as yourself: a worker's new session appears under **Shared with me**; a chat agent on the wrong host is refused; each provider you offer answers one prompt on its host, or is not offered.

In **Settings → Sharing**, turn public sharing off. The server ignores public grants either way; this keeps the interface honest and holds if you roll back.

Only after every check passes, import the remaining history.

## Which context a chat uses

The organization in a worker's address says nothing about what it may read, and neither does a chat's provider. You choose the context when you start a chat, by choosing `chat-PROVIDER-SCOPE`; scopes are the Omnigent projects you name in [chat setup](agentworks-chat.md), such as Dank Mushrooms, Rooted Psyche, personal or family. Workers have no scope of yours unless you share a conversation with them.

## Give a worker some history

Open the conversation, **Share**, add the worker identity with **Read**. That identity can read that conversation and nothing else of yours; remove the share to take it back. Every session of that account can read it while the share stands.

## Roll back and recover

Undo only as far as the step that failed.

| Problem | Do | Effect |
| --- | --- | --- |
| A worker identity misbehaves | `identity deactivate -e AGENTWORKS_IDENTITY_USER=NAME` | Disables it and ends its Authentik sessions and tokens. Sessions Omnigent already issued last up to their lifetime; rotate the cookie secret to end them now |
| The binding is wrong | Deactivate every worker, then `identity unbind` | Omnigent admits your operator group only. Identities stay, disabled. If an identity or binding no longer matches what the script made, it refuses: remove the worker group's binding in Authentik and set the application back to **All** |
| A worker host does not connect | Restore `config.yaml.before-isolation`, sign in again | That account runs under your login again, with your access |
| Enforcement breaks work | `ROOTEDOPS_ISOLATION=off` or remove the override, and roll out | **Restores no protection to anything**: old public grants work again, and a host signed in as you has your access |
| A password is lost | Deactivate, then `set-password` and `activate` | No mailbox recovery exists or is needed |
| The server or Authentik is rebuilt | Restore both from backup, restore `.env` and the policy file, run `identity status` and `identity access` | A restored Authentik keeps UUIDs; if they differ, stop and reconcile by hand |

Conversations, shares and imports are kept by every row.

## Verify a change to this code

```bash
python3 scripts/agentworks_isolation_acceptance.py --omnigent /path/to/bin/omnigent
```

`tests/agentworks_authentik_acceptance.py` does the identity part and runs only on a disposable CI runner.

It starts a throwaway server and hosts with synthetic identities, reproduces the exposure, then tries every route the server publishes under each worker identity.

## Limits

- One identity is one boundary. Sessions of the same worker account can read each other.
- The server administrator, database, backups and model providers are outside this control.
- Verified for Omnigent 0.24.0 only; the server refuses to start `audit` or `enforce` on another version. Run the acceptance test before any upgrade.

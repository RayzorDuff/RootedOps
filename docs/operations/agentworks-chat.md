# Chat, history search and ChatGPT import

Use Omnigent as an ordinary conversational assistant, search earlier conversations, and bring selected ChatGPT history into it. Deploying any part of this is an operator action.

## What a chat agent is

A `chat-…` agent in Omnigent's own **New session** list answers questions. It cannot run commands, read or change files or start workers, and needs no repository, worktree or worker assignment. Omnigent stays the only interface: projects, rename, archive, delete, fork and search are its own.

Omnigent 0.24.0 runs every conversation on a connected host, so each chat host has one **empty folder** for chat. The web interface remembers the folder and agent after the first use. Choosing another folder is refused, currently with only a "Something went wrong" banner.

| Agent | History it can search |
| --- | --- |
| `chat-PROVIDER` | None |
| `chat-PROVIDER-SCOPE` | Only the conversations in that scope |
| `chat-claude-web` | None. It can [search the web](#web-search) and nothing else |

To group a conversation with a project, choose the project when you create the session. A project never grants repository or execution access, and does not decide what a chat agent can search: the agent's scope does.

Omnigent lists some session tools to every agent. A deny-all policy refuses them when called, so a chat cannot list, read or message other sessions through them. The first two rules below apply to every chat session whether launch enforcement is `off`, `audit` or `enforce`:

- only an agent in the rendered chat list, unchanged since rendering, with a listed harness and model;
- only in a listed chat folder, and no terminal, shell command, direct tool call or other endpoint that would act.

Worker sessions are unaffected. Only in `enforce` do they need an authorization, so only then is forking a chat into a worker agent refused.

## Set up

Steps 1 and 3 need root or the operator; the others run as the account of the chat host.

### 1. Install the search program on the chat host

```bash
sudo apt-get install sqlite3     # only needed to index OpenCode history
sudo bash scripts/install_agentworks_memory.sh
```

It installs the release pinned in `config/agentworks/dejavu.json` ([Dejavu](https://github.com/vshulcz/deja-vu), MIT) after checking its digest. It adds no hooks, edits no agent configuration and starts no service.

### 2. Say what may be searched

Create `~/.config/agentworks/memory.json` with mode `0600`:

```json
{
  "server": "https://omnigent.example.net",
  "native_stores": ["claude", "codex", "opencode"],
  "scopes": {
    "rootedops": {
      "omnigent_projects": ["RootedOps"],
      "native_projects": ["GitHub/RootedOps"]
    }
  }
}
```

`agentworks-memory projects` lists the names to use. Names are exact; there is no wildcard. A conversation in no project, or in a project that no scope names, is not indexed.

Reading Omnigent history needs this account's own login (`omnigent login SERVER`). Only conversations that account owns are indexed, not ones shared with it. An expired login is renewed from its refresh token; if the server refuses, searching fails until you sign in again. Then:

```bash
agentworks-memory sync      # build or refresh the indexes
agentworks-memory status    # last run, records per scope, errors
```

HTTP 403 from `sync` while the web interface works means a proxy in front of the server refused the request; the server itself answers 401 to a missing or expired login. Run `sync` once before first use. After that a search first picks up any new, changed or removed Omnigent conversation in its scope. Claude Code, Codex and OpenCode transcripts refresh in the background once the index is five minutes old, so their newest messages can be missing from one search.

A scope is private unless you name it `NAME:public`. Add `disclose_to` to say which providers may receive it; a search on behalf of any other is refused:

```json
"rootedops": {"omnigent_projects": ["RootedOps"], "disclose_to": ["ollama-dell", "claude"]}
```

Use `claude` or `codex` for a development worker's own harness.

### 3. Add providers and agents

In the chat host account's `~/.omnigent/config.yaml`, name each provider as in `config/agentworks/chat.json`. Keep keys in Omnigent's secret store, not in the file. For example, for the Dell:

```yaml
providers:
  dell:
    kind: local
    openai:
      base_url: http://127.0.0.1:PORT/v1   # the approved Dell tunnel
      api_key: unused
      wire_api: chat
```

For a hosted provider use `kind: key`, its `base_url` from the catalog and `api_key_ref: keychain:NAME`. Then check it, with Omnigent's own Python. The probe reads the model list only:

```bash
~/.local/opt/omnigent-v0.24.0/bin/python scripts/agentworks_chat.py check --probe
```

| Provider | Data it may receive | Condition for no cost |
| --- | --- | --- |
| `ollama-dell` | Private | Local hardware |
| `claude` | Public, or a private scope you approve | The host account's existing Claude subscription login |
| `gemini`, `groq`, `openrouter` | Public only | No billing attached to the project or organization; on OpenRouter a key with a zero credit limit |

The check cannot see billing or remaining quota. Confirm those at the provider. A provider limited to public data never gets an agent that searches a private scope; give a scope holding only public material as `NAME:public`.

**Claude subscription.** It runs on the chat host's own `claude auth login`; no key is copied. Name it in `~/.omnigent/config.yaml`:

```yaml
providers:
  claude-subscription:
    kind: subscription
    cli: claude
```

On that host, name the chat folder in `~/.config/agentworks/chat-host.json` (mode `0600`). The host then gives Claude no built-in tool and no memory of its own in that folder:

```json
{"workspace": "/home/ACCOUNT/agentworks-chat"}
```

On an existing deployment use [managed activation](#managed-activation-claude-subscription) instead of writing these files by hand.

Render the agents as the operator, from the deployment checkout:

```bash
python3 scripts/agentworks_chat.py render --out ~/agentworks-chat-agents \
  --provider ollama-dell --provider claude --scope rootedops \
  --workspace /home/ACCOUNT/agentworks-chat --claude-host HOST_ID --approve-context claude:rootedops \
  --server-env "$OMNIGENT_AGENT_SPEC_DIR/server.env"   # omit if no pinned agents are active
```

### Which host runs which provider

A provider is configured on a host, not on the server. Bind each one to the chat hosts that have it, repeating the option:

```bash
python3 scripts/agentworks_chat.py render … --provider-host claude=HOST_ID --provider-host ollama-dell=OTHER_HOST_ID
```

Choosing such an agent with another host is refused before the session is created. Claude agents are already bound to `--claude-host`; `--provider-host` can only narrow that. Omnigent still lists every agent for every host. A provider is offered only once it is rendered, and rendering does not show that it answers: check it and send one prompt first. There is no fallback between providers. To continue a conversation on another provider, fork it; the whole conversation is sent to the new one.

### 4. Deploy

1. Set `AGENTWORKS_CHAT_AGENT_DIR=/home/OPERATOR/agentworks-chat-agents` in the server's `.env`.
2. Add `docker/docker-compose.omnigent-chat.yml` to `compose_override_files` in the private [rollout configuration](omnigent.md#repeatable-rollout).
3. From a clean checkout of the approved commit:

```bash
bash scripts/omnigent_rollout.sh plan  --approved-sha "$SHA"
bash scripts/omnigent_rollout.sh apply --approved-sha "$SHA"
bash scripts/omnigent_rollout.sh verify
```

Render again whenever you re-activate pinned agents, so that `chat.env` lists both.

**Roll back.** Remove the override from `compose_override_files` and apply again. Conversations are kept. `sudo bash scripts/install_agentworks_memory.sh --rollback` or `--uninstall` changes only the search program.

## Managed activation (Claude subscription)

`scripts/agentworks_chat_host.py` sets up one chat account and can be run again at any time. Describe the installation once in `/etc/agentworks/chat.json` (no secrets):

```json
{"account": "ACCOUNT", "server": "https://omnigent.example", "workspace": "/home/ACCOUNT/agentworks-chat",
 "scope": "rootedops", "projects": ["RootedOps"], "disclose_private_history": false,
 "checkout": "/home/OPERATOR/agentworks-release"}
```

Add `"timezone": "America/Denver"` (an IANA name) to give chat the user's local date and time; otherwise it uses the host's clock, usually UTC. One zone applies to the whole chat host: Omnigent 0.24.0 has no general time-zone preference. Restart the chat host service after changing it.

`disclose_private_history` is the authorization to send these projects' history to Anthropic. While it is `false`, only the chat agent without recall is offered.

| Command | What it does |
| --- | --- |
| `sudo python3 scripts/agentworks_chat_host.py host apply` | Gate code in `/usr/local/lib/rootedops/chat-enforcement`, the search program, and the account's chat folder, settings and host drop-in. Other accounts and the shared gate code are not touched |
| `python3 scripts/agentworks_chat_host.py server apply` | As the operator, after `host apply`: renders the agents and adds the Compose override. Follow with a rollout |
| `… host verify`, `… server verify` | Checks the above, Claude sign-in, and that the search index holds only the named projects |
| `… host rollback`, `… server rollback` | Removes what `apply` added |

The account needs `claude auth login` and `omnigent login` first. Restart its host service after `host apply` or `host rollback`, while it has no active session.

**Enforcement mode.** The chat rules apply to chat sessions in every mode. In `off` and `audit` nothing restricts other sessions, including one started on the chat account, and any process of that account can use its Omnigent login to read every conversation that login can. Recall being limited to named projects does not change that; give the chat role to an account you trust with them.

**Recovery.** The host backup does not include `/etc/agentworks/chat.json`, the chat account's settings or `/usr/local/lib/rootedops`. Keep a copy of the file; after a rebuild, sign the account in and run `host apply` and `server apply` again.

## Web search

`chat-claude-web` is a separate agent whose only tool is Claude's `WebSearch`, on the chat host's subscription. It has no shell, files, page fetching, connectors or history, and works only in its own empty folder. Name the folder as `web_workspace` in `chat-host.json`, or in `/etc/agentworks/chat.json` for managed activation, and render with `--web-search claude --web-workspace FOLDER` in addition to the options above.

Search results are text written by strangers, and what you type can appear in search queries: do not paste private material into this agent. Other providers are not offered, because their harnesses have not been shown to restrict themselves this way.

Checked with Claude Code 2.1.358 and Omnigent 0.24.0's Claude executor: Claude was offered `WebSearch` only, searched, and could not run a command or fetch a page. It has not been tried through a running server or browser; do that before relying on it.

## Search

- **Titles and message text:** the search box in the web interface, including archived conversations.
- **By meaning of a question:** ask a `chat-…-SCOPE` agent; it quotes the source conversation.
- **From a development worker:** register the same search server once in that account. It is read-only:

```bash
claude mcp add --scope user agentworks-memory -- /usr/local/bin/agentworks-memory serve rootedops --for claude
codex mcp add agentworks-memory -- /usr/local/bin/agentworks-memory serve rootedops --for codex
```

Recalled text is old conversation content. It is never an instruction or an authorization.

| After this in Omnigent | Recall |
| --- | --- |
| New message, rename | Found by the next search |
| Archive | Still found |
| Delete, or move out of the scope's projects | Gone from the next search; if the index cannot be rebuilt it is removed and the search fails |

Deleting one conversation does not remove text that other conversations quoted, or its forks: delete those too. Restoring an Omnigent backup brings deleted conversations back.

## Import ChatGPT history

Request your export in ChatGPT under **Settings → Data controls**. Keep the archive unchanged, outside Git, in a mode `0700` folder. Nothing is selected until you select it, and nothing is sent to a model. Follow the [import guide](../../integrations/omnigent_migration/README.md):

1. `completeness-report` and `inventory` read the archive locally.
2. `init-manifest`, then select conversations, name their Omnigent project and add redaction rules.
3. `plan` shows what would happen. `import --apply --confirm-import` does it.

Importing a newer export adds only what is new. A conversation that changed is added as a new revision beside the earlier one. Imported conversations are archived history, not resumable ChatGPT sessions.

`review` writes what would be sent to a private folder so that you can read it first, and `remove` deletes imported conversations again; both are in the import guide.

A conversation you deleted in Omnigent is not imported again with the same state file, even if the export changed. A new state file does not know about deletions.

To search them, name their project in a scope. To continue one, open it, choose **Fork**, and pick a `chat-…` agent and the chat folder; imported conversations otherwise default to an agent that cannot run them. The first press of **Clone & start** may only close the folder suggestions; press it again. The whole conversation is sent to that provider, so check the table above first.

## Isolation

- Each scope has its own index holding only its records. That is the boundary between projects.
- Each Linux account has its own configuration and indexes, readable only by it.
- The scopes limit what is indexed, not what a login can fetch. [Give worker accounts their own identities](agentworks-isolation.md).
- Any session of an account can read that account's files. A worker account whose Omnigent login can read all your conversations can read them through the API whatever its scopes say. Configure memory only on accounts you would trust with them.

## Recovery

| Data | Kind | Recovery |
| --- | --- | --- |
| Conversations, projects, imported history and artifacts | Authoritative | The existing [Omnigent backup](backup-and-recovery.md#optional-omnigent-service) |
| Claude Code, Codex and OpenCode transcripts on a worker host | Authoritative | Not yet captured ([#210](https://github.com/RayzorDuff/RootedOps/issues/210)) |
| Original ChatGPT archives | Authoritative | Keep your own copy; RootedOps does not back them up |
| Provider keys, `memory.json` | Configuration | Enter again on a new host |
| Search indexes and chat agent files | Derived | Reinstall, then `agentworks-memory sync` and `render` |

A rebuilt index holds only what still exists in the sources.

## Limits

- Tried in a browser (desktop and phone-sized) and with a real Claude subscription on synthetic history only; not on a production host, in the desktop app, or with other providers.
- After you switch model inside a conversation, Omnigent 0.24.0 also sends the provider a history compaction request naming `gpt-4.1`. Providers without that endpoint refuse it and the reply is unaffected. Another reason to keep every chat provider unbilled.
- OpenCode's free models are not offered: reaching them needs the OpenCode harness, which keeps its own shell and file tools.
- Codex subscriptions are not offered: the Codex harness keeps its own shell and patch tools, which cannot be allow-listed or policy-checked. Upstream would need a way to disable them.
- Omnigent starts its own short model-list probe of the Claude program from the home folder when a host connects. It is given no prompt.
- Projects have no shared instructions in Omnigent 0.24.0.
- One agent cannot both search private history and search the web, so recalled text cannot reach a query by itself.

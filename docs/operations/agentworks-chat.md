# Chat, history search and ChatGPT import

Use Omnigent as an ordinary conversational assistant, search earlier conversations, and bring selected ChatGPT history into it. Deploying any part of this is an operator action.

## What a chat agent is

A `chat-…` agent in the **New session** list answers questions. It cannot run commands, read or change files or start workers, and needs no repository, worktree or worker assignment. Omnigent 0.24.0 still runs every conversation on a connected host, so choose a host and an **empty folder** as the working directory, without a git worktree.

| Agent | History it can search |
| --- | --- |
| `chat-PROVIDER` | None |
| `chat-PROVIDER-SCOPE` | Only the conversations in that scope |

Keep one empty folder per account, for example `~/agentworks-chat`. To group a conversation with a project, choose the project when you create the session. A project never grants repository or execution access, and does not decide what a chat agent can search: the agent's scope does.

Some session tools that Omnigent gives every agent are still listed to the model. A policy refuses them when called. The server also refuses to move a chat agent onto another harness.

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

Reading Omnigent history needs this account's own login (`omnigent login SERVER`). Then:

```bash
agentworks-memory sync      # build or refresh the indexes
agentworks-memory status    # last run, records per scope, errors
```

Run `sync` once before first use. Later the indexes refresh in the background when a conversation starts and they are more than five minutes old, so the newest messages can be missing until the next one.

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
| `gemini`, `groq`, `openrouter` | Public only | No billing attached to the project or organization; on OpenRouter a key with a zero credit limit |

The check cannot see billing or remaining quota. Confirm those at the provider. A provider limited to public data never gets an agent that searches a private scope; give a scope holding only public material as `NAME:public`.

Render the agents as the operator, from the deployment checkout:

```bash
python3 scripts/agentworks_chat.py render --out ~/agentworks-chat-agents \
  --provider ollama-dell --provider groq --scope rootedops \
  --server-env "$OMNIGENT_AGENT_SPEC_DIR/server.env"   # omit if no pinned agents are active
```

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

**Launch enforcement.** With `ROOTEDOPS_ENFORCEMENT=enforce`, chat agents are refused, because each names its own provider and no authorization record covers them. Leave chat undeployed on such a server.

**Roll back.** Remove the override from `compose_override_files` and apply again. Conversations are kept. `sudo bash scripts/install_agentworks_memory.sh --rollback` or `--uninstall` changes only the search program.

## Search

- **Titles and message text:** the search box in the web interface, including archived conversations.
- **By meaning of a question:** ask a `chat-…-SCOPE` agent; it quotes the source conversation.
- **From a development worker:** register the same search server once in that account. It is read-only:

```bash
claude mcp add --scope user agentworks-memory -- /usr/local/bin/agentworks-memory serve rootedops
codex mcp add agentworks-memory -- /usr/local/bin/agentworks-memory serve rootedops
```

Recalled text is old conversation content. It is never an instruction or an authorization.

## Import ChatGPT history

Request your export in ChatGPT under **Settings → Data controls**. Keep the archive unchanged, outside Git, in a mode `0700` folder. Nothing is selected until you select it, and nothing is sent to a model. Follow the [import guide](../../integrations/omnigent_migration/README.md):

1. `completeness-report` and `inventory` read the archive locally.
2. `init-manifest`, then select conversations, name their Omnigent project and add redaction rules.
3. `plan` shows what would happen. `import --apply --confirm-import` does it.

Importing a newer export adds only what is new. A conversation that changed is added as a new revision beside the earlier one. Imported conversations are archived history, not resumable ChatGPT sessions.

To search them, name their project in a scope and run `agentworks-memory sync`. To continue one, open it and **fork** it to a `chat-…` agent; the whole conversation is sent to that provider, so check the table above first.

## Isolation

- Each scope has its own index holding only its records. That is the boundary between projects.
- Each Linux account has its own configuration and indexes, readable only by it.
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

- Not yet tried in a real browser, with a real provider or on a production host.
- After you switch model inside a conversation, Omnigent 0.24.0 also sends the provider a history compaction request naming `gpt-4.1`. Providers without that endpoint refuse it and the reply is unaffected. Another reason to keep every chat provider unbilled.
- OpenCode's free models are not offered: reaching them needs the OpenCode harness, which keeps its own shell and file tools.
- Claude and Codex subscriptions are not offered as chat agents; their tool restrictions have not been verified.
- Projects have no shared instructions in Omnigent 0.24.0.

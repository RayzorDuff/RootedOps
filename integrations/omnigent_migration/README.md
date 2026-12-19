# Omnigent ChatGPT Migration Tooling

Local-first, zero-fork Python CLI and library for selectively migrating official ChatGPT account exports, reviewed project context, and approved durable memory into RootedOps's self-hosted Omnigent (`v0.24.0`) installation, and launching separate cross-agent continuation sessions.

## Design principles

- **Zero server fork / no direct DB writes:** Communicates exclusively over Omnigent `v0.24.0`'s supported HTTP REST APIs (`/v1/projects`, `/v1/sessions`, `/v1/sessions/{id}`, `/v1/sessions/{id}/resources/files`, `/v1/agents`, `/v1/hosts`, `/v1/memory`).
- **Python standard library only:** Runs on both macOS (for local archive preparation) and Linux without external runtime packages.
- **Default-deny and dry-run by default:** Nothing is selected without an explicit reviewed manifest, and no Omnigent server mutation occurs without both `--apply` and `--confirm-import` (or `--confirm-continuation`).
- **Non-executable historical archives:** Imported ChatGPT conversations are seeded as history-only sessions (`host_type="external"`, no `host_id`, no `runner_id`, no native `external_session_id`), labeled `omnigent.import.source=chatgpt`, archived immediately, and accompanied by a lossless message-tree JSON artifact.
- **Four-layer knowledge separation:** Keeps historical transcripts, reviewed durable memory (`/projects/<repo>/...`, `/user/...`, `/feedback/...`, `/reference/...`), current verified Git/workspace state, and new executable continuation briefs cleanly separated.

## Operator workflow (synthetic or private local directory)

Keep real ChatGPT exports, selection manifests, state ledgers, and staged context files in a private mode-`0700` directory outside Git (for example `$HOME/.local/share/rootedops-chatgpt-migration`). Never commit real archives or credentials.

```bash
# 1. Inspect an official ChatGPT export ZIP or unpacked directory locally (read-only)
python3 scripts/omnigent_chatgpt_migrate.py inventory /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/inventory.json"

# 2. Generate a default-deny starter manifest (all projects selected=false, mode 0600)
python3 scripts/omnigent_chatgpt_migrate.py init-manifest /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json"

# 3. Review and edit manifest.json privately:
#    - Set selected=true only for intended projects/conversations
#    - Add explicit exclusions and redaction_rules
#    - Supply project_instructions, objectives, decisions, and local references
#    - Set approved=true individually on reviewed durable memory_entries

# 4. Preview the dry-run plan (optional --server checks existing projects, duplicates, and /v1/memory)
python3 scripts/omnigent_chatgpt_migrate.py plan /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --server https://omnigent.dankmushrooms.net

# 5. Execute the approved import only after operator approval (requires both --apply and --confirm-import)
python3 scripts/omnigent_chatgpt_migrate.py import /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --staged-dir "$HOME/.local/share/rootedops-chatgpt-migration/staged" \
  --server https://omnigent.dankmushrooms.net \
  --apply --confirm-import

# 6. Search archived historical conversations locally or on Omnigent
python3 scripts/omnigent_chatgpt_migrate.py search \
  --server https://omnigent.dankmushrooms.net \
  --project RootedOps \
  --query "host-gateway"

# 7. Prepare a separate cross-agent continuation session (dry-run by default)
#    Optional: add --emit-216-task <path> --repository OWNER/NAME to export a #216 task draft JSON
python3 scripts/omnigent_chatgpt_migrate.py continue \
  --project RootedOps \
  --harness antigravity \
  --host-name ai-dank \
  --workspace /home/ai-dank/GitHub/RootedOps \
  --git-branch main \
  --source-session conv_archived_example \
  --source-chatgpt-id chatgpt-conv-example \
  --memory-path /projects/RootedOps/omnigent-oidc-routing \
  --objective "Verify current Compose OIDC settings and prepare follow-up check"

# 8. Optional: run the loopback-only web operator console (127.0.0.1) for the 7-step browser workflow
python3 scripts/omnigent_chatgpt_migrate.py serve \
  --state-dir "$HOME/.local/share/rootedops-chatgpt-migration" \
  --server https://omnigent.dankmushrooms.net \
  --port 18090
```

## Project continuity templates

Default-deny starter templates (`manifest.template.json`, `instructions.md`, and `decisions.md`) live under [projects/](projects/README.md) for `RootedOps`, `MushroomProcess`, `OrgWorks`, `SignatureGate`, and selective `BookWorks` infrastructure development. Copy them into a private mode-`0700` directory outside Git before populating real IDs or exclusions.

## Authentication

Bearer tokens are never accepted as command-line arguments. The client resolves credentials in the same precedence order as upstream `omnigent`:

1. `OMNIGENT_REMOTE_AUTH_TOKEN` environment variable.
2. `--token-file <path>` (regular non-symlink file, mode `0600`).
3. `${OMNIGENT_DATA_DIR:-$HOME/.omnigent}/auth_tokens.json` created by `omnigent login <server-url>`.

## Reference specification

See [Omnigent ChatGPT migration specification](../../docs/engineering/specifications/omnigent-migration.md) for upstream API findings, ChatGPT export coverage, security invariants, backup/recovery guarantees, and the upstream Omnigent contribution plan.

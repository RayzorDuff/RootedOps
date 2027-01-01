# Omnigent ChatGPT Migration Tooling

Local-first, zero-fork Python CLI and library for selectively migrating official ChatGPT account exports, reviewed project context, and approved durable memory into RootedOps's self-hosted Omnigent (`v0.24.0`) installation, and launching separate cross-agent continuation sessions.

## Design principles

- **Zero server fork / no direct DB writes:** Communicates exclusively over Omnigent `v0.24.0`'s supported HTTP REST APIs (`/v1/projects`, `/v1/sessions`, `/v1/sessions/{id}`, `/v1/sessions/{id}/resources/files`, `/v1/agents`, `/v1/hosts`, `/v1/memory`).
- **Python standard library only:** Runs on both macOS (for local archive preparation) and Linux without external runtime packages.
- **Default-deny and dry-run by default:** Nothing is selected without an explicit reviewed manifest, and no Omnigent server mutation occurs without both `--apply` and `--confirm-import` (or `--confirm-continuation`).
- **Non-executable historical archives:** Imported ChatGPT conversations are seeded as history-only sessions (`host_type="external"`, no `host_id`, no `runner_id`, no native `external_session_id`), labeled `omnigent.import.source=chatgpt`, archived immediately, and accompanied by a lossless message-tree JSON artifact.
- **Five-layer knowledge separation:** Keeps (1) original immutable historical archives, (2) disposable rebuildable retrieval indexes, (3) reviewed durable Omnigent memory (`/projects/<repo>/...`, `/user/...`, `/feedback/...`, `/reference/...`), (4) authoritative repository specifications, and (5) verified operational/worker acceptance evidence cleanly separated.
- **Provider data-classification enforcement:** Blocks private historical excerpts from free cloud providers whose policy permits training or requires public data (per `docs/ai/free-inference-providers.json`) while supporting local Dell Ollama and authorized subscription/private workers within strict token budgets.

## Operator workflow (synthetic or private local directory)

Keep real ChatGPT exports, selection manifests, state ledgers, disposable retrieval indexes, and staged context files in a private mode-`0700` directory outside Git (for example `$HOME/.local/share/rootedops-chatgpt-migration`). Never commit real archives or credentials.

```bash
# 1a. Produce a sanitized completeness report locally (NO raw titles, message text, filenames, or secrets)
python3 scripts/omnigent_chatgpt_migrate.py completeness-report /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/completeness-report.json"

# 1b. Full local read-only inventory (private mode 0600, contains titles and gizmo_id groups)
python3 scripts/omnigent_chatgpt_migrate.py inventory /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/inventory.json"

# 2. Generate a default-deny starter manifest (all projects selected=false, mode 0600)
python3 scripts/omnigent_chatgpt_migrate.py init-manifest /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json"

# 3. Review and edit manifest.json privately:
#    - Set selected=true only for intended projects/conversations (optional date-range bounds)
#    - Add explicit exclusions and redaction_rules (applies to titles, full tree, citations, and text attachments)
#    - Supply project_instructions, objectives, decisions, and local references
#    - Optionally propose durable memory candidates (always approved=false) with conflict detection:
python3 scripts/omnigent_chatgpt_migrate.py propose-memory /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --project RootedOps \
  --spec-doc docs/engineering/specifications/integration-architecture.md \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/proposed-memories.json"

# 4. Preview the dry-run plan (optional date range & --server duplicate/memory checks)
python3 scripts/omnigent_chatgpt_migrate.py plan /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --created-after 2025-01-01T00:00:00Z \
  --server https://omnigent.dankmushrooms.net

# 4b. Read what would be sent, before sending it. The directory must be empty; it is private (0700, files 0600).
#     index.json flags probable secrets, e-mail addresses and phone numbers as hints. Blocked conversations are
#     included so that you can write redaction rules. Attachments are listed, not copied. Delete it afterwards.
python3 scripts/omnigent_chatgpt_migrate.py review /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/review"

# 5. Execute the approved import only after operator approval (requires both --apply and --confirm-import)
python3 scripts/omnigent_chatgpt_migrate.py import /path/to/chatgpt-export.zip \
  --manifest "$HOME/.local/share/rootedops-chatgpt-migration/manifest.json" \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --staged-dir "$HOME/.local/share/rootedops-chatgpt-migration/staged" \
  --server https://omnigent.dankmushrooms.net \
  --apply --confirm-import

# 6a. Build or rebuild the disposable shared context retrieval index (mode 0600, separate from archives)
python3 scripts/omnigent_chatgpt_migrate.py index-build \
  --index "$HOME/.local/share/rootedops-chatgpt-migration/context-index.sqlite3" \
  --server https://omnigent.dankmushrooms.net \
  --spec-doc docs/engineering/specifications/integration-architecture.md \
  --spec-doc docs/engineering/decisions/omnigent-task-orchestration.md

# 6b. Retrieve budgeted, provenance-preserving context excerpts for any authorized worker
python3 scripts/omnigent_chatgpt_migrate.py retrieve \
  --index "$HOME/.local/share/rootedops-chatgpt-migration/context-index.sqlite3" \
  --project RootedOps \
  --target-provider dell-ollama \
  --max-tokens 2000 \
  --query "n8n Appsmith external orchestration #293"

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

# 9. Synthetic scale benchmarks and zero-paid-inference retrieval qualification
python3 scripts/omnigent_chatgpt_migrate.py benchmark --sizes 25,100
python3 scripts/omnigent_chatgpt_migrate.py qualify-retrieval
```

## Removing imported conversations

```bash
# Dry run: lists what would be deleted. Add --apply --confirm-removal to delete.
python3 scripts/omnigent_chatgpt_migrate.py remove \
  --server https://omnigent.dankmushrooms.net \
  --state "$HOME/.local/share/rootedops-chatgpt-migration/state.json" \
  --conversation "$CONVERSATION_ID"   # repeatable; or --project NAME
```

Every imported version of each selected conversation is deleted from Omnigent, including its uploaded files, and
the ledger remembers it so that no export imports it again. Keep the ledger: a machine without it would import the
conversation again. Afterwards, run `index-build` again; `agentworks-memory` rebuilds on its next search and does
not search a stale index. Removal does not delete durable memory entries, staged memory files, the export itself,
the review directory, or copies in Omnigent backups.

## Project continuity templates

Default-deny starter templates (`manifest.template.json`, `instructions.md`, and `decisions.md`) live under [projects/](projects/README.md) for `RootedOps`, `MushroomProcess`, `OrgWorks`, `SignatureGate`, and selective `BookWorks` infrastructure development. Copy them into a private mode-`0700` directory outside Git before populating real IDs or exclusions.

## Authentication

Bearer tokens are never accepted as command-line arguments. The client resolves credentials in the same precedence order as upstream `omnigent`:

1. `OMNIGENT_REMOTE_AUTH_TOKEN` environment variable.
2. `--token-file <path>` (regular non-symlink file, mode `0600`).
3. `${OMNIGENT_DATA_DIR:-$HOME/.omnigent}/auth_tokens.json` created by `omnigent login <server-url>`.

## Reference specification

See [Omnigent ChatGPT migration specification](../../docs/engineering/specifications/omnigent-migration.md) for upstream API findings, ChatGPT export coverage, security invariants, backup/recovery guarantees, and the upstream Omnigent contribution plan.

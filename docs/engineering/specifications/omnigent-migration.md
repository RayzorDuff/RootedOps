# Omnigent ChatGPT Migration Specification

This specification defines RootedOps's selective migration contract for importing historical ChatGPT conversations, reviewed project context, and approved durable knowledge into self-hosted Omnigent (`v0.24.0`), and continuing work across native AI execution harnesses.

## Inspected revisions

| Component | Revision | Notes |
| --- | --- | --- |
| RootedOps `main` baseline | `1705a1db8112f11983d40fd53d7797e4a8088e77` | Includes Omnigent integration PRs #205, #206, #207, #209 |
| Deployed upstream Omnigent (`v0.24.0`) | `0814a5599d516862ab6e1bfd5e5c09a31f76c559` | Production server image `ghcr.io/omnigent-ai/omnigent-server:v0.24.0` |
| Upstream Omnigent `main` inspected | `dc981546778e2550f6b5aecf0461c5ea7f28d2df` | Post-`v0.25.0`; verified no upstream ChatGPT importer exists yet |

## Existing upstream Omnigent capabilities

Direct inspection of `0814a5599d516862ab6e1bfd5e5c09a31f76c559` (and diff to `dc981546778e2550f6b5aecf0461c5ea7f28d2df`) confirmed:

1. **`POST /v1/imports` (`omnigent/session_import/models.py`, `omnigent/server/routes/imports.py`):**
   - Strictly accepts `ImportSource = Literal["claude", "codex", "kimi", "kiro", "opencode", "pi", "qwen"]` (`MAX_IMPORT_ITEMS = 100_000`).
   - Resolves `native_coding_agent_for_harness(f"{source}-native")` and writes `external_session_id` so the native runner treats the imported record as a resumable native harness thread.
   - Rejects `"chatgpt"` with HTTP `422` and must not be abused by mislabeling ChatGPT web threads as Codex or Claude sessions.
2. **History-only session seeding (`POST /v1/sessions`, `omnigent/server/routes/_sessions/orchestration.py`, `omnigent/cli.py`):**
   - Used by upstream's own `omnigent session import`.
   - When `host_type="external"` and `host_id` is omitted, `POST /v1/sessions` persists `initial_items` directly to `conversation_store` without binding a host, launching a runner, or executing any turn.
   - `MessageData` accepts `"user"` (`input_text`) and `"assistant"` (`output_text` with `agent` label, e.g. `"chatgpt:gpt-5"` or `"chatgpt-archive"`).
   - `PATCH /v1/sessions/{id}` supports `{"archived": true}` so imported conversations land under Archived sessions.
   - Setting label `omnigent.import.source = "chatgpt"` marks the record as imported in the Omnigent UI while excluding it from `HOST_PORTABLE_IMPORT_SOURCES` (`{"claude", "codex", "pi", "opencode"}` in `web/src/pages/ChatPage.tsx`), preventing the UI from offering the in-app native resume picker.
3. **First-class projects (`GET/POST/PATCH /v1/projects`):**
   - Owner-private project containers storing `name` and opaque JSON `config` (`workspace`, `agent_id`, `git`, `sandbox_provider`).
   - Sessions are filed via `project_id` and searchable via `GET /v1/sessions?include_archived=true&project=<name>&search_query=<q>`.
4. **Session file artifacts (`POST /v1/sessions/{id}/resources/files`):**
   - Stores JSON, Markdown, plain text, PDFs, and images directly in `file_store` + `artifact_store` (`/data/artifacts`) without requiring an active runner.
5. **Long-term memory (`GET/PUT/DELETE /v1/memory/entry`, `GET /v1/memory/entries`, `omnigent/resources/skills/import-memory/SKILL.md`):**
   - Uses paths `/user/<topic>`, `/feedback/<topic>`, `/projects/<repo>/<topic>`, and `/reference/<topic>`.
   - Persists in PostgreSQL (`memories` table via `SqlAlchemyMemoryStore`). Note that `SqlAlchemyMemoryStore.supports_search` is `False` (prefix listing and path lookup are supported; vector search requires Hindsight).
   - **Important `v0.24.0` deployment fact:** `Feature.MEMORY` has `default_enabled=False` in `omnigent/server/feature_flags.py` (still `False` on upstream `main`). Unless the operator explicitly sets `OMNIGENT_FEATURES=memory`, `/v1/memory/*` returns HTTP `404`.

## Architecture choice and upstream contribution plan

RootedOps implements the migration capability as an external local Python CLI (`integrations/omnigent_migration/`, invoked via `scripts/omnigent_chatgpt_migrate.py`) using Omnigent `v0.24.0`'s supported REST APIs:

- **No permanent Omnigent server fork** and **no direct PostgreSQL insertion**.
- **Works identically on macOS and Linux** using Python 3 standard library only, so archive preparation can happen locally on a Mac without making the Mac a permanent execution host.
- **Graceful `/v1/memory` handling:** Probes `/v1/memory/entries`; when enabled, writes explicitly approved entries and deduplicates by content hash. When disabled (`404`), stages approved entries privately on disk (mode `0600`) for one-step upload after operator-approved `OMNIGENT_FEATURES=memory` activation.
- **Proposed upstream Omnigent contribution (deferred until separately approved):**
  1. Extend `omnigent/session_import/models.py` and `POST /v1/imports` with a non-executable archive source (e.g. `"chatgpt"` or generic `"external_archive"`) that computes deterministic server-side `conversation_id = sha256(f"import:{source}:{external_session_id}")[:32]`, omits native `external_session_id` binding, enforces read-only/non-resumable UI status, and does not require binding a native coding agent.
  2. Optionally add a client-side archive preview/selection tab alongside `web/src/shell/ImportSessionsPanel.tsx` so operators can upload selected normalized records through the browser UI without uploading raw multi-gigabyte account exports.

## Official ChatGPT export coverage

Only official OpenAI account exports (`Settings -> Data controls -> Export data`) and explicit user-provided local files are supported. Scraping authenticated pages, requesting browser cookies, reusing ChatGPT credentials, or calling private ChatGPT endpoints are prohibited.

| Data category | Official export availability | Migration handling |
| --- | --- | --- |
| Conversation IDs & titles | Present (`id` / `conversation_id`, `title`) | Preserved verbatim; `dedup_key = sha256("chatgpt:" + id)[:32]` |
| Split conversation files | Present (`conversations.json` or `conversations-000.json`, ...) | Numerically sorted and merged cleanly |
| Message IDs, roles, timestamps | Present in `mapping` nodes | Preserved in visible message headers and lossless archive JSON |
| Parent-child trees, edits, regenerations | Present in `mapping` + `current_node` | Active branch rendered linearly; alternate branches summarized inline and full lossless tree attached as `chatgpt-archive-<id>.json` |
| Archived status | Present (`is_archived`) | Recorded in provenance labels (`rootedops.migration.source_archived`); all imported archives default to `archived=true` in Omnigent |
| Project membership | Partial (`gizmo_id` + `gizmo_type: "snorlax"` for Projects; other `gizmo_id` for Custom GPTs) | Grouped automatically during `inventory`; mapped to human Omnigent project names via reviewed manifest |
| Project custom instructions | **Not exported** | Supplied and reviewed explicitly in `manifest.json` (`project_instructions`), never invented |
| Project sidebar reference files | **Not reliably exported** | Approved local file paths listed in `manifest.json` (`local_reference_files`) |
| Uploaded files / DALL-E images | Partial (some exports bundle `file-*` or media; others include expired `file-service://` pointers only) | Bundled files uploaded only when `include_bundled_attachments=true`; pointer-only items recorded as metadata without fetching external URLs |
| ChatGPT cross-chat Memory | **Omitted from standard ZIP** | Reviewed and authored explicitly in `manifest.json` (`memory_entries`, `approved: true`) |
| Account custom instructions | Sometimes in `user.json` | Detected in `inventory` only; never blindly promoted into Omnigent memory |

## Four-layer knowledge separation and continuation

1. **Historical conversation archive:** Read-only archived Omnigent session (`omnigent.import.source=chatgpt`, `rootedops.migration.record_kind=historical_archive`) plus lossless tree JSON artifact. Never executes commands or replays historical tool calls.
2. **Reviewed durable memory:** Explicitly approved distilled entries (`approved: true`) written to Omnigent's native `/user/`, `/feedback/`, `/projects/<repo>/`, or `/reference/` namespaces after deduplication.
3. **Current verified project state:** Never assumed from historical chats. Every continuation brief instructs the target native agent to inspect current Git branch, commit SHA, working tree, and repository files first.
4. **Cross-agent continuation session:** Created separately via `scripts/omnigent_chatgpt_migrate.py continue` (`POST /v1/sessions`) targeting an operator-chosen harness (`antigravity`, `codex`, `claude`, `opencode`, etc.), optional host (`ai-dank`, `ai-edanks`, `ai-rooted`), explicit absolute workspace path, and Git checkpoint. Changing hosts never implies that uncommitted files or provider credentials moved.

## Privacy, security, and untrusted-data invariants

- All archive inspection, parsing, filtering, redaction, and secret scanning run locally; entire exports are never sent to model providers.
- Default-deny selection (`selected: false` in `init-manifest`; `approved: false` on memory entries).
- Live server mutation requires explicit `--apply --confirm-import` (or `--apply --confirm-continuation`).
- Archive inspection rejects path traversal (`..`), absolute paths, symlinks, special files, excessive compression ratios, and oversized files while leaving the original export archive untouched.
- Generated inventories, manifests, state ledgers, and staged context packets are written atomically with mode `0600` in mode `0700` directories; symlinked targets are refused.
- Probable secret patterns block live import by default until redacted via reviewed `redaction_rules` or excluded.
- Historical tool calls, code blocks, and execution outputs are rendered exclusively as read-only text messages (`input_text` / `output_text`), never as `function_call`, `terminal_command`, or `slash_command` items.

## Backup and recovery integration

All imported server records are stored exclusively in Omnigent's existing persistent stores:

- PostgreSQL (`conversations`, `conversation_items`, `conversation_labels`, `projects`, `files`, `memories`) -> captured in `db/omnigent-postgres.sql.gz`.
- Server artifacts (`/data/artifacts` inside `omnigent_data`) -> captured in `volumes/omnigent_data.tgz`.

No additional persistent server storage is introduced. RootedOps's existing `backup/backup-stack.sh`, `scripts/recovery_bundle.py`, and `backup/restore-stack.sh` cover all migrated data in both global and grouped `chat` snapshot modes.

During an isolated TestN restore:
- `COMPOSE_PROFILES` remains empty and `omnigent` remains stopped.
- Imported historical sessions have `host_id=null`, `runner_id=null`, `archived=true`, and no scheduled tasks, so they cannot trigger automatic task replay or runner contact even when Omnigent is started for isolated verification.

Native runner disaster recovery remains separately tracked in RootedOps issue #210.

## Candidate pilot sequence

Eventual real-data pilot order (only after synthetic acceptance and separate operator authorization):

1. `RootedOps` (preferred first real pilot)
2. `MushroomProcess`
3. `OrgWorks`
4. `SignatureGate`
5. `SignatureGate-Appsmith`
6. Selected `BookWorks` infrastructure and development conversations only

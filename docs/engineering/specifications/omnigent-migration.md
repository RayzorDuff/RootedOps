# Omnigent ChatGPT Migration Specification

This specification defines RootedOps's selective migration contract for importing historical ChatGPT conversations, reviewed project context, and approved durable knowledge into self-hosted Omnigent (`v0.24.0`), and continuing work across native AI execution harnesses.

## Inspected revisions

| Component | Revision | Notes |
| --- | --- | --- |
| RootedOps `main` baseline | `517ac0b9fac917907c67507ad2cd36a5d5e5b9c9` | Includes Omnigent integration, worker routing, task orchestration, Dell qualification, and normative integration architecture |
| Deployed upstream Omnigent (`v0.24.0`) | `0814a5599d516862ab6e1bfd5e5c09a31f76c559` | Production server image `ghcr.io/omnigent-ai/omnigent-server:v0.24.0` and locally verified binary |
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

| Data category | Official export availability | Classification | Migration handling |
| --- | --- | --- | --- |
| Conversation IDs & titles | Present (`id` / `conversation_id`, `title`) | `present_in_export` | Preserved verbatim (titles redacted before upload); `dedup_key = sha256("chatgpt:" + id)[:32]` |
| Split conversation files | Present (`conversations.json` or `conversations-000.json`, ...) | `present_in_export` | Numerically sorted and merged cleanly without duplicating the ZIP |
| Message IDs, roles, timestamps | Present in `mapping` nodes (`user`, `assistant`, `system`, `tool`) | `present_in_export` | Preserved in visible message headers and lossless archive JSON |
| Parent-child trees, edits, regenerations | Present in `mapping` + `current_node` | `present_in_export` | Active branch rendered linearly; alternate/hidden branches preserved and redacted across the full tree |
| Code blocks & terminal transcripts | Present (Markdown fences, `code`, `execution_output`) | `present_in_export` | Counted in completeness report; preserved strictly as non-executable text |
| Tool calls & tool results | Present where exported (`author.role=tool`, `recipient`, `execution_output`) | `present_in_export` | Summarized in completeness report; preserved as non-executable historical records (never replayed) |
| Source links & citations | Present where exported (`metadata.citations`, `content_references`, `search_result_groups`, `tether_quote`) | `present_in_export` | Extracted, redacted, and preserved in lossless archive JSON; domain counts reported in sanitized report |
| Model identity | Present where exported (`metadata.model_slug`, `default_model_slug`) | `present_in_export` | Preserved in message headers, archive JSON, and completeness distribution |
| Conversation-level metadata | Present (`is_archived`, `is_starred`, `conversation_origin`, `memory_scope`, `workspace_id`, `plugin_ids`) | `present_in_export` | Captured in lossless archive JSON and provenance labels; imported archives default to `archived=true` |
| Project membership & instructions | Partial (`gizmo_id` + `gizmo_type: "snorlax"` only; **no custom instructions or sidebar files**) | `requires_supplemental_manifest` | Grouped in `inventory` / anonymized in `completeness-report`; human names, instructions, and approved `local_reference_files` supplied via reviewed manifest |
| Uploaded files / screenshots / artifacts | Partial (some bundled in ZIP; expired `file-service://` / `sediment://` pointers unbundled) | `partial_requires_verification` | Bundled attachments checksummed (SHA-256), text attachments redacted and secret-scanned before upload; pointer-only items recorded as metadata without fetching external URLs |
| Deleted chats, tombstoned slots, unsupported `content_type`, cross-chat Memory | Omitted or unavailable in ZIP | `unrecoverable_from_export` | Counts and unsupported content types reported explicitly in `completeness-report`; durable memory authored explicitly in reviewed manifest |

### Operator procedure: local sanitized completeness inventory

To inspect a real ChatGPT export locally without uploading the archive or emitting private text:

```bash
python3 scripts/omnigent_chatgpt_migrate.py completeness-report \
  /path/to/chatgpt-export.zip \
  --output "$HOME/.local/share/rootedops-chatgpt-migration/completeness-report.json"
```

The report leaves the source archive untouched (recording its streaming SHA-256), verifies bundled member checksums, and outputs **only** counts, date spans, anonymized `gizmo_id` hashes, content/model/role distributions, attachment availability, and gap classifications — zero raw titles, message bodies, filenames, or secrets.

## Five-layer knowledge separation, shared retrieval, and continuation

1. **Original historical records:** Read-only archived Omnigent sessions (`omnigent.import.source=chatgpt`, `rootedops.migration.record_kind=historical_archive`) plus lossless tree JSON artifacts and checksummed attachments. Treated strictly as untrusted historical data; never executes commands or replays historical tool calls.
2. **Disposable search & semantic indexes (`integrations/omnigent_migration/retrieval.py`):** Rebuildable retrieval index kept strictly separate from authoritative archives (local mode-`0600` SQLite FTS5 + optional hybrid RRF now; separately managed PostgreSQL 16 `tsvector`/`pg_trgm`/`pgvector` DDL for Phase 2). Supports exact technical identifiers (`#216`, SHAs, env vars), multi-term queries, project scoping, date-range filtering, attachment content retrieval, strict context token budgets, explicit uncertainty/missing-information diagnostics, and fail-closed provider data-classification enforcement (per `docs/ai/free-inference-providers.json`). See [Omnigent shared context retrieval decision](../decisions/omnigent-shared-context-retrieval.md).
3. **Reviewed durable memory (`integrations/omnigent_migration/knowledge.py`):** Explicitly approved distilled entries (`approved: true`) written to Omnigent's native `/user/`, `/feedback/`, `/projects/<repo>/`, or `/reference/` namespaces after deduplication. `propose-memory` emits `approved: false` candidates with source provenance, dates, and conflict/supersession detection; historical statements are never auto-promoted.
4. **Current authoritative repository specifications:** Maintained docs (`AGENTS.md`, `docs/`) and live Git state always take precedence over historical chats.
5. **Verified operational & worker acceptance evidence:** Recorded acceptance artifacts (`docs/engineering/acceptance/`) and separate cross-agent continuation sessions (`continue`, optionally `--emit-216-task`) that verify current Git branch, SHA, and working tree first.

## Privacy, security, and untrusted-data invariants

- All archive inspection, parsing, filtering, redaction, and secret scanning run locally; entire exports are never sent to model providers.
- Default-deny selection (`selected: false` in `init-manifest`; `approved: false` on memory entries).
- Live server mutation requires explicit `--apply --confirm-import` (or `--apply --confirm-continuation`).
- Archive inspection rejects path traversal (`..`), absolute paths, symlinks, special files, excessive compression ratios, and oversized files while leaving the original export archive untouched.
- Generated inventories, manifests, state ledgers, and staged context packets are written atomically with mode `0600` in mode `0700` directories; symlinked targets are refused.
- Probable secret patterns block live import by default until redacted via reviewed `redaction_rules` or excluded.
- Historical tool calls, code blocks, and execution outputs are rendered exclusively as read-only text messages (`input_text` / `output_text`), never as `function_call`, `terminal_command`, or `slash_command` items.

## Backup, recovery, and `#306` artifact lifecycle integration

All authoritative imported server records are stored exclusively in Omnigent's existing persistent stores:

- PostgreSQL (`conversations`, `conversation_items`, `conversation_labels`, `projects`, `files`, `memories`) -> captured in `db/omnigent-postgres.sql.gz`.
- Server artifacts (`/data/artifacts` inside `omnigent_data`) -> captured in `volumes/omnigent_data.tgz`.

No additional persistent server storage is introduced for Phase 1. RootedOps's existing `backup/backup-stack.sh`, `scripts/recovery_bundle.py`, and `backup/restore-stack.sh` cover all migrated data in both global and grouped `chat` snapshot modes.

### Storage boundaries, index rebuilding, and upgrade preservation

| Store | Location | Backup & retention rule | Rebuild / restore behavior |
| --- | --- | --- | --- |
| Original ChatGPT export archive | Operator private mode-`0700` dir outside Git | **Immutable durable source.** Never modified or uploaded raw; never eligible for `#306`/`#212` cleanup. | Retained locally by operator. |
| Imported Omnigent sessions, artifacts & memories | `omnigent_pgdata` + `omnigent_data` (`/data/artifacts`) | **Authoritative server archive.** Covered by nightly `db/omnigent-postgres.sql.gz` + `volumes/omnigent_data.tgz`. Never deleted upon issue closure or workspace archival. | Restored via `backup/restore-stack.sh` with `COMPOSE_PROFILES` empty; preserves `archived=true`, `host_id=null`, `runner_id=null`, non-executable labels across Omnigent upgrades. |
| Disposable retrieval index | Local private `context-index.sqlite3` (mode `0600`) or Phase 2 separate Postgres retrieval DB | **Disposable derived state.** Excluded from critical source archives; safe to delete and rebuild. | Rebuild deterministically after restore or Omnigent upgrade via `index-build --rebuild --server <url> --spec-doc ...`. Incremental updates skip unchanged `content_hash` chunks; `delete_source` removes deleted sources cleanly. |
| Migration manifest & state ledger | Operator private mode-`0700` dir (mode `0600`) | Operator private operational state. | Ledger can be reconstructed from Omnigent server labels (`omnigent.import.source=chatgpt`, `rootedops.migration.dedup_key`) on any machine without duplicate imports. |

During an isolated TestN restore:
- `COMPOSE_PROFILES` remains empty and `omnigent` remains stopped.
- Imported historical sessions have `host_id=null`, `runner_id=null`, `archived=true`, and no scheduled tasks, so they cannot trigger automatic task replay or runner contact even when Omnigent is started for isolated verification.
- After restore verification, rebuild the disposable retrieval index from the restored server's REST API (`index-build --rebuild`) and confirm retrieved excerpts match expected provenance and non-execution invariants.

Coordination with `#306` (`scripts/recovery_artifact_cleanup.py`): historical conversations, source ChatGPT archives, and reviewed durable memories are distinct from ephemeral recovery staging artifacts or archived worker worktrees and must never be targeted for deletion merely because a development issue closes or a workspace is archived.

Native runner disaster recovery remains separately tracked in RootedOps issue #210.

See [Omnigent ChatGPT migration synthetic acceptance](../acceptance/omnigent-chatgpt-migration.md) for full measured benchmark numbers, backup/restore verification, and real-vs-mock component coverage.

## Independent review and `v0.24.0` contract fixes

Reconciliation against the locally installed Omnigent `v0.24.0` package (`omnigent 0.24.0`) and a disposable loopback SQLite server identified and fixed four concrete mismatches that mock tests alone did not catch:

1. **`GET /v1/memory/entries` pagination cap:** Upstream `v0.24.0` enforces `page_size <= 100` (`MAX_PAGE_SIZE = 100`). Previously the client sent `page_size=200`, which failed with HTTP `422` whenever `OMNIGENT_FEATURES=memory` was enabled. Fixed via `MAX_MEMORY_PAGE_SIZE = 100`, plus client-side validation of `MAX_PATH_LENGTH = 512`, `MAX_DESCRIPTION_LENGTH = 512`, and `MAX_CONTENT_BYTES = 16_000`.
2. **Session title max length:** `SessionCreateRequest.title` enforces `max_length=200` (`USER_SESSION_TITLE_MAX_CHARS = 200`). Previously `planner.py` and `continuation.py` truncated to `240` chars, causing HTTP `422` on long ChatGPT titles. Fixed via `MAX_SESSION_TITLE_CHARS = 200`.
3. **Label column limits:** `SqlConversationLabel` defines `key VARCHAR(128)` and `value VARCHAR(256)` (`LABEL_VALUE_MAX_LEN = 256`). SQLite silently permits longer strings while PostgreSQL enforces the limit. `planner.py` and `continuation.py` now bound all label keys to `128` chars and all label values to `256` chars (previously continuation labels sliced to `500`).
4. **Duplicate bundled attachment uploads & changed-source detection:** When an attachment appeared in both `metadata.attachments` and `content.parts`, `bundled_attachments_to_upload` listed and uploaded it twice. Now deduplicated in order. Duplicate conversations whose `content_hash` changed in a newer export still stay `skip_duplicate` (never overwriting existing archives), while setting `content_changed: true` and emitting a review warning.

## Live disposable synthetic acceptance (`v0.24.0`)

Verified end-to-end against an isolated, disposable SQLite Omnigent `v0.24.0` instance on `127.0.0.1` (no production connection, no Docker privileges required, automated in `tests/test_omnigent_migration_web.py`):

- `POST /v1/imports` with `source="chatgpt"` rejected with HTTP `422` as expected.
- Default mode (`Feature.MEMORY` disabled): `memory_enabled() == False`; approved memory entry staged privately to `staged-memories/projects__RootedOps__omnigent-oidc-routing.md`, unapproved entry skipped.
- Memory-enabled mode (`OMNIGENT_FEATURES=memory`): `memory_enabled() == True`; approved entry written via `PUT /v1/memory/entry`, unapproved entry skipped, and subsequent reimport deduplicated cleanly.
- Selective import & exclusion: 2 selected conversations imported, 1 excluded, 2 unselected never sent (`GET /v1/sessions?include_archived=true&search_query=tomato` returns `0`).
- Non-executable history: imported sessions have `archived=True`, `host_id=None`, `runner_id=None`, `status=idle`, `omnigent.import.source=chatgpt`, and item types restricted to `{"message", "resource_event"}` (no `function_call`, `terminal_command`, or `slash_command`).
- Bundled attachment `file-synth-001-architecture-note.txt` uploaded once.
- Searchability: `GET /v1/sessions?include_archived=true&project=RootedOps-Synthetic-Pilot&search_query=host-gateway` returns `1` hit (`include_archived=false` returns `0`).
- Cross-machine reimport idempotency with a fresh empty state ledger: `conversations_duplicate_skipped=2`, `conversations_to_import=0`, `memories_duplicate_skipped=1`, `projects_to_reuse=1`.
- Continuation session created separately (`distinct=True`, `archived=False`, `host_id=None`, `status=idle`) with bounded provenance labels and untrusted-history framing.

## Web-oriented operator workflow and upstream gaps

Because Omnigent `v0.24.0`'s built-in web UI (`ImportSessionsPanel.tsx`) only covers local coding harnesses in `HOST_PORTABLE_IMPORT_SOURCES` (`claude`, `codex`, `pi`, `opencode`) and provides no browser archive upload, selection, redaction, or memory-review flow, RootedOps adds a minimal **loopback-only local web operator console** (`integrations/omnigent_migration/web.py`, invoked via `scripts/omnigent_chatgpt_migrate.py serve`):

1. Load an official ChatGPT export `.zip`/directory by local path or bounded private upload (mode `0600` in mode-`0700` staging dir; original archive untouched).
2. View inventory counts, `gizmo_id` groups, branch/attachment statistics, and unsupported-metadata notices.
3. Filter, review, and selectively check conversations into a target Omnigent project.
4. Edit exclusions, regex redaction rules, project mapping/instructions, approved memory entries, and preview dry-run plans (optionally checking the target server for duplicates and `/v1/memory`).
5. Apply approved historical import (requires explicit confirmation checkbox; supports safe resume).
6. Generate/edit a reviewed continuation summary and export a `#216`-compatible task submission draft JSON.
7. Preview and create a separate native continuation session (requires explicit confirmation checkbox).

Security controls: strictly binds to loopback (`127.0.0.1`, `localhost`, `::1`), enforces `Host`/`Origin` validation, requires a per-process CSPRNG `X-Migration-CSRF` header on all `POST` requests, sets strict CSP/framing headers, renders all untrusted archive text via DOM `textContent`, and never persists bearer tokens.

## Project continuity templates and `#216` coordination

Default-deny, non-invented templates live under `integrations/omnigent_migration/projects/` for:

1. `RootedOps` (`rootedops/`, preferred first pilot)
2. `MushroomProcess` (`mushroomprocess/`)
3. `OrgWorks` (`orgworks/`)
4. `SignatureGate` (`signaturegate/`)
5. `BookWorks-Infrastructure` (`bookworks-infra/`, selective infrastructure/build-pipeline conversations only)

Each directory provides `manifest.template.json` (`selected: false`, empty `chatgpt_gizmo_ids`/`conversation_ids`, no invented session IDs), `instructions.md`, and `decisions.md`.

### Coordination with RootedOps `#216` (durable orchestration)

RootedOps `#216` (developed on separate branches; not modified or duplicated here) owns worker routing, reservations, workspace receipts, and durable task state. A reviewed migrated conversation hands off cleanly into `#216` via `build_issue_216_task_submission()` (CLI: `continue --emit-216-task <path>`, or Step 6 in the local web console), emitting a JSON draft matching `#216`'s `validate_submission` contract:

- `objectives` (non-empty list of reviewed current statements)
- `acceptance_criteria` (optional list of verifiable criteria)
- `repository` (`OWNER/NAME`), `source_revision` (exact 40-char Git SHA), `task_branch` (required together for repo tasks)
- `issue`, `priority` (`low`|`normal`|`high`|`urgent`), `deadline`, `idempotency_key`, optional `routing`
- `provenance` block recording `source_kind="reviewed_chatgpt_migration_continuation"`, `untrusted_historical_inputs_reviewed=true`, `source_session_ids`, `source_chatgpt_ids`, and `memory_paths`

The operator submits that reviewed JSON separately through `#216`'s orchestration CLI when ready.

## Concrete first-project (`RootedOps`) migration acceptance procedure

1. Keep the real official ChatGPT export ZIP outside Git in a private mode-`0700` directory (for example `$HOME/.local/share/rootedops-chatgpt-migration`). Do not modify the original archive.
2. Start the loopback console or run the CLI locally:
   - Web: `python3 scripts/omnigent_chatgpt_migrate.py serve --state-dir "$HOME/.local/share/rootedops-chatgpt-migration" --server https://omnigent.dankmushrooms.net`
   - Or CLI: `inventory` -> `init-manifest` using `integrations/omnigent_migration/projects/rootedops/manifest.template.json` as reference.
3. Map only the verified `RootedOps` `gizmo_id` (or explicit `conversation_ids`), add exclusions and regex redaction rules, supply reviewed `project_instructions` from `AGENTS.md`, and leave any unreviewed memory entries `approved: false`.
4. Run dry-run `plan --server https://omnigent.dankmushrooms.net`; confirm zero `blocked_secrets`, zero unwanted conversations, and verify `memory_api_available` status (`false` is expected unless `OMNIGENT_FEATURES=memory` is separately approved).
5. Run live `import --apply --confirm-import` for 1–3 representative `RootedOps` threads first (including one branched thread if available).
6. In the Omnigent web UI, verify each imported session appears under Archived in project `RootedOps`, shows `chatgpt` provenance, has no bound host/runner, is searchable via archived search, and contains no executable tool calls.
7. Re-run `plan` with the same (and a fresh empty) state ledger and confirm `conversations_to_import == 0`.
8. Run `continue` (or Step 6–7 in the web console) with an explicit workspace path and Git checkpoint to create a separate executable native session (or export a `#216` task submission draft). Confirm no historical action is replayed.

## Candidate pilot sequence

Eventual real-data pilot order (only after synthetic acceptance and separate operator authorization):

1. `RootedOps` (preferred first real pilot)
2. `MushroomProcess`
3. `OrgWorks`
4. `SignatureGate`
5. `SignatureGate-Appsmith` (separate UI repository)
6. Selected `BookWorks` infrastructure and development conversations only

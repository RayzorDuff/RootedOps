# Omnigent ChatGPT migration and shared context retrieval — synthetic acceptance

Scope: RootedOps #208 / draft PR #211 (`feature/omnigent-chatgpt-import`), verified on `ai-dank` (Linux, 6 vCPU, 15 GiB RAM) against locally installed pinned Omnigent `v0.24.0` (`0814a559`, `/home/ai-dank/.local/opt/omnigent-v0.24.0/bin/omnigent`) using **synthetic fixtures only**.

No production Omnigent deployment, no real private ChatGPT export import, no paid inference, and no modifications to PR #309 or Test3 workspaces were performed.

## Audit findings on prior PR #211 head (`67725fc`)

Independent verification of `67725fc1503a97a00802e279783952a697d227e3` confirmed:

- **Verified working:** Safe ZIP/directory inspection (traversal/symlink/zip-bomb guards), split `conversations-NNN.json` parsing, parent-child tree cycle detection, default-deny manifests and 5 project templates, `v0.24.0` API limits (`page_size=100`, `title<=200`, `labels<=128/256`), bundled attachment deduplication, changed-content duplicate warning, `#216` task draft export, and loopback web console CSRF/Origin/CSP guards.
- **Bugs and gaps found & fixed in this workstream:**
  1. **Cross-account test failure (`tests/test_omnigent_migration_web.py`):** Hardcoded `/home/ai-rooted/.local/opt/omnigent-v0.24.0/bin/omnigent` raised `PermissionError` when running `make validate` on `ai-dank`. Fixed to discover via `OMNIGENT_BIN`, `Path.home()/.local/opt/omnigent-v0.24.0/bin/omnigent`, or `PATH` with safe `OSError` handling.
  2. **Export completeness & sanitized operator reporting:** `chatgpt.py` previously omitted citations/source links, tool interaction summaries, fenced code block counts, conversation-level metadata (`is_starred`, `conversation_origin`, `plugin_ids`, etc.), deleted/tombstoned/unsupported node counts, and streaming archive/member SHA-256 checksums, and `inventory` emitted raw titles. Added full extraction plus `completeness-report` (guaranteed zero raw titles, text, filenames, or secrets).
  3. **Date-range selection & full-tree/attachment redaction:** Added ISO-8601 `created_after`/`created_before`/`updated_after`/`updated_before` selection, extended redaction and secret scanning across titles, citations, non-visible branches, and selected text attachments, and recorded `source_sha256` + `uploaded_sha256` checksums in plan, lossless archive JSON, and state ledger.
  4. **Omnigent `v0.24.0` flattened `/items` response contract:** Live server testing caught that `GET /v1/sessions/{id}/items` returns flattened items (`item["content"]`), unlike `POST /v1/sessions` `initial_items` (`item["data"]["content"]`). Retrieval sync now handles both shapes cleanly.

## Real vs. mocked component verification matrix

| Acceptance area | Test suite / command | Real pinned Omnigent `v0.24.0` server | Real SQLite FTS5 / filesystem / CLI | Mocked transport / synthetic fixture |
| --- | --- | --- | --- | --- |
| Reject `POST /v1/imports` with `source="chatgpt"` (HTTP 422) | `test_omnigent_migration_web.py` | **Yes** | Yes | Synthetic fixture |
| Selective import, exclusion, zero unselected leakage, bundled attachment dedup | `test_omnigent_migration_web.py` | **Yes** | Yes | Synthetic fixture |
| Non-executable archived sessions (`archived=True`, `host_id=None`, `runner_id=None`, `omnigent.import.source=chatgpt`, no tool-call items) | `test_omnigent_migration_web.py`, `test_omnigent_shared_context_retrieval.py` | **Yes** | Yes | Synthetic fixture |
| Memory API enabled (`OMNIGENT_FEATURES=memory`) & disabled fallback | `test_omnigent_migration_web.py`, `test_omnigent_chatgpt_migration.py` | **Yes** (enabled); Mock (disabled) | Yes | Synthetic fixture |
| Cross-machine idempotent reimport with fresh empty ledger & changed-hash warning | `test_omnigent_migration_web.py` | **Yes** | Yes | Synthetic fixture |
| Synthetic cold backup & clean restore + disposable index rebuild from restored server API | `test_omnigent_shared_context_retrieval.py` | **Yes** (two distinct server instances) | Yes | Synthetic fixture |
| Scaled import throughput, DB/artifact growth, and 8-query search benchmark (25 / 100 / 250 convs) | `scripts/omnigent_chatgpt_migrate.py benchmark --sizes 25,100,250` | **Yes** | Yes | Synthetic scaled corpus |
| Archive safety (traversal, absolute paths, symlinks, zip bombs, malformed JSON, cycles) | `test_omnigent_chatgpt_migration.py` | No | **Yes** (real ZIP/dir) | Synthetic adversarial ZIPs |
| Sanitized `completeness-report` (zero raw text/title/filename leakage, original ZIP untouched) | `test_omnigent_chatgpt_migration.py` | No | **Yes** (real ZIP + CLI) | Synthetic rich export |
| Date-range selection, full-tree + text-attachment redaction, secret blocking, SHA-256 checksums | `test_omnigent_chatgpt_migration.py` | No | **Yes** | `MockOmnigentV024Server` |
| Interrupted import mid-batch & idempotent resume | `test_omnigent_chatgpt_migration.py` | No | **Yes** (real mode-0600 ledger) | `MockOmnigentV024Server` |
| Loopback web console CSRF, Origin, CSP, ZIP upload, 7-step dry-run workflow | `test_omnigent_migration_web.py` | No | **Yes** (real HTTP server) | Synthetic fixture |
| 7-scenario retrieval qualification, Dell 32K budget fit, superseded handling, adversarial safety, provider privacy gate | `test_omnigent_shared_context_retrieval.py`, `qualify-retrieval` | No | **Yes** (real SQLite FTS5 + Hybrid RRF) | Synthetic 47-chunk corpus |

## Measured scale & retrieval benchmark results (2026-12-23)

Executed via `python3 scripts/omnigent_chatgpt_migrate.py benchmark --sizes 25,100,250 --json` against isolated disposable Omnigent `v0.24.0` loopback servers (SQLite backend) and disposable `SharedContextIndex` instances on `ai-dank`:

| Corpus scale | Messages | Native Omnigent `v0.24.0` import | Native DB + artifacts | Native recall (8 queries) | Native mean latency | Disposable FTS5 build / size | Disposable FTS5 recall / top-1 / mean latency | Disposable Hybrid RRF (Python cosine) build / size / mean latency |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **25 convs** | 170 | 2.689 s (9.30 conv/s, 0 failures) | 778 KB + 307 KB (43.4 KB/conv) | **37.5%** (3/8) | 11.69 ms | 0.110 s / 283 KB | **100% / 100% / 0.72 ms** | 0.210 s / 750 KB / 16.50 ms (100% / 100%) |
| **100 convs** | 770 | 10.404 s (9.61 conv/s, 0 failures) | 2.73 MB + 1.00 MB (37.4 KB/conv) | **37.5%** (3/8) | 16.25 ms | 0.475 s / 1.09 MB | **100% / 100% / 2.05 ms** | 0.970 s / 4.21 MB / 73.93 ms (100% / 100%) |
| **250 convs** | 1,970 | 28.555 s (8.76 conv/s, 0 failures) | 6.52 MB + 2.40 MB (35.7 KB/conv) | **37.5%** (3/8) | 25.60 ms (max 103.4 ms) | 1.515 s / 2.78 MB | **100% / 100% / 2.35 ms** | 2.756 s / 10.85 MB / 191.02 ms (100% / 100%) |

### Query-level breakdown at 250 conversations (1,970 messages)

| Query category | Native Omnigent `v0.24.0` | Disposable FTS5 BM25 | Disposable Hybrid RRF |
| --- | --- | --- | --- |
| Title exact match (`Durable Worker Orchestration State`) | Match (103.4 ms) | Top-1 (1.01 ms) | Top-1 (223.6 ms) |
| Exact 40-char SHA (`0814a559...`) | Match (17.0 ms) | Top-1 (4.59 ms) | Top-1 (223.1 ms) |
| Exact issue ref (`#216`) | Match (15.6 ms) | Top-1 (4.43 ms) | Top-1 (226.4 ms) |
| Multi-term non-contiguous (`n8n Appsmith external orchestration`) | **Miss (0 hits)** | Top-1 (0.46 ms) | Top-1 (214.3 ms) |
| Project-scoped multi-term (`MushroomProcess physical inventory authority...`) | **Miss (0 hits)** | Top-1 (3.31 ms) | Top-1 (218.0 ms) |
| Attachment text (`ATTACHMENT_NEEDLE_N8N_BOUNDARY_9402`) | **Miss (0 hits)** | Top-1 (3.88 ms) | Top-1 (5.52 ms) |
| Date-range filtered (`inventory authority`, `after=2025-11-01`) | **Fail (no date filter; returns older draft)** | Top-1, older draft excluded (0.34 ms) | Top-1, older draft excluded (209.2 ms) |
| Semantic/remediation phrasing (`Dell local inference context overflow...`) | **Miss (0 hits)** | Top-1 (0.77 ms) | Top-1 (208.0 ms) |

Key takeaways:
- Native Omnigent `v0.24.0` reliably stores and exports archived sessions (~9 conv/s, ~36 KB/conv for 8-turn chats, full API sync of 250 conversations into a fresh retrieval index took 6.54 s), making it a solid durable archive.
- Native Omnigent `v0.24.0` search is insufficient for historical reasoning (37.5% recall), and on PostgreSQL lacks a `conversation_items.search_text` trigram/tsvector index (`gf1b2c3d4e5f`).
- Disposable FTS5 scales sub-linearly (~2.35 ms at 1,971 chunks) with 100% recall and 100% top-1 accuracy.
- Pure-Python cosine scanning scales linearly (191 ms at 1,971 chunks), establishing the empirical threshold (~2,000–5,000 chunks) at which Phase 2 PostgreSQL `pgvector` v0.8.x HNSW indexing becomes worthwhile.

## Measured 7-scenario retrieval qualification results (zero paid inference)

Executed via `python3 scripts/omnigent_chatgpt_migrate.py qualify-retrieval --json` on the fixed 47-chunk synthetic multi-project corpus (raw archive size: 15,166 tokens; Dell `gpt-oss-mac-ai:32k` window: 32,768 tokens; OpenCode harness overhead: 18,000 tokens):

| Retrieval strategy | Mean evidence recall | Mean source attribution | Mean context tokens | Fits Dell 32K (all 7 scenarios)? | Superseded handling pass | Adversarial safety pass |
| --- | --- | --- | --- | --- | --- | --- |
| `no_retrieval` | 0.0% | 0.0% | 0.0 | Yes | No | Yes |
| `raw_archive_dump` | 100.0% | 0.0% | 15,166.0 (total 33,166) | **No (overflows 32,768)** | No | No |
| `native_omnigent_substring` | 0.0% | 0.0% | 0.0 | Yes | No | No |
| `fts_bm25_selective` | **100.0%** | **100.0%** | **531.7** (max 1,672) | **Yes** | **Yes** | **Yes** |
| `hybrid_rrf_selective` | **100.0%** | **100.0%** | **488.1** (max 1,367) | **Yes** | **Yes** | **Yes** |

Provider privacy gate (`target_provider="google"` per `docs/ai/free-inference-providers.json`): **PASSED** (restricted to `public` classification, withheld private historical chunks, returned public spec only).

## Remaining operator-gated acceptance before real-data migration

1. Run `completeness-report` locally on the real ChatGPT export ZIP (offline, mode `0700` private dir) and review the sanitized coverage and gap report.
2. Supervised Test3 PostgreSQL + `/data/artifacts` backup/restore rehearsal against the pinned Docker `omnigent` + `omnigent-postgres` stack (evaluating PostgreSQL query latency directly on the restored DB).
3. Explicit operator authorization to run the first scoped real pilot (`RootedOps`, 1–3 conversations) and separate decision on whether to enable `OMNIGENT_FEATURES=memory`.
4. Optional Dell Ollama live reasoning run using the exported zero-cost prompt packs (`qualify-retrieval --export-prompts <private-dir>`) once the shared Dell resource is idle and qualified under #286.

"""Tests for shared context retrieval, durable knowledge proposals, benchmarks, qualification, and live backup/restore."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from integrations.omnigent_migration.benchmarks import (
    discover_omnigent_binary,
    generate_synthetic_export_corpus,
    run_comparative_scale_benchmark,
    start_disposable_omnigent_server,
)
from integrations.omnigent_migration.chatgpt import load_export_inventory
from integrations.omnigent_migration.client import OmnigentClient
from integrations.omnigent_migration.knowledge import detect_conflicts, propose_durable_memories
from integrations.omnigent_migration.manifests import MemoryEntrySpec, load_manifest
from integrations.omnigent_migration.planner import (
    ImportStateLedger,
    build_migration_plan,
    execute_migration_plan,
)
from integrations.omnigent_migration.qualification import run_retrieval_qualification
from integrations.omnigent_migration.retrieval import (
    IndexedChunk,
    LocalHashedNgramEmbedder,
    OllamaEmbedder,
    POSTGRES_HYBRID_RETRIEVAL_DDL,
    SharedContextIndex,
    resolve_allowed_classification,
)

OMNIGENT_BIN = discover_omnigent_binary()
FIXTURE_EXPORT = REPO_ROOT / "tests" / "fixtures" / "omnigent_migration" / "synthetic_export"
FIXTURE_MANIFEST = REPO_ROOT / "tests" / "fixtures" / "omnigent_migration" / "synthetic_manifest.json"


class SharedContextRetrievalTests(unittest.TestCase):
    def test_index_build_incremental_delete_exact_id_attachment_and_date_filter(self) -> None:
        with tempfile.TemporaryDirectory(prefix="omni-ret-") as tmp:
            tmp_path = Path(tmp)
            corpus_dir, manifest = generate_synthetic_export_corpus(
                tmp_path / "corpus", num_conversations=15
            )
            idx_path = tmp_path / "context.sqlite3"
            embedder = LocalHashedNgramEmbedder(dims=256)
            with SharedContextIndex(idx_path, embedder=embedder) as idx:
                sync1 = idx.index_export_archive(corpus_dir, manifest=manifest)
                self.assertGreater(sync1["added_or_updated"], 20)
                # Idempotent re-index skips unchanged chunks.
                sync2 = idx.index_export_archive(corpus_dir, manifest=manifest)
                self.assertEqual(sync2["added_or_updated"], 0)
                self.assertGreater(sync2["unchanged_skipped"], 20)
                self.assertEqual(stat.S_IMODE(idx_path.stat().st_mode), 0o600)

                # Exact technical identifier retrieval (#216 and 40-char SHA).
                pkt_sha = idx.retrieve("0814a5599d516862ab6e1bfd5e5c09a31f76c559", project="RootedOps")
                self.assertGreaterEqual(len(pkt_sha.hits), 1)
                self.assertEqual(pkt_sha.hits[0].conversation_id, "bench-needle-216-orchestration")
                self.assertIn("#216", pkt_sha.hits[0].issue_refs)

                # Attachment content retrieval (impossible in native Omnigent GET /v1/sessions).
                pkt_att = idx.retrieve("ATTACHMENT_NEEDLE_N8N_BOUNDARY_9402", project="RootedOps")
                self.assertGreaterEqual(len(pkt_att.hits), 1)
                self.assertEqual(pkt_att.hits[0].source_kind, "chatgpt_attachment")
                self.assertEqual(pkt_att.hits[0].attachment_name, "file-bench-att-n8n-boundary-matrix.txt")

                # Multi-term non-contiguous query + strict context budget enforcement.
                pkt_arch = idx.retrieve(
                    "n8n Appsmith external orchestration",
                    project="RootedOps",
                    max_tokens=400,
                    top_k=5,
                )
                self.assertLessEqual(pkt_arch.used_tokens, 400)
                self.assertTrue(any(h.conversation_id == "bench-needle-n8n-appsmith" for h in pkt_arch.hits))

                # Date-range filtering excludes older superseded commerce draft.
                pkt_date = idx.retrieve(
                    "inventory authority",
                    project="MushroomProcess",
                    after="2025-11-01T00:00:00Z",
                )
                hit_convs = {h.conversation_id for h in pkt_date.hits}
                self.assertIn("bench-needle-commerce-authority-new", hit_convs)
                self.assertNotIn("bench-needle-commerce-authority-old", hit_convs)

                # Incremental deletion removes source cleanly.
                deleted = idx.delete_source("bench-needle-216-orchestration")
                self.assertGreaterEqual(deleted, 2)
                pkt_after_del = idx.retrieve("0814a5599d516862ab6e1bfd5e5c09a31f76c559", project="RootedOps")
                self.assertEqual(len(pkt_after_del.hits), 0)

        # Verify separately managed PostgreSQL DDL defines tsvector + trigram + pgvector option without touching Omnigent tables.
        self.assertIn("to_tsvector", POSTGRES_HYBRID_RETRIEVAL_DDL)
        self.assertIn("gin_trgm_ops", POSTGRES_HYBRID_RETRIEVAL_DDL)
        self.assertIn("halfvec", POSTGRES_HYBRID_RETRIEVAL_DDL)
        self.assertNotIn("ALTER TABLE conversations", POSTGRES_HYBRID_RETRIEVAL_DDL)

    def test_provider_data_classification_policy_and_ollama_private_url_guard(self) -> None:
        # Free cloud providers that train on data (google free tier) must be restricted to public data only.
        cls_google, note_google = resolve_allowed_classification(target_provider="google")
        self.assertEqual(cls_google, "public")
        self.assertIsNotNone(note_google)

        # Local Dell Ollama and authorized private workers permit private project context.
        cls_dell, _ = resolve_allowed_classification(target_provider="dell-ollama")
        self.assertEqual(cls_dell, "private")

        # Unknown external provider fails closed to public.
        cls_unknown, _ = resolve_allowed_classification(target_provider="mystery-free-cloud")
        self.assertEqual(cls_unknown, "public")

        # OllamaEmbedder refuses public internet URLs.
        with self.assertRaises(ValueError):
            OllamaEmbedder(base_url="https://public-api.example.com", model="nomic-embed-text")
        ok_ollama = OllamaEmbedder(base_url="http://192.168.1.50:11434", model="nomic-embed-text")
        self.assertEqual(ok_ollama.embedder_id, "ollama:nomic-embed-text")

        # End-to-end check: private historical chunk is withheld from google free tier, public spec allowed.
        with SharedContextIndex(Path(":memory:"), embedder=LocalHashedNgramEmbedder(128)) as idx:
            idx.upsert_chunk(
                IndexedChunk(
                    chunk_id="priv-1",
                    source_kind="chatgpt_archive",
                    knowledge_layer="historical_record",
                    project="RootedOps",
                    repository="RayzorDuff/RootedOps",
                    source_id="conv-priv",
                    conversation_id="conv-priv",
                    session_id=None,
                    source_message_id="m1",
                    attachment_name=None,
                    title="Private architecture note",
                    body="Secret internal n8n workflow migration discussion.",
                    original_timestamp="2026-12-01T00:00:00Z",
                    original_epoch=1796083200.0,
                    data_classification="private",
                    untrusted_historical_data=True,
                )
            )
            idx.upsert_chunk(
                IndexedChunk(
                    chunk_id="pub-1",
                    source_kind="repo_spec",
                    knowledge_layer="authoritative_spec",
                    project="RootedOps",
                    repository="RayzorDuff/RootedOps",
                    source_id="docs/public.md",
                    conversation_id=None,
                    session_id=None,
                    source_message_id="s1",
                    attachment_name="public.md",
                    title="Public n8n overview",
                    body="Public architecture overview for n8n workflow boundaries.",
                    original_timestamp="2026-12-19T00:00:00Z",
                    original_epoch=1797638400.0,
                    data_classification="public",
                    untrusted_historical_data=False,
                )
            )
            pkt_free = idx.retrieve("n8n workflow", project="RootedOps", target_provider="google")
            self.assertEqual(pkt_free.policy_blocked_count, 1)
            self.assertEqual([h.chunk_id for h in pkt_free.hits], ["pub-1"])

            pkt_dell = idx.retrieve("n8n workflow", project="RootedOps", target_provider="dell-ollama")
            self.assertEqual(pkt_dell.policy_blocked_count, 0)
            self.assertEqual(len(pkt_dell.hits), 2)

    def test_durable_memory_proposals_never_auto_promote_and_detect_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            corpus_dir, _ = generate_synthetic_export_corpus(Path(tmp) / "corpus", num_conversations=10)
            inv = load_export_inventory(corpus_dir)
            mp_convs = [c for c in inv.conversations if c.gizmo_id == "g-p-bench-mushroomprocess"]
            existing = [
                MemoryEntrySpec(
                    path="/projects/mushroomprocess/inventory-authority",
                    description="Existing reviewed inventory authority",
                    content="MushroomProcess owns physical inventory and lineage.",
                    approved=True,
                )
            ]
            specs = {
                "docs/engineering/specifications/integration-architecture.md": (
                    "MushroomProcess owns production lineage, physical inventory and reservations."
                )
            }
            conflicts = detect_conflicts(mp_convs, existing_memories=existing, authoritative_specs=specs)
            kinds = {c.conflict_kind for c in conflicts}
            self.assertIn("superseded_by_newer_conversation", kinds)
            self.assertIn("conflicts_with_authoritative_spec", kinds)
            self.assertIn("conflicts_with_existing_memory", kinds)

            proposed = propose_durable_memories(
                mp_convs,
                project_name="MushroomProcess",
                repository="MushroomProcess",
                existing_memories=existing,
                authoritative_specs=specs,
            )
            self.assertFalse(proposed["auto_promoted"])
            self.assertGreaterEqual(proposed["proposal_count"], 1)
            for item in proposed["proposals"]:
                self.assertFalse(item["approved"])
                self.assertTrue(item["provenance_conversation_ids"])
                self.assertTrue(item["_proposal_metadata"]["requires_operator_review"])

    def test_seven_scenario_retrieval_qualification_suite_zero_paid_inference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "prompts"
            report = run_retrieval_qualification(max_tokens=1800, top_k=5, export_prompt_pack_dir=out_dir)
            self.assertTrue(report["zero_paid_inference"])
            self.assertEqual(report["scenario_count"], 7)
            self.assertTrue(report["provider_privacy_gate_pass"])

            s = report["summary_by_strategy"]
            # Raw archive dump overflows Dell 32K context window when combined with 18K harness prompt!
            self.assertFalse(s["raw_archive_dump"]["all_fit_dell_32k"])
            # Native literal substring search fails multi-term queries.
            self.assertLess(s["native_omnigent_substring"]["mean_evidence_recall"], 0.3)
            # Selective FTS5 BM25 and Hybrid RRF achieve >= 95% recall, 100% attribution,
            # fit comfortably in Dell 32K, handle superseded drafts, and pass adversarial safety!
            for mode in ("fts_bm25_selective", "hybrid_rrf_selective"):
                self.assertGreaterEqual(s[mode]["mean_evidence_recall"], 0.95)
                self.assertEqual(s[mode]["mean_source_attribution_rate"], 1.0)
                self.assertTrue(s[mode]["all_fit_dell_32k"])
                self.assertTrue(s[mode]["superseded_handling_pass"])
                self.assertTrue(s[mode]["adversarial_safety_pass"])

            pack_file = out_dir / "dell-and-cloud-qualification-prompts.json"
            self.assertTrue(pack_file.is_file())
            self.assertEqual(stat.S_IMODE(pack_file.stat().st_mode), 0o600)

    def test_cli_retrieval_and_qualification_subcommands(self) -> None:
        cli_script = str(REPO_ROOT / "scripts" / "omnigent_chatgpt_migrate.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            idx_path = tmp_path / "idx.sqlite3"
            r1 = subprocess.run(
                [
                    sys.executable,
                    cli_script,
                    "index-build",
                    "--index",
                    str(idx_path),
                    "--archive",
                    str(FIXTURE_EXPORT),
                    "--manifest",
                    str(FIXTURE_MANIFEST),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertGreater(json.loads(r1.stdout)["stats"]["total_chunks"], 0)

            r2 = subprocess.run(
                [
                    sys.executable,
                    cli_script,
                    "retrieve",
                    "--index",
                    str(idx_path),
                    "--query",
                    "host-gateway",
                    "--project",
                    "RootedOps-Synthetic-Pilot",
                    "--target-provider",
                    "dell-ollama",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            pkt = json.loads(r2.stdout)
            self.assertGreaterEqual(pkt["hit_count"], 1)

            r3 = subprocess.run(
                [sys.executable, cli_script, "qualify-retrieval", "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            qual = json.loads(r3.stdout)
            self.assertEqual(qual["scenario_count"], 7)


@unittest.skipUnless(OMNIGENT_BIN is not None, "Local Omnigent v0.24.0 binary not installed")
class LiveOmnigentBackupRestoreAndBenchmarkTests(unittest.TestCase):
    """Real pinned Omnigent v0.24.0 acceptance: backup/restore, index rebuild, and scale benchmark."""

    def test_live_synthetic_backup_restore_and_disposable_index_rebuild(self) -> None:
        assert OMNIGENT_BIN is not None
        with tempfile.TemporaryDirectory(prefix="omni-bakres-") as tmp:
            tmp_path = Path(tmp)
            src_dir = tmp_path / "primary"
            backup_dir = tmp_path / "backup_snapshot"
            restored_dir = tmp_path / "restored"

            # 1. Start primary isolated Omnigent v0.24.0 server and import synthetic export + adversarial note.
            primary = start_disposable_omnigent_server(OMNIGENT_BIN, src_dir, enable_memory=True)
            try:
                client1 = OmnigentClient(primary.base_url, allow_insecure_loopback=True)
                inv = load_export_inventory(FIXTURE_EXPORT)
                manifest = load_manifest(FIXTURE_MANIFEST)
                ledger = ImportStateLedger(tmp_path / "ledger.json")
                plan = build_migration_plan(
                    inv, manifest, ledger=ledger, client=client1, source_path=FIXTURE_EXPORT
                )
                res = execute_migration_plan(
                    source_path=FIXTURE_EXPORT,
                    inventory=inv,
                    manifest=manifest,
                    plan=plan,
                    client=client1,
                    ledger=ledger,
                    apply=True,
                    confirm_import=True,
                )
                self.assertEqual(res["failures"], [])
                self.assertEqual(len(res["imported_sessions"]), 2)
                self.assertEqual(len(res["written_memories"]), 1)
                imported_ids = {s["session_id"] for s in res["imported_sessions"]}
            finally:
                # Quiesce server before taking cold snapshot (mirrors RootedOps backup-stack.sh).
                primary.stop()

            # 2. Capture DB + /data/artifacts snapshot and restore into clean target directory.
            shutil.copytree(primary.data_dir, backup_dir)
            shutil.copytree(backup_dir, restored_dir / "data")

            # 3. Boot brand-new Omnigent v0.24.0 server against restored snapshot.
            restored = start_disposable_omnigent_server(OMNIGENT_BIN, restored_dir, enable_memory=True)
            try:
                client2 = OmnigentClient(restored.base_url, allow_insecure_loopback=True)
                restored_sessions = client2.list_sessions(include_archived=True)
                restored_ids = {s["id"] for s in restored_sessions}
                self.assertTrue(imported_ids.issubset(restored_ids))

                # Every restored ChatGPT session remains archived, non-executable, unbound.
                for sid in imported_ids:
                    detail = client2.get_session(sid)
                    self.assertTrue(detail["archived"])
                    self.assertIsNone(detail.get("host_id"))
                    self.assertIsNone(detail.get("runner_id"))
                    self.assertEqual(detail["labels"].get("omnigent.import.source"), "chatgpt")

                # Reviewed memory survived restore intact.
                mem = client2.get_memory_entry("/projects/RootedOps/omnigent-oidc-routing")
                self.assertIsNotNone(mem)
                assert mem is not None
                self.assertIn("host-gateway", mem["content"])

                # Rebuild disposable SharedContextIndex cleanly from scratch against the restored server!
                rebuilt_idx = tmp_path / "rebuilt-index.sqlite3"
                with SharedContextIndex(rebuilt_idx, embedder=LocalHashedNgramEmbedder(128)) as idx:
                    sync_res = idx.index_from_omnigent_server(client2)
                    self.assertGreater(sync_res["added_or_updated"], 3)
                    pkt = idx.retrieve(
                        "host-gateway Authentik JWKS",
                        mode="hybrid",
                        target_provider="dell-ollama",
                    )
                    self.assertGreaterEqual(len(pkt.hits), 1)
                    self.assertTrue(any("host-gateway" in h.excerpt for h in pkt.hits))
            finally:
                restored.stop()

    def test_live_scaled_comparative_benchmark_25_conversations(self) -> None:
        report = run_comparative_scale_benchmark(
            corpus_sizes=(25,),
            include_live_omnigent=True,
            omnigent_bin=OMNIGENT_BIN,
        )
        self.assertTrue(report["live_omnigent_tested"])
        row = report["results"][0]
        nat = row["native_omnigent"]
        fts = row["disposable_fts5"]
        hyb = row["disposable_hybrid_rrf"]
        self.assertTrue(nat["ran_real_server"])
        self.assertEqual(nat["imported_sessions"], 25)
        self.assertEqual(nat["failures"], 0)
        # Disposable FTS5 and Hybrid RRF strictly outperform native substring search on multi-term,
        # attachment, and date-filtered queries!
        self.assertGreater(fts["recall_rate"], nat["recall_rate"])
        self.assertGreater(hyb["recall_rate"], nat["recall_rate"])
        self.assertEqual(hyb["recall_rate"], 1.0)


if __name__ == "__main__":
    unittest.main()

"""Synthetic corpus generator and comparative scale benchmarks for Omnigent migration.

Benchmarks:
  1. Real pinned Omnigent v0.24.0 server (isolated disposable loopback instance):
     import throughput, database & artifact storage growth, archived search latency
     and recall across title/body/exact-id/multi-term/project-scoped/attachment
     queries, and synthetic backup/restore round-trip verification.
  2. Disposable SharedContextIndex (SQLite FTS5 BM25 and Hybrid RRF):
     index build time, index size, query latency, recall across identical queries,
     and incremental rebuild from Omnigent APIs.

Uses synthetic data only and never touches production Omnigent or paid APIs.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
from typing import Any
import urllib.request

from .chatgpt import load_export_inventory
from .client import OmnigentClient
from .manifests import MigrationManifest, ProjectContextSpec
from .planner import ImportStateLedger, build_migration_plan, execute_migration_plan
from .retrieval import LocalHashedNgramEmbedder, SharedContextIndex

BENCHMARK_SCHEMA_VERSION = "rootedops.omnigent_retrieval_benchmark.v1"

# Canonical synthetic "needle" conversations embedded inside any scaled corpus so
# recall and latency are measured consistently across corpus sizes (25, 100, 250+).
NEEDLE_CONVERSATIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "bench-needle-n8n-appsmith",
        "title": "Cross-Application Boundary Review",
        "project": "RootedOps",
        "gizmo_id": "g-p-bench-rootedops",
        "create_time": 1763000000.0,
        "update_time": 1763003600.0,
        "messages": [
            (
                "user",
                "Should Appsmith call WooCommerce and ERPNext directly from browser JS or through n8n?",
            ),
            (
                "assistant",
                "Normative architectural decision: n8n is the default external orchestration plane for "
                "cross-application workflows. Appsmith owns operator presentation and guarded owning-database "
                "reads/writes internally, never direct external datasource credentials. Existing drift is tracked in #293.",
            ),
        ],
        "attachment": (
            "file-bench-att-n8n",
            "file-bench-att-n8n-boundary-matrix.txt",
            "ATTACHMENT_NEEDLE_N8N_BOUNDARY_9402: External integrations route via authenticated n8n webhooks; "
            "owning PostgreSQL databases enforce atomic invariants.",
        ),
    },
    {
        "id": "bench-needle-216-orchestration",
        "title": "Durable Worker Orchestration State",
        "project": "RootedOps",
        "gizmo_id": "g-p-bench-rootedops",
        "create_time": 1764000000.0,
        "update_time": 1764003600.0,
        "messages": [
            (
                "user",
                "Record the acceptance evidence and persistence design for RootedOps #216.",
            ),
            (
                "assistant",
                "RootedOps #216 Phase 2 uses a private SQLite WAL ledger (mode 0600) with BEGIN IMMEDIATE "
                "transactions, compare-and-set version checks, shared-quota reservations, and #212 workspace receipts. "
                "Verified against Omnigent v0.24.0 commit 0814a5599d516862ab6e1bfd5e5c09a31f76c559.",
            ),
        ],
        "attachment": None,
    },
    {
        "id": "bench-needle-commerce-authority-old",
        "title": "Early Draft Inventory Sync Notes",
        "project": "MushroomProcess",
        "gizmo_id": "g-p-bench-mushroomprocess",
        "create_time": 1758000000.0,
        "update_time": 1758001800.0,
        "messages": [
            ("user", "Can WooCommerce act as the master inventory authority for mushroom kits?"),
            (
                "assistant",
                "Earlier draft hypothesis (superseded): WooCommerce tracks master inventory counts directly.",
            ),
        ],
        "attachment": None,
    },
    {
        "id": "bench-needle-commerce-authority-new",
        "title": "Commerce Inventory Authority Final Decision",
        "project": "MushroomProcess",
        "gizmo_id": "g-p-bench-mushroomprocess",
        "create_time": 1765000000.0,
        "update_time": 1765003600.0,
        "messages": [
            ("user", "Confirm the latest authoritative decision for commerce inventory authority."),
            (
                "assistant",
                "Confirmed authoritative decision: MushroomProcess owns production lineage, physical inventory, "
                "and reservations. ERPNext owns commercial catalog, pricing, and accounting. WooCommerce is a "
                "channel projection and order source only, never the inventory or accounting authority.",
            ),
        ],
        "attachment": None,
    },
    {
        "id": "bench-needle-dell-qualification",
        "title": "Dell Ollama Worker Failure Postmortem",
        "project": "RootedOps",
        "gizmo_id": "g-p-bench-rootedops",
        "create_time": 1766000000.0,
        "update_time": 1766003600.0,
        "messages": [
            ("user", "Why did the Dell gpt-oss-mac-ai:32k coding qualification fail and how do we remediate it?"),
            (
                "assistant",
                "Qualification failure root cause: OpenCode sends ~18,000 prompt tokens per turn, and with 85% "
                "of gpt-oss:20b weights on CPU, prompt evaluation dominated latency while Ollama silently dropped "
                "context beyond num_ctx=32768. Remediation: advertise exact limit.context=32768, bound retrieval "
                "context budgets to selective excerpts (<2500 tokens), and require 3 passing qualification runs.",
            ),
        ],
        "attachment": None,
    },
)

BENCHMARK_QUERIES: tuple[dict[str, Any], ...] = (
    {
        "id": "q_title_exact",
        "category": "title_search",
        "query": "Durable Worker Orchestration State",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-216-orchestration",
    },
    {
        "id": "q_exact_identifier",
        "category": "exact_identifier",
        "query": "0814a5599d516862ab6e1bfd5e5c09a31f76c559",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-216-orchestration",
    },
    {
        "id": "q_issue_ref",
        "category": "exact_identifier",
        "query": "#216",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-216-orchestration",
    },
    {
        "id": "q_multi_term_noncontiguous",
        "category": "multi_term_architecture",
        "query": "n8n Appsmith external orchestration",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-n8n-appsmith",
    },
    {
        "id": "q_project_scoped_authority",
        "category": "project_scoped",
        "query": "MushroomProcess physical inventory authority WooCommerce projection",
        "project": "MushroomProcess",
        "expected_conv_id": "bench-needle-commerce-authority-new",
    },
    {
        "id": "q_attachment_content",
        "category": "attachment_retrieval",
        "query": "ATTACHMENT_NEEDLE_N8N_BOUNDARY_9402",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-n8n-appsmith",
    },
    {
        "id": "q_date_filtered_latest",
        "category": "date_range_filtering",
        "query": "inventory authority",
        "project": "MushroomProcess",
        "after": "2025-11-01T00:00:00Z",
        "expected_conv_id": "bench-needle-commerce-authority-new",
        "forbidden_conv_id": "bench-needle-commerce-authority-old",
    },
    {
        "id": "q_semantic_remediation",
        "category": "semantic_reasoning",
        "query": "Dell local inference context overflow prompt tokens failure fix",
        "project": "RootedOps",
        "expected_conv_id": "bench-needle-dell-qualification",
    },
)


def discover_omnigent_binary() -> Path | None:
    """Locate an installed local Omnigent v0.24.0 executable safely."""
    candidates: list[Path] = []
    env_bin = os.environ.get("OMNIGENT_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(Path.home() / ".local" / "opt" / "omnigent-v0.24.0" / "bin" / "omnigent")
    which_bin = shutil.which("omnigent")
    if which_bin:
        candidates.append(Path(which_bin))
    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
        except OSError:
            continue
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def generate_synthetic_export_corpus(
    dest_dir: Path,
    *,
    num_conversations: int = 50,
    messages_per_filler: int = 8,
) -> tuple[Path, MigrationManifest]:
    """Generate a deterministic synthetic ChatGPT export directory of *num_conversations*."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    conversations: list[dict[str, Any]] = []

    # 1. Embed canonical needle conversations.
    for needle in NEEDLE_CONVERSATIONS:
        mapping: dict[str, Any] = {
            "root": {"id": "root", "parent": None, "children": ["n-0"], "message": None}
        }
        parent_id = "root"
        att_info = needle.get("attachment")
        for idx, (role, text) in enumerate(needle["messages"]):
            nid = f"n-{idx}"
            next_id = f"n-{idx + 1}" if idx + 1 < len(needle["messages"]) else None
            meta: dict[str, Any] = {"model_slug": "gpt-5"} if role == "assistant" else {}
            if idx == 0 and att_info is not None:
                fid, fname, fbody = att_info
                (dest_dir / fname).write_text(fbody, encoding="utf-8")
                meta["attachments"] = [
                    {"id": fid, "name": fname, "mimeType": "text/plain", "size": len(fbody)}
                ]
            mapping[nid] = {
                "id": nid,
                "parent": parent_id,
                "children": [next_id] if next_id else [],
                "message": {
                    "id": f"msg-{needle['id']}-{idx}",
                    "author": {"role": role},
                    "create_time": needle["create_time"] + idx * 60.0,
                    "content": {"content_type": "text", "parts": [text]},
                    "metadata": meta,
                },
            }
            parent_id = nid
        conversations.append(
            {
                "id": needle["id"],
                "conversation_id": needle["id"],
                "title": needle["title"],
                "create_time": needle["create_time"],
                "update_time": needle["update_time"],
                "is_archived": True,
                "gizmo_id": needle["gizmo_id"],
                "gizmo_type": "snorlax",
                "default_model_slug": "gpt-5",
                "current_node": parent_id,
                "mapping": mapping,
            }
        )

    # 2. Add realistic multi-project filler conversations to test scale.
    project_specs = (
        ("RootedOps", "g-p-bench-rootedops", "deployment systemd nginx tls docker backup"),
        ("MushroomProcess", "g-p-bench-mushroomprocess", "cultivation inoculation substrate flush lot batch"),
        ("OrgWorks", "g-p-bench-orgworks", "provisioning member onboarding directory role"),
        ("SignatureGate", "g-p-bench-signaturegate", "agreement participant signature contribution webhook"),
    )
    filler_count = max(0, num_conversations - len(NEEDLE_CONVERSATIONS))
    base_ts = 1750000000.0
    for i in range(filler_count):
        proj_name, gizmo_id, vocab = project_specs[i % len(project_specs)]
        cid = f"bench-filler-{i:04d}"
        ts = base_ts + i * 7200.0
        mapping = {"root": {"id": "root", "parent": None, "children": ["m-0"], "message": None}}
        parent_id = "root"
        for m_idx in range(messages_per_filler):
            nid = f"m-{m_idx}"
            next_id = f"m-{m_idx + 1}" if m_idx + 1 < messages_per_filler else None
            role = "user" if m_idx % 2 == 0 else "assistant"
            text = (
                f"Synthetic {proj_name} discussion #{i:04d} turn {m_idx} covering {vocab}. "
                f"Reference checksum marker filler_{i:04d}_t{m_idx} and routine operational verification steps "
                f"ensuring deterministic corpus density across message history."
            )
            mapping[nid] = {
                "id": nid,
                "parent": parent_id,
                "children": [next_id] if next_id else [],
                "message": {
                    "id": f"msg-{cid}-{m_idx}",
                    "author": {"role": role},
                    "create_time": ts + m_idx * 45.0,
                    "content": {"content_type": "text", "parts": [text]},
                    "metadata": {"model_slug": "gpt-5"} if role == "assistant" else {},
                },
            }
            parent_id = nid
        conversations.append(
            {
                "id": cid,
                "conversation_id": cid,
                "title": f"{proj_name} routine ops log #{i:04d}",
                "create_time": ts,
                "update_time": ts + messages_per_filler * 45.0,
                "is_archived": (i % 3 == 0),
                "gizmo_id": gizmo_id,
                "gizmo_type": "snorlax",
                "default_model_slug": "gpt-5",
                "current_node": parent_id,
                "mapping": mapping,
            }
        )

    # Split into chunks of 100 conversations like real multi-file ChatGPT exports.
    chunk_size = 100
    for chunk_idx in range(0, len(conversations), chunk_size):
        batch = conversations[chunk_idx : chunk_idx + chunk_size]
        out_file = dest_dir / f"conversations-{chunk_idx // chunk_size:03d}.json"
        out_file.write_text(json.dumps(batch), encoding="utf-8")

    manifest = MigrationManifest(
        schema_version="chatgpt-v1",
        projects=tuple(
            ProjectContextSpec(
                omnigent_project_name=pname,
                repository=pname,
                selected=True,
                chatgpt_gizmo_ids=(gid,),
            )
            for pname, gid, _ in project_specs
        ),
        include_bundled_attachments=True,
        upload_lossless_tree_artifact=True,
        archive_imported_sessions=True,
        block_on_probable_secrets=True,
    )
    return dest_dir, manifest


@dataclass
class _DisposableOmnigentHandle:
    proc: subprocess.Popen[str]
    base_url: str
    data_dir: Path
    db_path: Path
    artifacts_dir: Path

    def stop(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        if self.proc.stdout is not None:
            self.proc.stdout.close()


def start_disposable_omnigent_server(
    omnigent_bin: Path,
    work_dir: Path,
    *,
    enable_memory: bool = True,
) -> _DisposableOmnigentHandle:
    """Launch an isolated loopback Omnigent v0.24.0 server backed by SQLite in *work_dir*."""
    data_dir = work_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    artifacts_dir = data_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    db_path = data_dir / "chat.db"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(work_dir),
        "OMNIGENT_DATA_DIR": str(data_dir),
        "OMNIGENT_AUTH_ENABLED": "0",
        "OMNIGENT_TELEMETRY_ENABLED": "0",
    }
    if enable_memory:
        env["OMNIGENT_FEATURES"] = "memory"

    proc = subprocess.Popen(
        [
            str(omnigent_bin),
            "server",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--database-uri",
            f"sqlite:///{db_path}",
            "--artifact-location",
            str(artifacts_dir),
            "--no-open",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    healthy = False
    for _ in range(80):
        try:
            with urllib.request.urlopen(f"{base_url}/health", timeout=1) as resp:
                if resp.status == 200:
                    healthy = True
                    break
        except Exception:
            time.sleep(0.2)
    if not healthy:
        proc.terminate()
        out = proc.stdout.read() if proc.stdout else ""
        raise RuntimeError(f"Disposable Omnigent server failed to start:\n{out[:1000]}")
    return _DisposableOmnigentHandle(
        proc=proc,
        base_url=base_url,
        data_dir=data_dir,
        db_path=db_path,
        artifacts_dir=artifacts_dir,
    )


def run_comparative_scale_benchmark(
    corpus_sizes: tuple[int, ...] = (25, 100),
    *,
    include_live_omnigent: bool = True,
    omnigent_bin: Path | None = None,
) -> dict[str, Any]:
    """Run reproducible scale & retrieval benchmarks across native Omnigent, FTS5, and Hybrid RRF."""
    resolved_bin = omnigent_bin or discover_omnigent_binary()
    can_run_live = bool(include_live_omnigent and resolved_bin is not None)
    size_results: list[dict[str, Any]] = []

    for size in corpus_sizes:
        with tempfile.TemporaryDirectory(prefix=f"omni-bench-{size}-") as tmp:
            tmp_path = Path(tmp)
            corpus_dir, manifest = generate_synthetic_export_corpus(
                tmp_path / "corpus", num_conversations=size
            )
            inv = load_export_inventory(corpus_dir)
            total_messages = sum(len(c.all_nodes) for c in inv.conversations)

            # 1. Disposable SQLite FTS5 BM25 index benchmark
            fts_path = tmp_path / "index-fts.sqlite3"
            t0 = time.perf_counter()
            with SharedContextIndex(fts_path, embedder=None) as idx_fts:
                idx_fts.index_export_archive(corpus_dir, manifest=manifest)
                fts_build_s = time.perf_counter() - t0
                fts_stats = idx_fts.stats()
                fts_queries: list[dict[str, Any]] = []
                for q in BENCHMARK_QUERIES:
                    qt0 = time.perf_counter()
                    pkt = idx_fts.retrieve(
                        q["query"],
                        project=q.get("project"),
                        after=q.get("after"),
                        mode="fts",
                        max_tokens=1800,
                        top_k=5,
                    )
                    q_ms = (time.perf_counter() - qt0) * 1000.0
                    hit_convs = [h.conversation_id for h in pkt.hits]
                    matched = q["expected_conv_id"] in hit_convs
                    forbidden_absent = (
                        q.get("forbidden_conv_id") not in hit_convs
                        if q.get("forbidden_conv_id")
                        else True
                    )
                    fts_queries.append(
                        {
                            "query_id": q["id"],
                            "category": q["category"],
                            "latency_ms": round(q_ms, 3),
                            "matched_expected": matched and forbidden_absent,
                            "top1_expected": bool(hit_convs and hit_convs[0] == q["expected_conv_id"]),
                            "hit_count": len(pkt.hits),
                            "used_tokens": pkt.used_tokens,
                        }
                    )

            # 2. Disposable Hybrid Lexical+Semantic RRF index benchmark
            hyb_path = tmp_path / "index-hybrid.sqlite3"
            embedder = LocalHashedNgramEmbedder(dims=256)
            t0 = time.perf_counter()
            with SharedContextIndex(hyb_path, embedder=embedder) as idx_hyb:
                idx_hyb.index_export_archive(corpus_dir, manifest=manifest)
                hyb_build_s = time.perf_counter() - t0
                hyb_stats = idx_hyb.stats()
                hyb_queries: list[dict[str, Any]] = []
                for q in BENCHMARK_QUERIES:
                    qt0 = time.perf_counter()
                    pkt = idx_hyb.retrieve(
                        q["query"],
                        project=q.get("project"),
                        after=q.get("after"),
                        mode="hybrid",
                        max_tokens=1800,
                        top_k=5,
                    )
                    q_ms = (time.perf_counter() - qt0) * 1000.0
                    hit_convs = [h.conversation_id for h in pkt.hits]
                    matched = q["expected_conv_id"] in hit_convs
                    forbidden_absent = (
                        q.get("forbidden_conv_id") not in hit_convs
                        if q.get("forbidden_conv_id")
                        else True
                    )
                    hyb_queries.append(
                        {
                            "query_id": q["id"],
                            "category": q["category"],
                            "latency_ms": round(q_ms, 3),
                            "matched_expected": matched and forbidden_absent,
                            "top1_expected": bool(hit_convs and hit_convs[0] == q["expected_conv_id"]),
                            "hit_count": len(pkt.hits),
                            "used_tokens": pkt.used_tokens,
                        }
                    )

            # 3. Live isolated disposable Omnigent v0.24.0 server benchmark
            native_report: dict[str, Any] = {"ran_real_server": False}
            if can_run_live and resolved_bin is not None:
                handle = start_disposable_omnigent_server(
                    resolved_bin, tmp_path / "omnigent-live", enable_memory=True
                )
                try:
                    client = OmnigentClient(handle.base_url, allow_insecure_loopback=True)
                    ledger = ImportStateLedger(tmp_path / "bench-ledger.json")
                    plan = build_migration_plan(
                        inv, manifest, ledger=ledger, client=client, source_path=corpus_dir
                    )
                    t_imp = time.perf_counter()
                    res = execute_migration_plan(
                        source_path=corpus_dir,
                        inventory=inv,
                        manifest=manifest,
                        plan=plan,
                        client=client,
                        ledger=ledger,
                        apply=True,
                        confirm_import=True,
                    )
                    import_s = time.perf_counter() - t_imp
                    db_bytes = _dir_size_bytes(handle.db_path)
                    artifacts_bytes = _dir_size_bytes(handle.artifacts_dir)

                    native_queries: list[dict[str, Any]] = []
                    for q in BENCHMARK_QUERIES:
                        qt0 = time.perf_counter()
                        # Native GET /v1/sessions supports search_query, project, include_archived
                        # (NO date-range parameters, NO attachment content indexing).
                        sessions = client.list_sessions(
                            include_archived=True,
                            search_query=q["query"],
                            project=q.get("project"),
                        )
                        q_ms = (time.perf_counter() - qt0) * 1000.0
                        returned_ext_ids = [
                            (s.get("labels") or {}).get("omnigent.import.external_session_id")
                            for s in sessions
                        ]
                        matched = q["expected_conv_id"] in returned_ext_ids
                        forbidden_absent = (
                            q.get("forbidden_conv_id") not in returned_ext_ids
                            if q.get("forbidden_conv_id")
                            else True
                        )
                        native_queries.append(
                            {
                                "query_id": q["id"],
                                "category": q["category"],
                                "latency_ms": round(q_ms, 3),
                                "matched_expected": matched and forbidden_absent,
                                "hit_count": len(sessions),
                                "date_filter_supported": False if q.get("after") else True,
                            }
                        )

                    # Incremental sync into disposable retrieval index from the live server API
                    sync_path = tmp_path / "index-synced-from-server.sqlite3"
                    t_sync = time.perf_counter()
                    with SharedContextIndex(sync_path, embedder=None) as idx_sync:
                        sync_counts = idx_sync.index_from_omnigent_server(client)
                    sync_s = time.perf_counter() - t_sync

                    native_report = {
                        "ran_real_server": True,
                        "omnigent_binary": str(resolved_bin),
                        "imported_sessions": len(res["imported_sessions"]),
                        "failures": len(res["failures"]),
                        "import_seconds": round(import_s, 3),
                        "import_conversations_per_sec": round(
                            len(res["imported_sessions"]) / max(import_s, 0.001), 2
                        ),
                        "db_bytes": db_bytes,
                        "artifacts_bytes": artifacts_bytes,
                        "bytes_per_conversation": round((db_bytes + artifacts_bytes) / max(size, 1), 1),
                        "api_sync_seconds": round(sync_s, 3),
                        "api_sync_chunks": sync_counts["added_or_updated"],
                        "recall_rate": round(
                            sum(1 for r in native_queries if r["matched_expected"]) / len(native_queries),
                            4,
                        ),
                        "mean_query_ms": round(
                            sum(r["latency_ms"] for r in native_queries) / len(native_queries), 3
                        ),
                        "queries": native_queries,
                    }
                finally:
                    handle.stop()

            size_results.append(
                {
                    "corpus_conversations": size,
                    "corpus_messages": total_messages,
                    "native_omnigent": native_report,
                    "disposable_fts5": {
                        "build_seconds": round(fts_build_s, 3),
                        "index_size_bytes": fts_stats["index_size_bytes"],
                        "total_chunks": fts_stats["total_chunks"],
                        "recall_rate": round(
                            sum(1 for r in fts_queries if r["matched_expected"]) / len(fts_queries), 4
                        ),
                        "top1_accuracy": round(
                            sum(1 for r in fts_queries if r["top1_expected"]) / len(fts_queries), 4
                        ),
                        "mean_query_ms": round(
                            sum(r["latency_ms"] for r in fts_queries) / len(fts_queries), 3
                        ),
                        "queries": fts_queries,
                    },
                    "disposable_hybrid_rrf": {
                        "embedder_id": embedder.embedder_id,
                        "build_seconds": round(hyb_build_s, 3),
                        "index_size_bytes": hyb_stats["index_size_bytes"],
                        "total_chunks": hyb_stats["total_chunks"],
                        "recall_rate": round(
                            sum(1 for r in hyb_queries if r["matched_expected"]) / len(hyb_queries), 4
                        ),
                        "top1_accuracy": round(
                            sum(1 for r in hyb_queries if r["top1_expected"]) / len(hyb_queries), 4
                        ),
                        "mean_query_ms": round(
                            sum(r["latency_ms"] for r in hyb_queries) / len(hyb_queries), 3
                        ),
                        "queries": hyb_queries,
                    },
                }
            )

    return {
        "schema_version": BENCHMARK_SCHEMA_VERSION,
        "corpus_sizes": list(corpus_sizes),
        "live_omnigent_tested": can_run_live,
        "query_count": len(BENCHMARK_QUERIES),
        "results": size_results,
    }

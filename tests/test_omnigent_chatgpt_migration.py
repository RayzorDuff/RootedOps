"""Deterministic tests for selective ChatGPT -> Omnigent v0.24.0 migration."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from integrations.omnigent_migration.archive import ExportArchive, UnsafeArchiveError
from integrations.omnigent_migration.chatgpt import (
    MalformedExportError,
    dedup_key_for_conversation,
    load_export_inventory,
)
from integrations.omnigent_migration.client import (
    HttpResponse,
    OmnigentAPIError,
    OmnigentClient,
    resolve_bearer_token,
    validate_server_url,
)
from integrations.omnigent_migration.continuation import (
    ContinuationSpec,
    plan_or_create_continuation,
)
from integrations.omnigent_migration.manifests import (
    ManifestValidationError,
    build_starter_manifest,
    load_manifest,
)
from integrations.omnigent_migration.planner import (
    IMPORT_EXTERNAL_SESSION_ID_LABEL_KEY,
    IMPORT_SOURCE_LABEL_KEY,
    ImportSafetyError,
    ImportStateLedger,
    LABEL_MIGRATION_DEDUP_KEY,
    LABEL_MIGRATION_RECORD_KIND,
    build_migration_plan,
    build_omnigent_session_items,
    execute_migration_plan,
)
from integrations.omnigent_migration.review import remove_imports, write_review
from integrations.omnigent_migration.redaction import (
    PrivateFileError,
    RedactionRule,
    write_private_json,
)

FIXTURE_ROOT = ROOT / "tests/fixtures/omnigent_migration"
SYNTHETIC_EXPORT_DIR = FIXTURE_ROOT / "synthetic_export"
SYNTHETIC_MANIFEST_PATH = FIXTURE_ROOT / "synthetic_manifest.json"


class MockOmnigentV024Server:
    """In-memory mock enforcing Omnigent v0.24.0 wire contracts and validation rules."""

    def __init__(self, *, memory_enabled: bool = True, fail_on_session_create_n: int | None = None) -> None:
        self.memory_enabled = memory_enabled
        self.fail_on_session_create_n = fail_on_session_create_n
        self.session_create_attempts = 0
        self.requests: list[tuple[str, str]] = []
        self.mutating_requests: list[tuple[str, str]] = []
        self.agents: list[dict[str, object]] = [
            {"id": "ag_antigravity", "name": "antigravity-native-ui"},
            {"id": "ag_codex", "name": "codex-native-ui"},
            {"id": "ag_claude", "name": "claude-native-ui"},
            {"id": "ag_opencode", "name": "opencode-native-ui"},
            {"id": "ag_polly", "name": "polly"},
        ]
        self.hosts: list[dict[str, object]] = [
            {"host_id": "host_ai_dank_01", "name": "ai-dank", "status": "online"},
            {"host_id": "host_ai_edanks_02", "name": "ai-edanks", "status": "online"},
            {"host_id": "host_ai_rooted_03", "name": "ai-rooted", "status": "offline"},
        ]
        self.projects: dict[str, dict[str, object]] = {}
        self.sessions: dict[str, dict[str, object]] = {}
        self.session_files: dict[str, list[dict[str, object]]] = {}
        self.memories: dict[str, dict[str, object]] = {}
        self._proj_seq = 0
        self._sess_seq = 0

    def _json_resp(self, status: int, data: object) -> HttpResponse:
        return HttpResponse(
            status_code=status,
            body=json.dumps(data).encode("utf-8"),
            headers={"content-type": "application/json"},
        )

    def _validate_v024_item(self, item: dict[str, object]) -> None:
        item_type = item.get("type")
        if item_type != "message":
            raise AssertionError(f"Expected only non-executable message items, got {item_type!r}")
        data = item.get("data")
        if not isinstance(data, dict):
            raise AssertionError("Item data must be dict")
        role = data.get("role")
        if role not in ("user", "assistant"):
            raise AssertionError(f"Invalid role {role!r}")
        if role == "assistant" and not data.get("agent"):
            raise AssertionError("Omnigent v0.24.0 MessageData requires 'agent' on assistant messages")
        if role == "user" and data.get("phase") is not None:
            raise AssertionError("Omnigent v0.24.0 MessageData forbids 'phase' on user messages")
        content = data.get("content")
        if not isinstance(content, list) or not content:
            raise AssertionError("MessageData requires non-empty content list")
        for block in content:
            if not isinstance(block, dict) or block.get("type") == "framework_notice":
                raise AssertionError(f"Disallowed content block: {block!r}")

    def transport(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> HttpResponse:
        parsed = urlsplit(url)
        path = parsed.path
        query = parse_qs(parsed.query)
        self.requests.append((method, path))
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            self.mutating_requests.append((method, path))

        if path == "/health" and method == "GET":
            return self._json_resp(200, {"status": "ok"})

        if path == "/v1/agents" and method == "GET":
            return self._json_resp(200, {"object": "list", "data": self.agents})

        if path == "/v1/hosts" and method == "GET":
            return self._json_resp(200, {"object": "list", "data": self.hosts})

        if path == "/v1/projects" and method == "GET":
            return self._json_resp(200, {"object": "list", "data": list(self.projects.values())})

        if path == "/v1/projects" and method == "POST":
            payload = json.loads((body or b"{}").decode("utf-8"))
            name = str(payload["name"]).strip()
            for existing in self.projects.values():
                if existing["name"] == name:
                    return self._json_resp(409, {"error": {"message": "Project already exists"}})
            self._proj_seq += 1
            pid = f"proj_{self._proj_seq:04d}"
            proj = {
                "id": pid,
                "object": "project",
                "name": name,
                "config": payload.get("config") or {},
                "created_at": 1765000000,
                "updated_at": 1765000000,
            }
            self.projects[pid] = proj
            return self._json_resp(201, proj)

        if path == "/v1/sessions" and method == "GET":
            include_archived = (query.get("include_archived") or ["false"])[0] == "true"
            search_query = ((query.get("search_query") or [""])[0]).lower()
            project_filter = (query.get("project") or [None])[0]
            rows = []
            for sess in self.sessions.values():
                if not include_archived and sess.get("archived"):
                    continue
                if project_filter is not None:
                    pid = sess.get("project_id")
                    pname = self.projects.get(str(pid), {}).get("name") if pid else None
                    if pname != project_filter:
                        continue
                if search_query:
                    haystack = str(sess.get("title") or "").lower()
                    for it in sess.get("items") or []:
                        for block in (it.get("data") or {}).get("content") or []:
                            haystack += " " + str(block.get("text") or "").lower()
                    if search_query not in haystack:
                        continue
                rows.append({k: v for k, v in sess.items() if k != "items"})
            return self._json_resp(
                200,
                {
                    "object": "list",
                    "data": rows,
                    "has_more": False,
                    "last_id": rows[-1]["id"] if rows else None,
                },
            )

        if path == "/v1/sessions" and method == "POST":
            self.session_create_attempts += 1
            if (
                self.fail_on_session_create_n is not None
                and self.session_create_attempts == self.fail_on_session_create_n
            ):
                return self._json_resp(503, {"error": {"message": "Simulated mid-import outage"}})
            payload = json.loads((body or b"{}").decode("utf-8"))
            agent_ids = {a["id"] for a in self.agents}
            if payload.get("agent_id") not in agent_ids:
                return self._json_resp(404, {"error": {"message": "Agent not found"}})
            if payload.get("project_id") and payload["project_id"] not in self.projects:
                return self._json_resp(404, {"error": {"message": "Project not found"}})
            if payload.get("host_id") and not payload.get("workspace"):
                return self._json_resp(400, {"error": {"message": "workspace required for host_id"}})
            for item in payload.get("initial_items") or []:
                self._validate_v024_item(item)
            self._sess_seq += 1
            sid = f"conv_{self._sess_seq:04d}"
            sess = {
                "id": sid,
                "agent_id": payload["agent_id"],
                "project_id": payload.get("project_id"),
                "title": payload.get("title"),
                "labels": dict(payload.get("labels") or {}),
                "host_id": payload.get("host_id"),
                "runner_id": None,
                "workspace": payload.get("workspace"),
                "external_session_id": None,
                "archived": False,
                "status": "idle",
                "items": list(payload.get("initial_items") or []),
            }
            self.sessions[sid] = sess
            return self._json_resp(201, sess)

        if path.startswith("/v1/sessions/") and path.endswith("/resources/files") and method == "POST":
            sid = path.split("/")[3]
            if sid not in self.sessions:
                return self._json_resp(404, {"error": {"message": "Session not found"}})
            raw_text = (body or b"").decode("utf-8", errors="replace")
            filename = "uploaded.bin"
            for token in raw_text.split('filename="'):
                if '"' in token:
                    filename = token.split('"', 1)[0]
            rec = {"id": f"file_{len(self.session_files.get(sid, [])) + 1}", "filename": filename, "bytes": len(body or b""), "raw_body": raw_text}
            self.session_files.setdefault(sid, []).append(rec)
            return self._json_resp(201, rec)

        if path.startswith("/v1/sessions/") and path.count("/") == 3 and method == "DELETE":
            if self.sessions.pop(path.split("/")[3], None) is None:
                return self._json_resp(404, {"error": {"message": "Session not found"}})
            return self._json_resp(200, {"deleted": True})

        if path.startswith("/v1/sessions/") and path.count("/") == 3 and method == "PATCH":
            sid = path.split("/")[3]
            sess = self.sessions.get(sid)
            if not sess:
                return self._json_resp(404, {"error": {"message": "Session not found"}})
            payload = json.loads((body or b"{}").decode("utf-8"))
            if "archived" in payload:
                sess["archived"] = bool(payload["archived"])
            if "title" in payload:
                sess["title"] = payload["title"]
            if "labels" in payload and isinstance(payload["labels"], dict):
                sess["labels"].update(payload["labels"])
            return self._json_resp(200, sess)

        if path.startswith("/v1/sessions/") and path.endswith("/items") and method == "GET":
            sid = path.split("/")[3]
            sess = self.sessions.get(sid)
            if not sess:
                return self._json_resp(404, {"error": {"message": "Session not found"}})
            return self._json_resp(200, {"object": "list", "data": sess["items"]})

        if path.startswith("/v1/memory"):
            if not self.memory_enabled:
                return self._json_resp(404, {"error": {"message": "Memory is disabled"}})
            if path == "/v1/memory/entries" and method == "GET":
                prefix = (query.get("prefix") or [None])[0]
                entries = [
                    {**entry, "content": ""}
                    for mpath, entry in sorted(self.memories.items())
                    if not prefix or mpath.startswith(prefix)
                ]
                return self._json_resp(200, {"entries": entries, "next_page_token": None})
            if path == "/v1/memory/entry" and method == "GET":
                mpath = (query.get("path") or [""])[0]
                entry = self.memories.get(mpath)
                if not entry:
                    return self._json_resp(404, {"error": {"message": f"No memory at {mpath!r}"}})
                return self._json_resp(200, entry)
            if path == "/v1/memory/entry" and method == "PUT":
                payload = json.loads((body or b"{}").decode("utf-8"))
                entry = {
                    "path": payload["path"],
                    "content": payload["content"],
                    "description": payload.get("description"),
                    "created_at": 1765000000,
                    "updated_at": 1765000000,
                }
                self.memories[payload["path"]] = entry
                return self._json_resp(200, entry)

        return self._json_resp(404, {"error": {"message": f"Unhandled mock route {method} {path}"}})


def _make_zip_from_dir(src_dir: Path, zip_path: Path, *, prefix: str = "") -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(src_dir).as_posix()
                zf.write(file_path, arcname=f"{prefix}{rel}")
    return zip_path


class ChatGPTExportAndArchiveSafetyTests(unittest.TestCase):
    def test_split_conversation_files_branching_timestamps_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            zip_path = _make_zip_from_dir(SYNTHETIC_EXPORT_DIR, Path(td) / "export.zip", prefix="chatgpt-export/")
            before_bytes = zip_path.read_bytes()
            inventory = load_export_inventory(zip_path)
            # Original archive must remain completely unchanged.
            self.assertEqual(zip_path.read_bytes(), before_bytes)

        self.assertEqual(inventory.archive_format, "zip")
        self.assertEqual(
            inventory.conversation_files,
            ("chatgpt-export/conversations-000.json", "chatgpt-export/conversations-001.json"),
        )
        self.assertEqual(len(inventory.conversations), 5)
        self.assertTrue(inventory.has_user_custom_instructions)

        by_id = {c.conversation_id: c for c in inventory.conversations}
        branched = by_id["synth-conv-rootedops-001"]
        self.assertEqual(branched.dedup_key, dedup_key_for_conversation("synth-conv-rootedops-001"))
        self.assertEqual(branched.gizmo_id, "g-p-synth-rootedops-001")
        self.assertEqual(branched.project_kind, "chatgpt_project")
        self.assertEqual(branched.create_time_iso, "2025-11-01T12:26:40Z")
        self.assertEqual(branched.update_time_iso, "2025-11-01T13:26:40Z")
        self.assertEqual(branched.branch_points, 2)
        self.assertEqual(branched.total_leaf_paths, 3)

        # Active branch follows edited prompt -> active answer -> tool output -> final answer.
        self.assertEqual(
            [m.message_id for m in branched.active_messages],
            ["msg-u1-edited", "msg-a1-active", "msg-tool-1", "msg-a2-active"],
        )
        # Non-active branches (edited original prompt + superseded reply + regen 1) are preserved!
        self.assertEqual(
            {m.message_id for m in branched.alternate_branch_messages},
            {"msg-u1-orig", "msg-a1-orig", "msg-a1-regen-1"},
        )
        # Attachments distinguish bundled local files from expired external pointers.
        att_by_id = {a.file_id: a for a in branched.attachments}
        self.assertEqual(att_by_id["file-synth-001"].availability, "bundled_in_export")
        self.assertEqual(att_by_id["file-synth-expired-999"].availability, "external_pointer_only")

        archived = by_id["synth-conv-rootedops-002"]
        self.assertTrue(archived.is_archived)

        # Unsupported export metadata is explicitly reported, never fabricated.
        self.assertTrue(any("custom instructions" in note.lower() for note in inventory.unsupported_metadata))
        self.assertTrue(any("memory" in note.lower() for note in inventory.unsupported_metadata))

    def test_archive_rejects_traversal_absolute_symlinks_and_zip_bomb(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # Path traversal
            trav_zip = root / "traversal.zip"
            with zipfile.ZipFile(trav_zip, "w") as zf:
                zf.writestr("../escape.json", "[]")
            with self.assertRaisesRegex(UnsafeArchiveError, "Path traversal"):
                ExportArchive(trav_zip)

            # Absolute path
            abs_zip = root / "absolute.zip"
            with zipfile.ZipFile(abs_zip, "w") as zf:
                zf.writestr("/etc/passwd", "nope")
            with self.assertRaisesRegex(UnsafeArchiveError, "Absolute path"):
                ExportArchive(abs_zip)

            # Symlink inside ZIP
            sym_zip = root / "symlink.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                zi = zipfile.ZipInfo("conversations.json")
                zi.create_system = 3
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "/etc/hosts")
            with self.assertRaisesRegex(UnsafeArchiveError, "Symlink forbidden"):
                ExportArchive(sym_zip)

            # Compression ratio bomb
            bomb_zip = root / "bomb.zip"
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("conversations.json", b"A" * (3 * 1024 * 1024))
            with self.assertRaisesRegex(UnsafeArchiveError, "compression ratio"):
                ExportArchive(bomb_zip, max_compression_ratio=50.0)

            # Symlinked file in directory export
            dir_export = root / "dir_export"
            dir_export.mkdir()
            target_file = root / "outside.json"
            target_file.write_text("[]", encoding="utf-8")
            (dir_export / "conversations.json").symlink_to(target_file)
            with self.assertRaisesRegex(UnsafeArchiveError, "Symlinked file"):
                ExportArchive(dir_export)

            # Malformed ZIP
            bad_zip = root / "bad.zip"
            bad_zip.write_bytes(b"not a zip archive")
            with self.assertRaisesRegex(UnsafeArchiveError, "Malformed ZIP"):
                ExportArchive(bad_zip)

    def test_malformed_conversation_json_and_cycles_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # Invalid JSON
            d1 = root / "bad_json"
            d1.mkdir()
            (d1 / "conversations.json").write_text("{broken", encoding="utf-8")
            with self.assertRaisesRegex(MalformedExportError, "invalid JSON"):
                load_export_inventory(d1)

            # Missing conversation ID
            d2 = root / "missing_id"
            d2.mkdir()
            (d2 / "conversations.json").write_text(json.dumps([{"title": "no id", "mapping": {}}]), encoding="utf-8")
            with self.assertRaisesRegex(MalformedExportError, "missing 'id'"):
                load_export_inventory(d2)

            # Cyclic parent pointers
            d3 = root / "cycle"
            d3.mkdir()
            cyclic = [
                {
                    "id": "conv-cycle",
                    "current_node": "a",
                    "mapping": {
                        "a": {"id": "a", "parent": "b", "children": ["b"], "message": None},
                        "b": {"id": "b", "parent": "a", "children": ["a"], "message": None},
                    },
                }
            ]
            (d3 / "conversations.json").write_text(json.dumps(cyclic), encoding="utf-8")
            with self.assertRaisesRegex(MalformedExportError, "parent cycle"):
                load_export_inventory(d3)


class MigrationWorkflowAndOmnigentContractTests(unittest.TestCase):
    def test_default_deny_starter_manifest_and_private_permissions(self) -> None:
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        starter = build_starter_manifest(inventory)
        self.assertEqual(len(starter["projects"]), 1)
        self.assertFalse(starter["projects"][0]["selected"])
        self.assertEqual(starter["projects"][0]["chatgpt_gizmo_ids"], ["g-p-synth-rootedops-001"])

        with tempfile.TemporaryDirectory() as td:
            private_dir = Path(td) / "private_state"
            manifest_path = private_dir / "manifest.json"
            write_private_json(manifest_path, starter)
            self.assertEqual(stat.S_IMODE(private_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(manifest_path.stat().st_mode), 0o600)

            # Symlink target refused
            sym_path = private_dir / "link.json"
            sym_path.symlink_to(manifest_path)
            with self.assertRaisesRegex(PrivateFileError, "symlink"):
                write_private_json(sym_path, {})

    def test_dry_run_never_mutates_server_and_enforces_selection_exclusions_and_redaction(self) -> None:
        server = MockOmnigentV024Server(memory_enabled=True)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)

        with tempfile.TemporaryDirectory() as td:
            ledger = ImportStateLedger(Path(td) / "state.json")
            plan = build_migration_plan(inventory, manifest, ledger=ledger, client=client)

            # Zero mutating calls during planning.
            self.assertEqual(server.mutating_requests, [])

            summary = plan.to_dict()["summary"]
            self.assertEqual(summary["selected_projects"], 1)
            self.assertEqual(summary["projects_to_create"], 1)
            self.assertEqual(summary["conversations_to_import"], 2)
            self.assertEqual(summary["conversations_excluded"], 1)  # billing legal draft
            self.assertEqual(summary["conversations_unselected"], 2)  # personal + unselected MushroomProcess
            self.assertEqual(summary["memories_to_write"], 1)  # approved=true
            self.assertEqual(summary["memories_unapproved_skipped"], 1)  # approved=false

            # Calling execute without BOTH apply and confirm_import stays dry-run.
            res1 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan,
                client=client,
                ledger=ledger,
                apply=False,
                confirm_import=False,
            )
            res2 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=False,
            )
            self.assertFalse(res1["mutated_server"])
            self.assertFalse(res2["mutated_server"])
            self.assertEqual(server.mutating_requests, [])

    def test_live_import_idempotent_reimport_cross_machine_dedup_and_incremental(self) -> None:
        server = MockOmnigentV024Server(memory_enabled=True)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger_path = root / "private" / "state.json"
            staged_dir = root / "private" / "staged"
            ledger = ImportStateLedger(ledger_path)

            # 1. First import (RootedOps-Synthetic-Pilot only)
            plan1 = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
            res1 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan1,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
                staged_output_dir=staged_dir,
            )
            self.assertTrue(res1["mutated_server"])
            self.assertEqual(len(res1["created_projects"]), 1)
            self.assertEqual(len(res1["imported_sessions"]), 2)
            self.assertEqual(len(res1["written_memories"]), 1)
            self.assertEqual(res1["failures"], [])
            self.assertEqual(stat.S_IMODE(ledger_path.stat().st_mode), 0o600)

            # Verify historical records are archived, non-executable, redacted, and have artifacts!
            self.assertEqual(len(server.sessions), 2)
            for sid, sess in server.sessions.items():
                self.assertTrue(sess["archived"])
                self.assertIsNone(sess["host_id"])
                self.assertIsNone(sess["runner_id"])
                self.assertIsNone(sess["external_session_id"])
                self.assertEqual(sess["labels"][IMPORT_SOURCE_LABEL_KEY], "chatgpt")
                self.assertEqual(sess["labels"][LABEL_MIGRATION_RECORD_KIND], "historical_archive")
                self.assertIn(LABEL_MIGRATION_DEDUP_KEY, sess["labels"])
                for item in sess["items"]:
                    self.assertEqual(item["type"], "message")
                    text = item["data"]["content"][0]["text"]
                    self.assertNotIn("ops-redacted@example.invalid", text)
                # Lossless JSON archive artifact uploaded for every conversation.
                uploaded = [f["filename"] for f in server.session_files[sid]]
                self.assertTrue(any(name.startswith("chatgpt-archive-") and name.endswith(".json") for name in uploaded))

            # Bundled attachment uploaded for synth-conv-rootedops-001.
            conv1_sid = next(
                s["session_id"] for s in res1["imported_sessions"] if s["conversation_id"] == "synth-conv-rootedops-001"
            )
            conv1_files = [f["filename"] for f in server.session_files[conv1_sid]]
            self.assertIn("file-synth-001-architecture-note.txt", conv1_files)
            # Redaction applied cleanly to visible message text.
            conv1_texts = "\n".join(i["data"]["content"][0]["text"] for i in server.sessions[conv1_sid]["items"])
            self.assertIn("[REDACTED_EMAIL]", conv1_texts)
            self.assertIn("HISTORICAL ALTERNATE BRANCHES", conv1_texts)
            self.assertIn("non-executable, not replayed", conv1_texts)

            # Only the approved memory entry was written.
            self.assertEqual(list(server.memories.keys()), ["/projects/RootedOps/omnigent-oidc-routing"])

            # 2. Idempotent reimport on a BRAND-NEW empty ledger (simulating another host) -> 0 duplicates!
            fresh_ledger = ImportStateLedger(root / "other_host" / "state.json")
            plan2 = build_migration_plan(inventory, manifest, ledger=fresh_ledger, client=client)
            self.assertEqual(plan2.to_dict()["summary"]["projects_to_create"], 0)
            self.assertEqual(plan2.to_dict()["summary"]["projects_to_reuse"], 1)
            self.assertEqual(plan2.to_dict()["summary"]["conversations_to_import"], 0)
            self.assertEqual(plan2.to_dict()["summary"]["conversations_duplicate_skipped"], 2)
            self.assertEqual(plan2.to_dict()["summary"]["memories_to_write"], 0)
            self.assertEqual(plan2.to_dict()["summary"]["memories_duplicate_skipped"], 1)

            mut_before = len(server.mutating_requests)
            res2 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan2,
                client=client,
                ledger=fresh_ledger,
                apply=True,
                confirm_import=True,
            )
            self.assertEqual(len(server.mutating_requests), mut_before)
            self.assertEqual(len(res2["imported_sessions"]), 0)
            self.assertEqual(len(res2["skipped_duplicates"]), 2)

            # 3. Incremental migration: enable second project (MushroomProcess-Synthetic)
            raw_manifest = json.loads(SYNTHETIC_MANIFEST_PATH.read_text(encoding="utf-8"))
            raw_manifest["projects"][1]["selected"] = True
            inc_manifest_path = root / "private" / "manifest_inc.json"
            write_private_json(inc_manifest_path, raw_manifest)
            inc_manifest = load_manifest(inc_manifest_path, require_private_mode=True)

            plan3 = build_migration_plan(inventory, inc_manifest, ledger=ledger, client=client)
            self.assertEqual(plan3.to_dict()["summary"]["projects_to_create"], 1)
            self.assertEqual(plan3.to_dict()["summary"]["projects_to_reuse"], 1)
            self.assertEqual(plan3.to_dict()["summary"]["conversations_to_import"], 1)
            self.assertEqual(plan3.to_dict()["summary"]["conversations_duplicate_skipped"], 2)

            res3 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=inc_manifest,
                plan=plan3,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
            )
            self.assertEqual(len(res3["imported_sessions"]), 1)
            self.assertEqual(res3["imported_sessions"][0]["conversation_id"], "synth-conv-mushroom-001")
            self.assertEqual(len(server.projects), 2)
            self.assertEqual(len(server.sessions), 3)

            # 4. Search archived conversations on Omnigent
            hits = client.list_sessions(
                include_archived=True,
                search_query="host-gateway",
                project="RootedOps-Synthetic-Pilot",
            )
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["labels"][IMPORT_EXTERNAL_SESSION_ID_LABEL_KEY], "synth-conv-rootedops-002")

    def test_review_shows_what_would_be_sent_and_removal_is_not_undone_by_reimporting(self) -> None:
        server = MockOmnigentV024Server(memory_enabled=False)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = ImportStateLedger(root / "private" / "state.json")

            def plan() -> object:
                return build_migration_plan(inventory, manifest, ledger=ledger, client=client)

            review = write_review(plan(), manifest.redaction_rules, root / "review")
            self.assertEqual(server.mutating_requests, [])
            self.assertEqual(len(review["conversations"]), 2)
            for row in review["conversations"]:
                preview = root / "review" / row["file"]
                self.assertEqual(stat.S_IMODE(preview.stat().st_mode), 0o600)
                self.assertIn("NON-EXECUTABLE", preview.read_text(encoding="utf-8"))
            with self.assertRaisesRegex(ValueError, "empty"):
                write_review(plan(), manifest.redaction_rules, root / "review")

            def run() -> list:
                return execute_migration_plan(
                    source_path=SYNTHETIC_EXPORT_DIR, inventory=inventory, manifest=manifest, plan=plan(),
                    client=client, ledger=ledger, apply=True, confirm_import=True,
                    staged_output_dir=root / "private" / "staged",
                )["imported_sessions"]

            imported = run()
            server.sessions["conv_not_imported"] = {"id": "conv_not_imported", "labels": {}, "archived": False}
            target = imported[0]["conversation_id"]
            preview = remove_imports(client, ledger, conversation_ids=(target, "absent"))
            self.assertEqual((preview["mode"], len(preview["sessions"]), preview["not_found"]),
                             ("dry_run", 1, ["absent"]))
            self.assertEqual(len(server.sessions), 3)
            with self.assertRaises(ValueError):
                remove_imports(client, ledger, apply=True)
            # Removed from a machine with no record of the import: it still must not come back.
            ledger = ImportStateLedger(root / "private" / "other-machine.json")
            removed = remove_imports(client, ledger, conversation_ids=(target,), apply=True)
            self.assertEqual(removed["failures"], [])
            self.assertEqual(len(server.sessions), 2)
            self.assertIn("conv_not_imported", server.sessions)
            self.assertEqual(run(), [])
            self.assertEqual(len(server.sessions), 2)

    def test_changed_conversation_is_added_as_a_revision_and_older_exports_add_nothing(self) -> None:
        server = MockOmnigentV024Server(memory_enabled=False)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            newer = root / "newer_export"
            shutil.copytree(SYNTHETIC_EXPORT_DIR, newer)
            changed = False
            for part in sorted(newer.glob("conversations-*.json")):
                data = json.loads(part.read_text(encoding="utf-8"))
                for conv in data:
                    if (conv.get("conversation_id") or conv.get("id")) != "synth-conv-rootedops-002":
                        continue
                    for node in conv["mapping"].values():
                        parts = ((node.get("message") or {}).get("content") or {}).get("parts")
                        if parts and isinstance(parts[0], str) and not changed:
                            parts[0] += " Updated afterwards."
                            changed = True
                part.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(changed)

            def run(source: Path, ledger: ImportStateLedger) -> list:
                inventory = load_export_inventory(source)
                plan = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
                return execute_migration_plan(
                    source_path=source, inventory=inventory, manifest=manifest, plan=plan, client=client,
                    ledger=ledger, apply=True, confirm_import=True, staged_output_dir=root / "private" / "staged",
                )["imported_sessions"]

            ledger = ImportStateLedger(root / "private" / "state.json")
            self.assertEqual(len(run(SYNTHETIC_EXPORT_DIR, ledger)), 2)
            before = {sid: json.dumps(s["items"]) for sid, s in server.sessions.items()}

            revision = run(newer, ledger)
            self.assertEqual([r["conversation_id"] for r in revision], ["synth-conv-rootedops-002"])
            self.assertEqual(len(server.sessions), 3)
            for sid, items in before.items():
                self.assertEqual(json.dumps(server.sessions[sid]["items"]), items)
            added = server.sessions[revision[0]["session_id"]]
            self.assertIn(added["labels"]["rootedops.migration.revision_of"], before)
            self.assertIn("(revision ", added["title"])

            # Either export again, with this ledger or on a machine without it: nothing new.
            for source in (SYNTHETIC_EXPORT_DIR, newer):
                self.assertEqual(run(source, ledger), [])
                self.assertEqual(run(source, ImportStateLedger(root / f"fresh-{source.name}" / "state.json")), [])
            self.assertEqual(len(server.sessions), 3)

            # Deleted on the server: this ledger does not bring it back, changed or not.
            for sid in [s for s, value in server.sessions.items()
                        if value["labels"][IMPORT_EXTERNAL_SESSION_ID_LABEL_KEY] == "synth-conv-rootedops-002"]:
                del server.sessions[sid]
            for source in (SYNTHETIC_EXPORT_DIR, newer):
                self.assertEqual(run(source, ledger), [])
                summary = build_migration_plan(load_export_inventory(source), manifest, ledger=ledger,
                                               client=client).to_dict()["summary"]
                self.assertEqual(summary["conversations_deleted_on_server_skipped"], 1)
            self.assertEqual(len(server.sessions), 1)

    def test_interrupted_import_resumes_idempotently(self) -> None:
        # Simulate server returning HTTP 503 on the 2nd conversation creation.
        server = MockOmnigentV024Server(memory_enabled=False, fail_on_session_create_n=2)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ledger = ImportStateLedger(root / "state.json")
            staged_dir = root / "staged"

            plan1 = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
            # Memory disabled -> approved memory staged locally rather than crashing!
            self.assertFalse(plan1.memory_api_available)
            self.assertEqual(plan1.to_dict()["summary"]["memories_staged_locally"], 1)

            res1 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan1,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
                staged_output_dir=staged_dir,
            )
            self.assertEqual(len(res1["imported_sessions"]), 1)
            self.assertEqual(len(res1["failures"]), 1)
            self.assertEqual(len(res1["staged_memories"]), 1)
            staged_file = Path(res1["staged_memories"][0]["staged_file"])
            self.assertTrue(staged_file.is_file())
            self.assertEqual(stat.S_IMODE(staged_file.stat().st_mode), 0o600)

            # Retry after outage clears -> imports ONLY the remaining conversation!
            server.fail_on_session_create_n = None
            plan2 = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
            self.assertEqual(plan2.to_dict()["summary"]["conversations_to_import"], 1)
            self.assertEqual(plan2.to_dict()["summary"]["conversations_duplicate_skipped"], 1)

            res2 = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan2,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
            )
            self.assertEqual(len(res2["imported_sessions"]), 1)
            self.assertEqual(len(res2["failures"]), 0)
            self.assertEqual(len(server.sessions), 2)

    def test_probable_secret_blocks_live_import_until_redacted(self) -> None:
        # Build synthetic secret-like string dynamically to avoid committing token literals.
        fake_key = "sk-" + "proj-" + ("SyntheticTestKey1234567890")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            exp = root / "exp"
            exp.mkdir()
            conv = [
                {
                    "id": "synth-secret-conv",
                    "title": "Secret test",
                    "gizmo_id": "g-p-sec",
                    "gizmo_type": "snorlax",
                    "current_node": "n1",
                    "mapping": {
                        "n0": {"id": "n0", "parent": None, "children": ["n1"], "message": None},
                        "n1": {
                            "id": "n1",
                            "parent": "n0",
                            "children": [],
                            "message": {
                                "id": "m1",
                                "author": {"role": "user"},
                                "create_time": 1762500000.0,
                                "content": {"content_type": "text", "parts": [f"Key was {fake_key}"]},
                                "metadata": {},
                            },
                        },
                    },
                }
            ]
            (exp / "conversations.json").write_text(json.dumps(conv), encoding="utf-8")
            manifest_data = {
                "schema_version": "chatgpt-v1",
                "block_on_probable_secrets": True,
                "redaction_rules": [],
                "projects": [
                    {
                        "omnigent_project_name": "Secret-Test",
                        "selected": True,
                        "chatgpt_gizmo_ids": ["g-p-sec"],
                    }
                ],
            }
            mpath = root / "manifest.json"
            write_private_json(mpath, manifest_data)

            inventory = load_export_inventory(exp)
            manifest = load_manifest(mpath)
            server = MockOmnigentV024Server()
            client = OmnigentClient("https://omnigent.example.invalid", transport=server.transport)
            ledger = ImportStateLedger(root / "state.json")

            plan = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
            self.assertEqual(plan.blocked_count, 1)
            with self.assertRaisesRegex(ImportSafetyError, "probable secret"):
                execute_migration_plan(
                    source_path=exp,
                    inventory=inventory,
                    manifest=manifest,
                    plan=plan,
                    client=client,
                    ledger=ledger,
                    apply=True,
                    confirm_import=True,
                )
            self.assertEqual(server.mutating_requests, [])

            # Add local redaction rule -> clears block and redacts payload.
            manifest_data["redaction_rules"] = [
                {"name": "scrub_synthetic_key", "pattern": fake_key, "replacement": "[REDACTED_KEY]"}
            ]
            write_private_json(mpath, manifest_data)
            manifest2 = load_manifest(mpath)
            plan2 = build_migration_plan(inventory, manifest2, ledger=ledger, client=client)
            self.assertEqual(plan2.blocked_count, 0)
            items, lossless, counts, findings = build_omnigent_session_items(
                inventory.conversations[0],
                target_project_name="Secret-Test",
                redaction_rules=manifest2.redaction_rules,
            )
            self.assertEqual(counts["scrub_synthetic_key"], 1)
            self.assertEqual(findings, {})
            self.assertNotIn(fake_key, json.dumps(items))
            self.assertNotIn(fake_key, json.dumps(lossless))

    def test_cross_agent_continuation_separates_archive_from_executable_session(self) -> None:
        server = MockOmnigentV024Server(memory_enabled=True)
        client = OmnigentClient("https://omnigent.example.invalid", bearer_token="tok", transport=server.transport)
        inventory = load_export_inventory(SYNTHETIC_EXPORT_DIR)
        manifest = load_manifest(SYNTHETIC_MANIFEST_PATH)

        with tempfile.TemporaryDirectory() as td:
            ledger = ImportStateLedger(Path(td) / "state.json")
            plan = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
            imp = execute_migration_plan(
                source_path=SYNTHETIC_EXPORT_DIR,
                inventory=inventory,
                manifest=manifest,
                plan=plan,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
            )
            archived_sid = imp["imported_sessions"][0]["session_id"]

        for harness, host_name, expected_agent, expected_host in (
            ("antigravity", "ai-dank", "ag_antigravity", "host_ai_dank_01"),
            ("codex", "ai-edanks", "ag_codex", "host_ai_edanks_02"),
            ("claude", "ai-rooted", "ag_claude", "host_ai_rooted_03"),
            ("opencode", None, "ag_opencode", None),
        ):
            spec = ContinuationSpec(
                project_name="RootedOps-Synthetic-Pilot",
                target_harness=harness,
                objective=f"Verify current repo state using {harness}",
                workspace="/home/ai-dank/GitHub/RootedOps",
                source_session_ids=(archived_sid,),
                source_chatgpt_ids=("synth-conv-rootedops-001",),
                git_branch="feature/omnigent-chatgpt-import",
                git_commit="1705a1db8112",
                host_name=host_name,
                memory_paths=("/projects/RootedOps/omnigent-oidc-routing",),
            )
            # Dry-run first
            dry = plan_or_create_continuation(spec, client=client, apply=False, confirm_continuation=False)
            self.assertFalse(dry["mutated_server"])
            self.assertIn("does **not** transfer uncommitted files", dry["continuation_prompt"])
            self.assertIn("untrusted historical context", dry["continuation_prompt"])

            # Live creation
            created = plan_or_create_continuation(spec, client=client, apply=True, confirm_continuation=True)
            self.assertTrue(created["mutated_server"])
            new_sid = created["session_id"]
            self.assertNotEqual(new_sid, archived_sid)
            self.assertEqual(created["agent_id"], expected_agent)
            self.assertEqual(created["host_id"], expected_host)
            new_sess = server.sessions[new_sid]
            self.assertFalse(new_sess["archived"])
            self.assertEqual(new_sess["workspace"], "/home/ai-dank/GitHub/RootedOps")
            self.assertEqual(new_sess["labels"]["rootedops.continuation.source_session_ids"], archived_sid)
            self.assertEqual(new_sess["labels"]["rootedops.continuation.target_harness"], harness)
            # Original archived historical session remained completely untouched.
            self.assertTrue(server.sessions[archived_sid]["archived"])
            self.assertIsNone(server.sessions[archived_sid]["host_id"])

    def test_client_url_and_token_security_guards(self) -> None:
        self.assertEqual(validate_server_url("https://omnigent.dankmushrooms.net/"), "https://omnigent.dankmushrooms.net")
        self.assertEqual(validate_server_url("http://127.0.0.1:18080"), "http://127.0.0.1:18080")
        with self.assertRaisesRegex(ValueError, "Plaintext http://"):
            validate_server_url("http://omnigent.example.invalid")
        with self.assertRaisesRegex(ValueError, "embed credentials"):
            validate_server_url("https://user:pass@omnigent.example.invalid")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tok_file = root / "token"
            tok_file.write_text("demo-bearer-value\n", encoding="utf-8")
            tok_file.chmod(0o644)
            with self.assertRaisesRegex(PrivateFileError, "mode 0600"):
                resolve_bearer_token("https://omnigent.example.invalid", token_file=tok_file)
            tok_file.chmod(0o600)
            old_env = os.environ.pop("OMNIGENT_REMOTE_AUTH_TOKEN", None)
            try:
                self.assertEqual(
                    resolve_bearer_token("https://omnigent.example.invalid", token_file=tok_file),
                    "demo-bearer-value",
                )
                auth_json = root / "auth_tokens.json"
                write_private_json(
                    auth_json,
                    {
                        "https://omnigent.example.invalid": {
                            "token": "stored-oidc-jwt",
                            "expires_at": 9999999999,
                        }
                    },
                )
                self.assertEqual(
                    resolve_bearer_token("https://omnigent.example.invalid/", auth_tokens_path=auth_json),
                    "stored-oidc-jwt",
                )
            finally:
                if old_env is not None:
                    os.environ["OMNIGENT_REMOTE_AUTH_TOKEN"] = old_env

    def test_cli_end_to_end_dry_run_commands(self) -> None:
        cli_script = str(ROOT / "scripts/omnigent_chatgpt_migrate.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            inv_out = root / "priv" / "inventory.json"
            manifest_out = root / "priv" / "starter.json"
            plan_out = root / "priv" / "plan.json"

            r1 = subprocess.run(
                [sys.executable, cli_script, "inventory", str(SYNTHETIC_EXPORT_DIR), "--output", str(inv_out), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            inv_data = json.loads(r1.stdout)
            self.assertEqual(inv_data["conversation_count"], 5)
            self.assertEqual(stat.S_IMODE(inv_out.stat().st_mode), 0o600)

            subprocess.run(
                [sys.executable, cli_script, "init-manifest", str(SYNTHETIC_EXPORT_DIR), "--output", str(manifest_out)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(stat.S_IMODE(manifest_out.stat().st_mode), 0o600)

            r3 = subprocess.run(
                [
                    sys.executable,
                    cli_script,
                    "plan",
                    str(SYNTHETIC_EXPORT_DIR),
                    "--manifest",
                    str(SYNTHETIC_MANIFEST_PATH),
                    "--output",
                    str(plan_out),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            plan_data = json.loads(r3.stdout)
            self.assertTrue(plan_data["dry_run"])
            self.assertEqual(plan_data["summary"]["conversations_to_import"], 2)

            r4 = subprocess.run(
                [sys.executable, cli_script, "search", "--archive", str(SYNTHETIC_EXPORT_DIR), "--query", "host-gateway", "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            search_data = json.loads(r4.stdout)
            self.assertEqual(len(search_data["matches"]), 1)
            self.assertEqual(search_data["matches"][0]["conversation_id"], "synth-conv-rootedops-002")

            r5 = subprocess.run(
                [
                    sys.executable,
                    cli_script,
                    "continue",
                    "--project",
                    "RootedOps-Synthetic-Pilot",
                    "--harness",
                    "antigravity",
                    "--workspace",
                    "/home/ai-dank/GitHub/RootedOps",
                    "--source-session",
                    "conv_0001",
                    "--objective",
                    "Check backup invariants",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            cont_data = json.loads(r5.stdout)
            self.assertEqual(cont_data["mode"], "dry_run")
            self.assertFalse(cont_data["mutated_server"])

    def test_backup_and_restore_coverage_requires_no_new_server_storage(self) -> None:
        # Verify existing RootedOps backup & restore contracts already capture
        # PostgreSQL (conversations, projects, files, memories) and /data (/data/artifacts).
        backup_sh = (ROOT / "backup/backup-stack.sh").read_text(encoding="utf-8")
        restore_sh = (ROOT / "backup/restore-stack.sh").read_text(encoding="utf-8")
        recovery_py = (ROOT / "scripts/recovery_bundle.py").read_text(encoding="utf-8")
        self.assertIn("db/omnigent-postgres.sql.gz", backup_sh)
        self.assertIn("omnigent_data.tgz", recovery_py)
        self.assertIn("omnigent_data.tgz", restore_sh)
        self.assertIn("Refusing Omnigent restore over an existing container", restore_sh)
        self.assertIn("Omnigent database restored and stopped", restore_sh)

    def test_sanitized_completeness_report_extracts_citations_tools_gaps_without_leaking_text(self) -> None:
        import hashlib
        from integrations.omnigent_migration.chatgpt import build_sanitized_completeness_report

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            secret_title = "PRIVATE_TITLE_DO_NOT_LEAK_9981"
            secret_body = "SUPER_SECRET_BODY_PHRASE_4421"
            zip_path = tmp_path / "synthetic-rich.zip"
            convs = [
                {
                    "id": "conv-rich-001",
                    "title": secret_title,
                    "create_time": 1762000000.0,
                    "update_time": 1762007200.0,
                    "is_archived": True,
                    "is_starred": True,
                    "conversation_origin": "web",
                    "gizmo_id": "g-p-rich-proj-001",
                    "gizmo_type": "snorlax",
                    "default_model_slug": "gpt-5",
                    "current_node": "n-a2",
                    "mapping": {
                        "n-root": {"id": "n-root", "parent": None, "children": ["n-u1", "n-tomb"], "message": None},
                        "n-tomb": {"id": "n-tomb", "parent": "n-root", "children": [], "message": None},
                        "n-u1": {
                            "id": "n-u1",
                            "parent": "n-root",
                            "children": ["n-tool", "n-unsupported"],
                            "message": {
                                "id": "m-u1",
                                "author": {"role": "user"},
                                "create_time": 1762000100.0,
                                "content": {
                                    "content_type": "text",
                                    "parts": [f"{secret_body}\n```bash\necho hello\n```"],
                                },
                                "metadata": {
                                    "attachments": [
                                        {"id": "file-rich-1", "name": "private-notes-7731.txt", "mimeType": "text/plain", "size": 24},
                                        {"id": "file-expired-2", "name": "missing-shot.png", "mimeType": "image/png", "size": 500},
                                    ]
                                },
                            },
                        },
                        "n-tool": {
                            "id": "n-tool",
                            "parent": "n-u1",
                            "children": ["n-a2"],
                            "message": {
                                "id": "m-tool",
                                "author": {"role": "tool", "name": "python"},
                                "create_time": 1762000200.0,
                                "content": {"content_type": "execution_output", "text": "exit 0"},
                                "metadata": {},
                            },
                        },
                        "n-unsupported": {
                            "id": "n-unsupported",
                            "parent": "n-u1",
                            "children": [],
                            "message": {
                                "id": "m-unsup",
                                "author": {"role": "assistant"},
                                "create_time": 1762000210.0,
                                "content": {"content_type": "canvas_future_widget", "text": "widget"},
                                "metadata": {"is_visually_hidden_from_conversation": True},
                            },
                        },
                        "n-a2": {
                            "id": "n-a2",
                            "parent": "n-tool",
                            "children": [],
                            "message": {
                                "id": "m-a2",
                                "author": {"role": "assistant"},
                                "create_time": 1762000300.0,
                                "content": {"content_type": "text", "parts": ["Verified citation answer."]},
                                "metadata": {
                                    "model_slug": "gpt-5",
                                    "citations": [
                                        {
                                            "metadata": {
                                                "title": "PostgreSQL Docs",
                                                "url": "https://www.postgresql.org/docs/16/textsearch.html",
                                            }
                                        }
                                    ],
                                },
                            },
                        },
                    },
                }
            ]
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("conversations-000.json", json.dumps(convs))
                zf.writestr("file-rich-1-private-notes-7731.txt", "private attachment content")
                zf.writestr("user.json", json.dumps({"custom_instructions": "stay concise"}))

            before_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            report = build_sanitized_completeness_report(zip_path)
            after_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            self.assertEqual(before_sha, after_sha)

            serialized = json.dumps(report)
            self.assertTrue(report["sanitized"])
            self.assertFalse(report["contains_raw_titles_or_text"])
            self.assertNotIn(secret_title, serialized)
            self.assertNotIn(secret_body, serialized)
            self.assertNotIn("private-notes-7731.txt", serialized)
            self.assertNotIn("g-p-rich-proj-001", serialized)

            self.assertEqual(report["archive"]["archive_sha256"], before_sha)
            self.assertTrue(report["archive"]["has_user_custom_instructions"])
            self.assertEqual(report["conversations"]["total"], 1)
            self.assertEqual(report["conversations"]["starred"], 1)
            self.assertEqual(report["messages"]["code_block_count"], 2)
            self.assertEqual(report["messages"]["tool_interaction_count"], 1)
            self.assertEqual(report["messages"]["citation_count"], 1)
            self.assertEqual(report["messages"]["citation_distinct_domains"], 1)
            self.assertEqual(report["messages"]["hidden_messages"], 1)
            self.assertEqual(report["attachments"]["bundled_referenced"], 1)
            self.assertEqual(report["attachments"]["external_pointer_only"], 1)
            self.assertEqual(report["attachments"]["verified_member_checksum_count"], 1)
            self.assertEqual(report["gaps_and_unavailable"]["unsupported_content_types"], {"canvas_future_widget": 1})
            self.assertGreaterEqual(report["gaps_and_unavailable"]["unavailable_or_deleted_references"], 3)
            self.assertEqual(len(report["completeness_matrix"]), 12)

            # Verify CLI completeness-report subcommand works end-to-end.
            cli_script = str(ROOT / "scripts/omnigent_chatgpt_migrate.py")
            out_path = tmp_path / "completeness.json"
            proc = subprocess.run(
                [sys.executable, cli_script, "completeness-report", str(zip_path), "--output", str(out_path), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            cli_report = json.loads(proc.stdout)
            self.assertTrue(cli_report["sanitized"])
            self.assertEqual(stat.S_IMODE(out_path.stat().st_mode), 0o600)

    def test_date_range_selection_and_full_tree_plus_attachment_redaction_and_checksums(self) -> None:
        from integrations.omnigent_migration.manifests import MigrationManifest, ProjectContextSpec
        from integrations.omnigent_migration.redaction import RedactionRule

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            export_dir = tmp_path / "export"
            export_dir.mkdir()
            # Attachment containing a synthetic probable secret + redactable token
            att_text = "Deployment note with token sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234 and secret-phrase-77.\n"
            (export_dir / "file-att-001-notes.txt").write_text(att_text, encoding="utf-8")
            convs = [
                {
                    "id": "conv-old",
                    "title": "Older conversation outside date window",
                    "create_time": 1700000000.0,
                    "update_time": 1700001000.0,
                    "gizmo_id": "g-p-date-test",
                    "gizmo_type": "snorlax",
                    "current_node": "o-a",
                    "mapping": {
                        "o-r": {"id": "o-r", "parent": None, "children": ["o-a"], "message": None},
                        "o-a": {
                            "id": "o-a",
                            "parent": "o-r",
                            "children": [],
                            "message": {
                                "id": "mo-a",
                                "author": {"role": "user"},
                                "create_time": 1700000100.0,
                                "content": {"content_type": "text", "parts": ["Old message."]},
                                "metadata": {},
                            },
                        },
                    },
                },
                {
                    "id": "conv-in-range",
                    "title": "Secret-in-title secret-phrase-77",
                    "create_time": 1762000000.0,
                    "update_time": 1762005000.0,
                    "gizmo_id": "g-p-date-test",
                    "gizmo_type": "snorlax",
                    "current_node": "n-act",
                    "mapping": {
                        "n-r": {"id": "n-r", "parent": None, "children": ["n-act", "n-alt"], "message": None},
                        "n-act": {
                            "id": "n-act",
                            "parent": "n-r",
                            "children": [],
                            "message": {
                                "id": "m-act",
                                "author": {"role": "user"},
                                "create_time": 1762000100.0,
                                "content": {"content_type": "text", "parts": ["Active turn referencing attachment."]},
                                "metadata": {
                                    "attachments": [
                                        {"id": "file-att-001", "name": "file-att-001-notes.txt", "mimeType": "text/plain", "size": len(att_text)}
                                    ]
                                },
                            },
                        },
                        "n-alt": {
                            "id": "n-alt",
                            "parent": "n-r",
                            "children": [],
                            "message": {
                                "id": "m-alt",
                                "author": {"role": "assistant"},
                                "create_time": 1762000200.0,
                                "content": {"content_type": "text", "parts": ["Non-visible branch with secret-phrase-77."]},
                                "metadata": {"is_visually_hidden_from_conversation": True},
                            },
                        },
                    },
                },
            ]
            (export_dir / "conversations.json").write_text(json.dumps(convs), encoding="utf-8")

            inv = load_export_inventory(export_dir)
            base_manifest = MigrationManifest(
                schema_version="chatgpt-v1",
                projects=(
                    ProjectContextSpec(
                        omnigent_project_name="DateRangeProject",
                        selected=True,
                        chatgpt_gizmo_ids=("g-p-date-test",),
                        created_after="2025-01-01T00:00:00Z",
                    ),
                ),
                include_bundled_attachments=True,
                block_on_probable_secrets=True,
            )

            # Without redaction rule, conv-old is excluded by date range and conv-in-range is BLOCKED by attachment secret!
            plan_blocked = build_migration_plan(inv, base_manifest, source_path=export_dir)
            by_id = {c.conversation.conversation_id: c for c in plan_blocked.conversations}
            self.assertEqual(by_id["conv-old"].action, "skip_excluded")
            self.assertIn("created_after", by_id["conv-old"].reason)
            self.assertEqual(by_id["conv-in-range"].action, "blocked_secrets")
            self.assertTrue(any("attachment:" in k for k in by_id["conv-in-range"].secret_findings))

            # With redaction rules covering both the OpenAI key and secret-phrase-77, import succeeds with redacted attachment + checksums!
            redacted_manifest = MigrationManifest(
                schema_version="chatgpt-v1",
                projects=base_manifest.projects,
                redaction_rules=(
                    RedactionRule("openai_key", r"sk-proj-[A-Za-z0-9]+", "[REDACTED_KEY]"),
                    RedactionRule("phrase", r"secret-phrase-77", "[REDACTED_PHRASE]"),
                ),
                include_bundled_attachments=True,
                block_on_probable_secrets=True,
            )
            fake_server = MockOmnigentV024Server()
            client = OmnigentClient("http://127.0.0.1:18080", transport=fake_server.transport)
            ledger = ImportStateLedger(tmp_path / "ledger.json")
            plan_ok = build_migration_plan(inv, redacted_manifest, ledger=ledger, client=client, source_path=export_dir)
            self.assertEqual(plan_ok.blocked_count, 0)
            res = execute_migration_plan(
                source_path=export_dir,
                inventory=inv,
                manifest=redacted_manifest,
                plan=plan_ok,
                client=client,
                ledger=ledger,
                apply=True,
                confirm_import=True,
            )
            self.assertEqual(res["failures"], [])
            self.assertEqual(len(res["imported_sessions"]), 1)
            imp = res["imported_sessions"][0]
            self.assertEqual(len(imp["attachment_checksums"]), 1)
            chk = imp["attachment_checksums"][0]
            self.assertTrue(chk["redacted"])
            self.assertNotEqual(chk["source_sha256"], chk["uploaded_sha256"])

            # Verify uploaded session title, lossless JSON, AND uploaded text attachment contain ZERO secret text!
            sid = imp["session_id"]
            self.assertNotIn("secret-phrase-77", fake_server.sessions[sid]["title"])
            uploaded_map = {rec["filename"]: rec["raw_body"] for rec in fake_server.session_files[sid]}
            self.assertNotIn("sk-proj-", uploaded_map["file-att-001-notes.txt"])
            self.assertNotIn("secret-phrase-77", uploaded_map["file-att-001-notes.txt"])
            self.assertIn("[REDACTED_KEY]", uploaded_map["file-att-001-notes.txt"])
            lossless_name = [k for k in uploaded_map if k.startswith("chatgpt-archive-")][0]
            self.assertNotIn("secret-phrase-77", uploaded_map[lossless_name])


if __name__ == "__main__":
    unittest.main()

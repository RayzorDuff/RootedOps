"""Tests for the loopback-only web operator console, v0.24.0 limits, #216 drafts, and templates."""

from __future__ import annotations

import http.client
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from integrations.omnigent_migration.client import (
    MAX_LABEL_VALUE_LEN,
    MAX_MEMORY_PAGE_SIZE,
    MAX_SESSION_TITLE_CHARS,
    OmnigentAPIError,
    OmnigentClient,
)
from integrations.omnigent_migration.continuation import (
    ContinuationSpec,
    build_continuation_labels,
    build_issue_216_task_submission,
)
from integrations.omnigent_migration.manifests import (
    ManifestValidationError,
    MemoryEntrySpec,
    load_manifest,
)
from integrations.omnigent_migration.web import (
    create_migration_web_server,
    validate_loopback_host,
)

FIXTURE_EXPORT = REPO_ROOT / "tests" / "fixtures" / "omnigent_migration" / "synthetic_export"
FIXTURE_MANIFEST = REPO_ROOT / "tests" / "fixtures" / "omnigent_migration" / "synthetic_manifest.json"
PROJECTS_DIR = REPO_ROOT / "integrations" / "omnigent_migration" / "projects"
def _discover_omnigent_bin() -> Path | None:
    """Safely locate an installed Omnigent v0.24.0 binary without probing inaccessible homes."""
    candidates: list[Path] = []
    env_bin = os.environ.get("OMNIGENT_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(Path.home() / ".local" / "opt" / "omnigent-v0.24.0" / "bin" / "omnigent")
    which_bin = shutil.which("omnigent")
    if which_bin:
        candidates.append(Path(which_bin))
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
        except OSError:
            continue
    return None


OMNIGENT_BIN = _discover_omnigent_bin()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _extract_csrf(html: str) -> str:
    match = re.search(r'const CSRF = "([^"]+)";', html)
    if not match:
        raise AssertionError("CSRF token not found in index HTML")
    return match.group(1)


class V024ContractAndTemplateTests(unittest.TestCase):
    def test_memory_entry_enforces_v024_limits(self) -> None:
        with self.assertRaises(ManifestValidationError):
            MemoryEntrySpec(path="/projects/r/" + "a" * 520, description="d", content="c").validate()
        with self.assertRaises(ManifestValidationError):
            MemoryEntrySpec(path="/projects/r/ok", description="d" * 513, content="c").validate()
        with self.assertRaises(ManifestValidationError):
            MemoryEntrySpec(path="/projects/r/ok", description="d", content="x" * 16_001).validate()

    def test_continuation_labels_bounded_to_256(self) -> None:
        spec = ContinuationSpec(
            project_name="RootedOps",
            target_harness="antigravity",
            objective="Check bounds",
            workspace="/" + "a" * 400,
            source_session_ids=tuple(f"conv_{i:020d}" for i in range(20)),
            source_chatgpt_ids=tuple(f"cgpt_{i:020d}" for i in range(20)),
        )
        labels = build_continuation_labels(spec)
        for key, value in labels.items():
            self.assertLessEqual(len(key), 128)
            self.assertLessEqual(len(value), MAX_LABEL_VALUE_LEN)

    def test_issue_216_task_submission_contract(self) -> None:
        sha = "001e57ac6f2657122efe9b55604604cc99c8bd6d"
        spec = ContinuationSpec(
            project_name="RootedOps",
            target_harness="antigravity",
            objective="Verify #216 task handoff payload",
            workspace="/home/ai-rooted/workspaces/issue-208-migration",
            source_session_ids=("sess_abc123",),
            source_chatgpt_ids=("chatgpt-conv-001",),
            git_branch="feature/omnigent-chatgpt-import",
            git_commit=sha,
            memory_paths=("/projects/RootedOps/omnigent-oidc-routing",),
        )
        payload = build_issue_216_task_submission(
            spec,
            repository="RayzorDuff/RootedOps",
            issue=208,
            acceptance_criteria=("Dry-run passes", "No history replayed"),
            priority="normal",
        )
        self.assertEqual(payload["repository"], "RayzorDuff/RootedOps")
        self.assertEqual(payload["source_revision"], sha)
        self.assertEqual(payload["task_branch"], "feature/omnigent-chatgpt-import")
        self.assertEqual(payload["issue"], 208)
        self.assertEqual(payload["priority"], "normal")
        self.assertTrue(payload["provenance"]["untrusted_historical_inputs_reviewed"])
        self.assertEqual(payload["provenance"]["source_session_ids"], ["sess_abc123"])

        bad_spec = ContinuationSpec(
            project_name="RootedOps",
            target_harness="antigravity",
            objective="Short SHA must fail",
            workspace="/tmp/ws",
            source_session_ids=("sess_1",),
            git_branch="main",
            git_commit="deadbeef",
        )
        with self.assertRaises(ValueError):
            build_issue_216_task_submission(bad_spec, repository="RayzorDuff/RootedOps")

    def test_all_five_project_continuity_templates_valid_and_default_deny(self) -> None:
        expected = {
            "rootedops",
            "mushroomprocess",
            "orgworks",
            "signaturegate",
            "bookworks-infra",
        }
        found = {p.name for p in PROJECTS_DIR.iterdir() if p.is_dir()}
        self.assertTrue(expected.issubset(found))
        for slug in sorted(expected):
            pdir = PROJECTS_DIR / slug
            manifest = load_manifest(pdir / "manifest.template.json")
            self.assertEqual(len(manifest.projects), 1)
            proj = manifest.projects[0]
            self.assertFalse(proj.selected)
            self.assertEqual(proj.chatgpt_gizmo_ids, ())
            self.assertEqual(proj.conversation_ids, ())
            self.assertTrue((pdir / "instructions.md").is_file())
            self.assertTrue((pdir / "decisions.md").is_file())

    def test_memory_pagination_uses_v024_page_size_100(self) -> None:
        self.assertEqual(MAX_MEMORY_PAGE_SIZE, 100)
        self.assertEqual(MAX_SESSION_TITLE_CHARS, 200)


class WebOperatorConsoleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="omni-208-web-")
        self.tmp_path = Path(self._tmp.name)
        self.server = create_migration_web_server(
            host="127.0.0.1",
            port=0,
            state_dir=self.tmp_path / "state",
        )
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def test_non_loopback_bind_refused(self) -> None:
        for bad in ("0.0.0.0", "192.168.1.10", "example.com"):
            with self.assertRaises(ValueError):
                validate_loopback_host(bad)

    def test_security_headers_csrf_and_origin_enforcement(self) -> None:
        status, headers, raw = self._req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", headers.get("content-security-policy", ""))
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        csrf = _extract_csrf(raw.decode("utf-8"))

        # Missing CSRF rejected
        s_nocsrf, _, _ = self._req(
            "POST",
            "/api/load-path",
            body=json.dumps({"path": str(FIXTURE_EXPORT)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(s_nocsrf, 403)

        # Cross-origin rejected
        s_xorig, _, _ = self._req(
            "POST",
            "/api/load-path",
            body=json.dumps({"path": str(FIXTURE_EXPORT)}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Migration-CSRF": csrf,
                "Origin": "https://evil.example",
            },
        )
        self.assertEqual(s_xorig, 403)

    def test_end_to_end_seven_step_web_workflow_dry_run_and_upload(self) -> None:
        _, _, html_bytes = self._req("GET", "/")
        csrf = _extract_csrf(html_bytes.decode("utf-8"))
        hdr = {"Content-Type": "application/json", "X-Migration-CSRF": csrf}

        # Build an in-memory ZIP from synthetic_export fixture
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(FIXTURE_EXPORT.rglob("*")):
                if item.is_file():
                    zf.write(item, arcname=item.relative_to(FIXTURE_EXPORT).as_posix())
        zip_bytes = buf.getvalue()

        # Step 1+2: Upload ZIP & inspect inventory
        st, _, data = self._req(
            "POST",
            "/api/upload-export?filename=synthetic.zip",
            body=zip_bytes,
            headers={"Content-Type": "application/zip", "X-Migration-CSRF": csrf},
        )
        self.assertEqual(st, 200, data.decode("utf-8", errors="replace"))
        inv = json.loads(data)["inventory"]
        self.assertEqual(inv["conversation_count"], 5)

        # Step 3: Starter manifest is default-deny
        st, _, data = self._req("POST", "/api/manifest/starter", body=b"{}", headers=hdr)
        self.assertEqual(st, 200)
        starter = json.loads(data)["manifest"]
        self.assertTrue(all(not p["selected"] for p in starter["projects"]))

        # Step 4: Dry-run plan with reviewed synthetic manifest
        manifest_obj = json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))
        st, _, data = self._req("POST", "/api/plan", body=json.dumps({"manifest": manifest_obj}).encode(), headers=hdr)
        self.assertEqual(st, 200)
        plan = json.loads(data)["plan"]
        self.assertEqual(plan["summary"]["conversations_to_import"], 2)

        # Step 5: Import without confirm stays dry_run
        st, _, data = self._req(
            "POST",
            "/api/import",
            body=json.dumps({"manifest": manifest_obj, "apply": False, "confirm_import": False}).encode(),
            headers=hdr,
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(data)["mode"], "dry_run")

        # Step 6: Continuation preview + #216 task draft
        cont_body = {
            "project_name": "RootedOps-Synthetic-Pilot",
            "target_harness": "antigravity",
            "workspace": "/home/ai-rooted/workspaces/issue-208-migration",
            "source_session_ids": ["conv_synth_001"],
            "source_chatgpt_ids": ["synth-conv-rootedops-001"],
            "repository": "RayzorDuff/RootedOps",
            "git_branch": "feature/omnigent-chatgpt-import",
            "git_commit": "001e57ac6f2657122efe9b55604604cc99c8bd6d",
            "issue": 208,
            "objective": "Continue reviewed migration work",
            "apply": False,
            "confirm_continuation": False,
        }
        st, _, data = self._req("POST", "/api/continuation", body=json.dumps(cont_body).encode(), headers=hdr)
        self.assertEqual(st, 200)
        cont = json.loads(data)
        self.assertEqual(cont["mode"], "dry_run")
        self.assertIn("untrusted historical context", cont["continuation_prompt"])

        st, _, data = self._req("POST", "/api/issue-216-draft", body=json.dumps(cont_body).encode(), headers=hdr)
        self.assertEqual(st, 200)
        task_sub = json.loads(data)["task_submission"]
        self.assertEqual(task_sub["repository"], "RayzorDuff/RootedOps")
        self.assertEqual(task_sub["issue"], 208)


@unittest.skipUnless(OMNIGENT_BIN is not None, "Local Omnigent v0.24.0 binary not installed")
class LiveDisposableOmnigentAcceptanceTests(unittest.TestCase):
    """End-to-end synthetic acceptance against a real disposable SQLite Omnigent v0.24.0 server."""

    def test_live_acceptance_with_memory_enabled_and_web_console(self) -> None:
        from integrations.omnigent_migration.chatgpt import load_export_inventory
        from integrations.omnigent_migration.planner import (
            ImportStateLedger,
            build_migration_plan,
            execute_migration_plan,
        )

        with tempfile.TemporaryDirectory(prefix="omni-208-live-") as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir(mode=0o700)
            artifacts_dir = data_dir / "artifacts"
            artifacts_dir.mkdir(mode=0o700)
            port = _free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(tmp_path),
                "OMNIGENT_DATA_DIR": str(data_dir),
                "OMNIGENT_FEATURES": "memory",
                "OMNIGENT_AUTH_ENABLED": "0",
                "OMNIGENT_TELEMETRY_ENABLED": "0",
            }
            proc = subprocess.Popen(
                [
                    str(OMNIGENT_BIN),
                    "server",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--database-uri",
                    f"sqlite:///{data_dir / 'chat.db'}",
                    "--artifact-location",
                    str(artifacts_dir),
                    "--no-open",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                healthy = False
                for _ in range(60):
                    try:
                        with urllib.request.urlopen(f"{base_url}/health", timeout=1) as resp:
                            if resp.status == 200:
                                healthy = True
                                break
                    except Exception:
                        time.sleep(0.25)
                self.assertTrue(healthy, "Disposable Omnigent v0.24.0 server did not become healthy")

                client = OmnigentClient(base_url, allow_insecure_loopback=True)
                self.assertTrue(client.memory_enabled())

                # /v1/imports rejects chatgpt with HTTP 422
                with self.assertRaises(OmnigentAPIError) as ctx:
                    client._request_json(
                        "POST",
                        "/v1/imports",
                        payload={
                            "source": "chatgpt",
                            "external_session_id": "synth-reject",
                            "items": [
                                {
                                    "type": "message",
                                    "data": {"role": "user", "content": [{"type": "input_text", "text": "x"}]},
                                }
                            ],
                        },
                        expected_statuses=(200, 201),
                    )
                self.assertEqual(ctx.exception.status_code, 422)

                inventory = load_export_inventory(FIXTURE_EXPORT)
                manifest = load_manifest(FIXTURE_MANIFEST)
                ledger = ImportStateLedger(tmp_path / "state.json")
                plan = build_migration_plan(inventory, manifest, ledger=ledger, client=client)
                result = execute_migration_plan(
                    source_path=FIXTURE_EXPORT,
                    inventory=inventory,
                    manifest=manifest,
                    plan=plan,
                    client=client,
                    ledger=ledger,
                    apply=True,
                    confirm_import=True,
                    staged_output_dir=tmp_path / "staged",
                )
                self.assertEqual(result["failures"], [])
                self.assertEqual(len(result["imported_sessions"]), 2)
                self.assertEqual(len(result["written_memories"]), 1)

                # Bundled attachment must be uploaded ONCE (dedup fix verified!)
                first = result["imported_sessions"][0]
                self.assertEqual(
                    first["uploaded_files"].count("file-synth-001-architecture-note.txt"),
                    1,
                )

                # Verify archived non-executable items and zero unselected leakage
                detail = client.get_session(first["session_id"])
                self.assertTrue(detail.get("archived"))
                self.assertIsNone(detail.get("host_id"))
                self.assertIsNone(detail.get("runner_id"))
                items = client.list_session_items(first["session_id"])
                self.assertTrue({it.get("type") for it in items}.issubset({"message", "resource_event"}))
                self.assertEqual(len(client.list_sessions(include_archived=True, search_query="tomato")), 0)
                self.assertEqual(
                    len(
                        client.list_sessions(
                            include_archived=True,
                            search_query="host-gateway",
                            project="RootedOps-Synthetic-Pilot",
                        )
                    ),
                    1,
                )

                # Cross-machine reimport idempotency with fresh empty ledger
                plan2 = build_migration_plan(
                    inventory,
                    manifest,
                    ledger=ImportStateLedger(tmp_path / "fresh.json"),
                    client=client,
                )
                self.assertEqual(plan2.to_dict()["summary"]["conversations_to_import"], 0)
                self.assertEqual(plan2.to_dict()["summary"]["conversations_duplicate_skipped"], 2)
                self.assertEqual(plan2.to_dict()["summary"]["memories_to_write"], 0)
                self.assertEqual(plan2.to_dict()["summary"]["memories_duplicate_skipped"], 1)

                # Long title truncated safely to <= 200 chars accepted by real v0.24.0
                safe_long = ("[ChatGPT Archive] " + "T" * 240)[:MAX_SESSION_TITLE_CHARS]
                created_long = client.create_session(
                    agent_id=result["archive_agent_id"],
                    title=safe_long,
                    host_type="external",
                    host_id=None,
                )
                self.assertTrue(created_long.get("id"))

                # A changed conversation is planned as a new revision; the archived session is not overwritten
                inv_mod = load_export_inventory(FIXTURE_EXPORT)
                orig_conv = inv_mod.conversations[0]
                from dataclasses import replace as dc_replace
                changed_conv = dc_replace(orig_conv, content_hash="f" * 64)
                inv_changed = dc_replace(
                    inv_mod,
                    conversations=(changed_conv,) + inv_mod.conversations[1:],
                )
                plan_changed = build_migration_plan(
                    inv_changed, manifest, ledger=ledger, client=client
                )
                matched = [
                    c for c in plan_changed.conversations
                    if c.conversation.conversation_id == orig_conv.conversation_id
                ]
                self.assertEqual(len(matched), 1)
                self.assertEqual(matched[0].action, "import")
                self.assertTrue(matched[0].content_changed)
                self.assertTrue(matched[0].existing_session_id)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if proc.stdout is not None:
                    proc.stdout.close()


if __name__ == "__main__":
    unittest.main()

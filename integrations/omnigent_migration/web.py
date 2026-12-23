"""Local loopback-only web operator console for ChatGPT -> Omnigent migration.

Provides the smallest self-contained, zero-fork, Python-stdlib browser workflow
for the 7-step migration procedure without requiring repeated shell commands:

  1. Load an official ChatGPT export (local path or bounded private upload).
  2. Inventory conversations, project/gizmo groups, branches, and attachments.
  3. Search, review, and selectively include/exclude conversations and projects.
  4. Review sensitive-content exclusions, regex redaction rules, secret findings,
     project mapping, instructions, and approved durable memory entries.
  5. Execute dry-run plan and approved live historical import (with resume).
  6. Generate/edit a reviewed continuation summary and #216 task draft JSON.
  7. Preview and start a separate native Omnigent continuation session.

Security boundaries:
  - Binds strictly to loopback (127.0.0.1, localhost, or ::1).
  - Enforces Host/Origin checks and a per-process CSPRNG CSRF token on all POSTs.
  - Renders all untrusted ChatGPT export strings safely via DOM textContent.
  - Never persists bearer tokens and never auto-executes historical content.
  - Live Omnigent mutations require explicit apply + confirm flags.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import threading
from typing import Any
import urllib.parse
import uuid

from . import SCHEMA_VERSION
from .archive import UnsafeArchiveError
from .chatgpt import ExportInventory, load_export_inventory
from .client import OmnigentClient, resolve_bearer_token, validate_server_url
from .continuation import (
    ContinuationSpec,
    HARNESS_TO_BUILTIN_AGENT_NAME,
    build_issue_216_task_submission,
    plan_or_create_continuation,
)
from .manifests import (
    MemoryEntrySpec,
    MigrationManifest,
    ProjectContextSpec,
    build_starter_manifest,
)
from .planner import (
    ImportStateLedger,
    build_migration_plan,
    execute_migration_plan,
)
from .redaction import (
    RedactionRule,
    ensure_private_dir,
    write_private_bytes,
    write_private_json,
)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_JSON_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB
MAX_UPLOAD_ZIP_BYTES = 256 * 1024 * 1024  # 256 MiB


def validate_loopback_host(host: str) -> str:
    """Require the web operator console to bind strictly to a loopback address."""
    cleaned = host.strip().lower()
    if cleaned not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Migration web console refuses non-loopback bind host {host!r}; "
            "use 127.0.0.1, localhost, or ::1."
        )
    return cleaned


def _parse_manifest_dict(raw: dict[str, Any]) -> MigrationManifest:
    """Parse and validate a manifest JSON object submitted via the local web UI."""
    if not isinstance(raw, dict):
        raise ValueError("manifest must be a JSON object")
    raw_projects = raw.get("projects")
    if not isinstance(raw_projects, list):
        raise ValueError("manifest.projects must be a list")

    projects: list[ProjectContextSpec] = []
    seen_names: set[str] = set()
    for idx, entry in enumerate(raw_projects):
        if not isinstance(entry, dict):
            raise ValueError(f"manifest.projects[{idx}] must be an object")
        name = str(entry.get("omnigent_project_name") or "").strip()
        if not name:
            raise ValueError(f"manifest.projects[{idx}].omnigent_project_name is required")
        if name.lower() in seen_names:
            raise ValueError(f"Duplicate omnigent_project_name: {name!r}")
        seen_names.add(name.lower())

        raw_mems = entry.get("memory_entries") or []
        if not isinstance(raw_mems, list):
            raise ValueError(f"manifest.projects[{idx}].memory_entries must be a list")
        mems: list[MemoryEntrySpec] = []
        for mem in raw_mems:
            if not isinstance(mem, dict):
                raise ValueError("memory_entries items must be objects")
            spec = MemoryEntrySpec(
                path=str(mem.get("path") or "").strip(),
                description=str(mem.get("description") or "").strip(),
                content=str(mem.get("content") or ""),
                approved=bool(mem.get("approved") is True),
                provenance_conversation_ids=tuple(
                    str(x).strip()
                    for x in (mem.get("provenance_conversation_ids") or [])
                    if str(x).strip()
                ),
            )
            spec.validate()
            mems.append(spec)

        proj = ProjectContextSpec(
            omnigent_project_name=name,
            repository=str(entry.get("repository")).strip()
            if entry.get("repository")
            else None,
            selected=bool(entry.get("selected") is True),
            chatgpt_gizmo_ids=tuple(
                str(x).strip() for x in (entry.get("chatgpt_gizmo_ids") or []) if str(x).strip()
            ),
            conversation_ids=tuple(
                str(x).strip() for x in (entry.get("conversation_ids") or []) if str(x).strip()
            ),
            exclude_conversation_ids=tuple(
                str(x).strip()
                for x in (entry.get("exclude_conversation_ids") or [])
                if str(x).strip()
            ),
            project_instructions=str(entry.get("project_instructions"))
            if isinstance(entry.get("project_instructions"), str)
            else None,
            objectives=tuple(
                str(x).strip() for x in (entry.get("objectives") or []) if str(x).strip()
            ),
            architecture_decisions=tuple(
                str(x).strip()
                for x in (entry.get("architecture_decisions") or [])
                if str(x).strip()
            ),
            operational_conventions=tuple(
                str(x).strip()
                for x in (entry.get("operational_conventions") or [])
                if str(x).strip()
            ),
            repository_references=tuple(
                str(x).strip()
                for x in (entry.get("repository_references") or [])
                if str(x).strip()
            ),
            issue_references=tuple(
                str(x).strip() for x in (entry.get("issue_references") or []) if str(x).strip()
            ),
            local_reference_files=tuple(
                str(x).strip()
                for x in (entry.get("local_reference_files") or [])
                if str(x).strip()
            ),
            default_workspace=str(entry.get("default_workspace")).strip()
            if entry.get("default_workspace")
            else None,
            memory_entries=tuple(mems),
        )
        proj.validate()
        projects.append(proj)

    raw_rules = raw.get("redaction_rules") or []
    rules: list[RedactionRule] = []
    for r in raw_rules:
        if not isinstance(r, dict):
            raise ValueError("redaction_rules items must be objects")
        rules.append(
            RedactionRule(
                name=str(r.get("name") or "").strip(),
                pattern=str(r.get("pattern") or ""),
                replacement=str(r.get("replacement") or "[REDACTED]"),
            )
        )

    manifest = MigrationManifest(
        schema_version=str(raw.get("schema_version") or SCHEMA_VERSION),
        projects=tuple(projects),
        exclude_conversation_ids=tuple(
            str(x).strip() for x in (raw.get("exclude_conversation_ids") or []) if str(x).strip()
        ),
        exclude_gizmo_ids=tuple(
            str(x).strip() for x in (raw.get("exclude_gizmo_ids") or []) if str(x).strip()
        ),
        exclude_title_patterns=tuple(
            str(x).strip() for x in (raw.get("exclude_title_patterns") or []) if str(x).strip()
        ),
        redaction_rules=tuple(rules),
        include_bundled_attachments=bool(raw.get("include_bundled_attachments") is True),
        upload_lossless_tree_artifact=bool(raw.get("upload_lossless_tree_artifact", True)),
        archive_imported_sessions=bool(raw.get("archive_imported_sessions", True)),
        block_on_probable_secrets=bool(raw.get("block_on_probable_secrets", True)),
    )
    if manifest.schema_version != SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported manifest schema_version {manifest.schema_version!r} (expected {SCHEMA_VERSION!r})"
        )
    manifest.compiled_exclude_title_patterns()
    return manifest


@dataclass
class MigrationWebState:
    """Thread-safe local session state for the loopback operator console."""

    state_dir: Path
    default_server_url: str | None = None
    token_file: Path | None = None
    max_upload_bytes: int = MAX_UPLOAD_ZIP_BYTES
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    lock: threading.Lock = field(default_factory=threading.Lock)
    archive_path: Path | None = None
    inventory: ExportInventory | None = None
    last_import_result: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        ensure_private_dir(self.state_dir)
        if self.default_server_url:
            self.default_server_url = validate_server_url(self.default_server_url)

    @property
    def ledger_path(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def staged_dir(self) -> Path:
        return self.state_dir / "staged"

    def make_client(self, server_url: str | None) -> OmnigentClient | None:
        target = (server_url or self.default_server_url or "").strip()
        if not target:
            return None
        normalized = validate_server_url(target)
        token = resolve_bearer_token(normalized, token_file=self.token_file)
        return OmnigentClient(normalized, bearer_token=token)

    def load_archive_path(self, raw_path: str) -> ExportInventory:
        if not raw_path or "\x00" in raw_path:
            raise ValueError("Archive path is required")
        candidate = Path(raw_path).expanduser()
        if candidate.is_symlink():
            raise UnsafeArchiveError(f"Refusing symlinked archive path: {candidate}")
        inv = load_export_inventory(candidate)
        with self.lock:
            self.archive_path = candidate
            self.inventory = inv
        return inv

    def save_and_load_upload(self, filename: str, payload: bytes) -> ExportInventory:
        if not payload:
            raise ValueError("Uploaded archive is empty")
        if len(payload) > self.max_upload_bytes:
            raise ValueError(
                f"Upload exceeds configured limit ({len(payload)} > {self.max_upload_bytes} bytes)"
            )
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename or "export.zip").name)[:80]
        if not safe_name.lower().endswith(".zip"):
            safe_name = f"{safe_name}.zip"
        uploads_dir = ensure_private_dir(self.state_dir / "uploads")
        dest = uploads_dir / f"{uuid.uuid4().hex[:12]}-{safe_name}"
        write_private_bytes(dest, payload)
        try:
            inv = load_export_inventory(dest)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        with self.lock:
            self.archive_path = dest
            self.inventory = inv
        return inv

    def status_payload(self) -> dict[str, Any]:
        with self.lock:
            ledger_count = 0
            if self.ledger_path.exists():
                try:
                    ledger_count = len(ImportStateLedger(self.ledger_path).data.get("conversations") or {})
                except Exception:
                    ledger_count = 0
            return {
                "schema_version": SCHEMA_VERSION,
                "state_dir": str(self.state_dir),
                "default_server_url": self.default_server_url,
                "archive_loaded": self.inventory is not None,
                "archive_path": str(self.archive_path) if self.archive_path else None,
                "conversation_count": len(self.inventory.conversations) if self.inventory else 0,
                "project_group_count": len(self.inventory.projects) if self.inventory else 0,
                "ledger_imported_count": ledger_count,
                "harnesses": sorted(HARNESS_TO_BUILTIN_AGENT_NAME),
                "last_import_summary": (
                    {
                        "imported": len(self.last_import_result.get("imported_sessions") or []),
                        "skipped_duplicates": len(self.last_import_result.get("skipped_duplicates") or []),
                        "written_memories": len(self.last_import_result.get("written_memories") or []),
                        "staged_memories": len(self.last_import_result.get("staged_memories") or []),
                        "failures": len(self.last_import_result.get("failures") or []),
                    }
                    if self.last_import_result
                    else None
                ),
            }


def _render_index_html(csrf_token: str, default_server_url: str) -> bytes:
    """Return a single self-contained HTML page implementing the 7-step operator workflow."""
    safe_csrf = json.dumps(csrf_token)
    safe_server = json.dumps(default_server_url)
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RootedOps — ChatGPT to Omnigent Migration Console</title>
<style>
  :root {{
    color-scheme: light dark;
    --bg: #f6f7f9;
    --card: #ffffff;
    --border: #d5dbe3;
    --text: #1b2430;
    --muted: #526071;
    --accent: #0b5fff;
    --warn-bg: #fff8e6;
    --warn-border: #d99b00;
    --ok-bg: #eaf7ef;
    --ok-border: #2a8a4b;
    --err-bg: #fdeeee;
    --err-border: #c43131;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #11161d;
      --card: #1a222d;
      --border: #313d4f;
      --text: #e6ecf2;
      --muted: #98a6b8;
      --accent: #5b9dff;
      --warn-bg: #2f2814;
      --warn-border: #c79a26;
      --ok-bg: #152b1f;
      --ok-border: #3ca362;
      --err-bg: #321818;
      --err-border: #db5858;
    }}
  }}
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; background: var(--bg); color: var(--text); line-height: 1.45; }}
  header {{ padding: 1rem 1.5rem; border-bottom: 1px solid var(--border); background: var(--card); }}
  header h1 {{ margin: 0; font-size: 1.2rem; }}
  header p {{ margin: 0.25rem 0 0; color: var(--muted); font-size: 0.9rem; }}
  main {{ max-width: 1120px; margin: 1.25rem auto; padding: 0 1rem 3rem; display: grid; gap: 1rem; }}
  section {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 1rem 1.25rem; }}
  section h2 {{ margin: 0 0 0.6rem; font-size: 1.02rem; }}
  .banner {{ background: var(--warn-bg); border: 1px solid var(--warn-border); border-radius: 6px; padding: 0.65rem 0.85rem; font-size: 0.88rem; margin-bottom: 0.75rem; }}
  .status {{ border-radius: 6px; padding: 0.6rem 0.85rem; font-size: 0.88rem; margin-top: 0.65rem; white-space: pre-wrap; }}
  .status.ok {{ background: var(--ok-bg); border: 1px solid var(--ok-border); }}
  .status.err {{ background: var(--err-bg); border: 1px solid var(--err-border); }}
  .row {{ display: flex; flex-wrap: wrap; gap: 0.6rem; align-items: center; margin: 0.45rem 0; }}
  label {{ font-size: 0.88rem; color: var(--muted); }}
  input[type=text], input[type=url], select, textarea {{
    font: inherit; padding: 0.4rem 0.55rem; border: 1px solid var(--border); border-radius: 5px;
    background: var(--bg); color: var(--text);
  }}
  textarea {{ width: 100%; box-sizing: border-box; font-family: ui-monospace, SFMono-Regular, monospace; font-size: 0.82rem; }}
  button {{
    font: inherit; padding: 0.42rem 0.85rem; border-radius: 5px; border: 1px solid var(--accent);
    background: var(--accent); color: #fff; cursor: pointer;
  }}
  button.secondary {{ background: transparent; color: var(--accent); }}
  button:disabled {{ opacity: 0.5; cursor: not-allowed; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; margin-top: 0.5rem; }}
  th, td {{ border-bottom: 1px solid var(--border); padding: 0.4rem 0.5rem; text-align: left; vertical-align: top; }}
  pre {{ background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 0.65rem; overflow: auto; font-size: 0.8rem; max-height: 280px; }}
  .grid2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 0.65rem; }}
</style>
</head>
<body>
<header>
  <h1>RootedOps — ChatGPT to Omnigent Migration Console (Local Loopback)</h1>
  <p>Default-deny, non-executable historical import &bull; Zero server fork &bull; Runs locally on 127.0.0.1</p>
</header>
<main>
  <div class="banner">
    <strong>Trust boundary:</strong> All imported ChatGPT conversations are treated strictly as untrusted historical data —
    never as active authorization or executable commands. Live Omnigent mutations require explicit operator confirmation.
    Official exports omit Project instructions, sidebar files, and cross-chat Memory; supply reviewed entries explicitly below.
  </div>

  <section id="step1">
    <h2>1. Load Official ChatGPT Export</h2>
    <div class="row">
      <label for="archivePath">Local path (.zip or unpacked dir):</label>
      <input id="archivePath" type="text" style="flex:1;min-width:260px" placeholder="/path/to/chatgpt-export.zip">
      <button id="btnLoadPath">Load Path</button>
    </div>
    <div class="row">
      <label for="uploadZip">Or upload private .zip copy:</label>
      <input id="uploadZip" type="file" accept=".zip">
      <button id="btnUploadZip" class="secondary">Upload &amp; Inspect</button>
    </div>
    <div class="row">
      <label for="serverUrl">Omnigent server URL (optional for local review):</label>
      <input id="serverUrl" type="url" style="flex:1;min-width:260px" placeholder="https://omnigent.dankmushrooms.net">
    </div>
    <div id="step1Status" class="status" hidden></div>
  </section>

  <section id="step2">
    <h2>2. Inventory Summary &amp; Project Groups</h2>
    <div id="invSummary">No archive loaded yet.</div>
    <table id="projectTable" hidden>
      <thead><tr><th>Kind</th><th>gizmo_id</th><th>Count</th><th>Archived</th><th>Samples</th></tr></thead>
      <tbody></tbody>
    </table>
    <ul id="unsupportedList" style="font-size:0.84rem;color:var(--muted);margin-bottom:0"></ul>
  </section>

  <section id="step3">
    <h2>3. Review &amp; Select Conversations</h2>
    <div class="row">
      <label for="convFilter">Filter:</label>
      <input id="convFilter" type="text" placeholder="Search title, ID, or gizmo_id" style="min-width:240px">
      <label for="targetProjectInput">Target Omnigent project:</label>
      <input id="targetProjectInput" type="text" value="RootedOps" placeholder="RootedOps">
      <button id="btnBuildManifest" class="secondary">Build Selection Manifest</button>
    </div>
    <table id="convTable" hidden>
      <thead><tr><th>Select</th><th>Title</th><th>ID</th><th>Project/gizmo</th><th>Msgs (alt)</th><th>Created</th><th>Archived</th></tr></thead>
      <tbody></tbody>
    </table>
  </section>

  <section id="step4">
    <h2>4. Sensitive Exclusions, Redaction, Project Mapping &amp; Dry-Run Plan</h2>
    <div class="row">
      <label for="exclPatterns">Exclude title regexes (comma-separated):</label>
      <input id="exclPatterns" type="text" style="flex:1;min-width:220px" placeholder="(?i)private|personal|tax">
    </div>
    <div class="row">
      <label><input id="includeBundled" type="checkbox"> Include bundled export attachments</label>
      <label><input id="checkServer" type="checkbox"> Check target Omnigent server for duplicates &amp; /v1/memory</label>
      <button id="btnPlan">Preview Dry-Run Plan</button>
    </div>
    <label for="manifestJson">Reviewed Migration Manifest JSON (edit instructions, redaction_rules, memory_entries approved=true):</label>
    <textarea id="manifestJson" rows="12" placeholder="Load an archive and click Build Selection Manifest"></textarea>
    <pre id="planOutput" hidden></pre>
    <div id="step4Status" class="status" hidden></div>
  </section>

  <section id="step5">
    <h2>5. Import Selected Historical Conversations</h2>
    <div class="row">
      <label><input id="confirmImport" type="checkbox"> I reviewed exclusions, redaction, project mapping, and confirm non-executable historical import.</label>
      <button id="btnImport">Apply Approved Import</button>
    </div>
    <pre id="importOutput" hidden></pre>
    <div id="step5Status" class="status" hidden></div>
  </section>

  <section id="step6">
    <h2>6. Reviewed Continuation Summary &amp; #216 Task Draft</h2>
    <div class="grid2">
      <div><label>Project name</label><br><input id="contProject" type="text" value="RootedOps" style="width:100%"></div>
      <div><label>Target harness</label><br><select id="contHarness" style="width:100%"></select></div>
      <div><label>Host name (optional)</label><br><input id="contHostName" type="text" placeholder="ai-dank" style="width:100%"></div>
      <div><label>Workspace (absolute path)</label><br><input id="contWorkspace" type="text" placeholder="/home/ai-dank/GitHub/RootedOps" style="width:100%"></div>
      <div><label>Source archived session ID(s) (comma-sep)</label><br><input id="contSourceSessions" type="text" style="width:100%"></div>
      <div><label>Source ChatGPT ID(s) (comma-sep)</label><br><input id="contSourceChatgpt" type="text" style="width:100%"></div>
      <div><label>Repository (OWNER/NAME for #216)</label><br><input id="contRepo" type="text" placeholder="RayzorDuff/RootedOps" style="width:100%"></div>
      <div><label>Git branch</label><br><input id="contBranch" type="text" placeholder="main" style="width:100%"></div>
      <div><label>Git commit SHA (40 hex for #216 repo tasks)</label><br><input id="contCommit" type="text" style="width:100%"></div>
      <div><label>GitHub issue # (optional)</label><br><input id="contIssue" type="text" style="width:100%"></div>
    </div>
    <div style="margin-top:0.5rem">
      <label for="contObjective">Reviewed current objective</label>
      <textarea id="contObjective" rows="3" placeholder="Verify current repository state and continue reviewed work..."></textarea>
    </div>
    <div style="margin-top:0.5rem">
      <label for="contSummary">Reviewed project context summary (optional)</label>
      <textarea id="contSummary" rows="3"></textarea>
    </div>
    <div class="row">
      <button id="btnPreviewCont" class="secondary">Preview Continuation Prompt</button>
      <button id="btnDraft216" class="secondary">Generate #216 Task Submission JSON</button>
    </div>
    <pre id="contPreview" hidden></pre>
  </section>

  <section id="step7">
    <h2>7. Start New Native Omnigent Development Session</h2>
    <div class="row">
      <label><input id="confirmCont" type="checkbox"> I confirm creating a new executable native session separate from archived ChatGPT history.</label>
      <button id="btnCreateCont">Create Native Continuation Session</button>
    </div>
    <pre id="contResult" hidden></pre>
    <div id="step7Status" class="status" hidden></div>
  </section>
</main>
<script>
(() => {{
  const CSRF = {safe_csrf};
  const DEFAULT_SERVER = {safe_server};
  const state = {{ inventory: null, selected: new Set(), importedSessions: [] }};

  const $ = (id) => document.getElementById(id);
  if (DEFAULT_SERVER) $("serverUrl").value = DEFAULT_SERVER;

  function showStatus(elId, msg, isErr) {{
    const el = $(elId);
    el.hidden = false;
    el.textContent = msg;
    el.className = "status " + (isErr ? "err" : "ok");
  }}

  async function postJson(url, body) {{
    const resp = await fetch(url, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json", "X-Migration-CSRF": CSRF }},
      body: JSON.stringify(body),
    }});
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
    return data;
  }}

  function td(text) {{
    const cell = document.createElement("td");
    cell.textContent = text == null ? "" : String(text);
    return cell;
  }}

  function renderInventory(inv) {{
    state.inventory = inv;
    state.selected.clear();
    $("invSummary").textContent =
      `Loaded ${{inv.conversation_count}} conversation(s) (${{inv.archived_conversation_count}} archived, ${{inv.branched_conversation_count}} branched), ` +
      `${{inv.project_group_count}} project/gizmo group(s), ${{inv.bundled_attachment_file_count}} bundled attachment file(s).`;

    const ptBody = $("projectTable").querySelector("tbody");
    ptBody.textContent = "";
    for (const p of inv.projects || []) {{
      const tr = document.createElement("tr");
      tr.append(
        td(p.project_kind),
        td(p.gizmo_id || "(unassigned)"),
        td(p.conversation_count),
        td(p.archived_count),
        td((p.sample_titles || []).join("; "))
      );
      ptBody.append(tr);
    }}
    $("projectTable").hidden = !(inv.projects || []).length;

    const uList = $("unsupportedList");
    uList.textContent = "";
    for (const item of inv.unsupported_metadata || []) {{
      const li = document.createElement("li");
      li.textContent = item;
      uList.append(li);
    }}
    renderConversations();
  }}

  function renderConversations() {{
    if (!state.inventory) return;
    const q = $("convFilter").value.trim().toLowerCase();
    const tbody = $("convTable").querySelector("tbody");
    tbody.textContent = "";
    for (const c of state.inventory.conversations || []) {{
      const hay = `${{c.title}} ${{c.conversation_id}} ${{c.gizmo_id || ""}}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      const tr = document.createElement("tr");
      const cbCell = document.createElement("td");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = state.selected.has(c.conversation_id);
      cb.addEventListener("change", () => {{
        if (cb.checked) state.selected.add(c.conversation_id);
        else state.selected.delete(c.conversation_id);
      }});
      cbCell.append(cb);
      tr.append(
        cbCell,
        td(c.title),
        td(c.conversation_id),
        td(c.gizmo_id || "(unassigned)"),
        td(`${{c.active_message_count}} (${{c.alternate_branch_message_count}})`),
        td(c.create_time_iso || "unknown"),
        td(c.is_archived ? "yes" : "no")
      );
      tbody.append(tr);
    }}
    $("convTable").hidden = false;
  }}

  function buildManifestFromSelection() {{
    const targetName = $("targetProjectInput").value.trim() || "RootedOps";
    const excl = $("exclPatterns").value.split(",").map((s) => s.trim()).filter(Boolean);
    const ids = Array.from(state.selected);
    const manifest = {{
      schema_version: "chatgpt-v1",
      exclude_conversation_ids: [],
      exclude_gizmo_ids: [],
      exclude_title_patterns: excl,
      redaction_rules: [],
      include_bundled_attachments: $("includeBundled").checked,
      upload_lossless_tree_artifact: true,
      archive_imported_sessions: true,
      block_on_probable_secrets: true,
      projects: [
        {{
          omnigent_project_name: targetName,
          repository: null,
          selected: ids.length > 0,
          chatgpt_gizmo_ids: [],
          conversation_ids: ids,
          exclude_conversation_ids: [],
          project_instructions: null,
          local_reference_files: [],
          default_workspace: null,
          memory_entries: [],
        }}
      ],
    }};
    $("manifestJson").value = JSON.stringify(manifest, null, 2);
    $("contProject").value = targetName;
    return manifest;
  }}

  function readContinuationPayload(apply, confirm) {{
    const issueRaw = $("contIssue").value.trim();
    return {{
      project_name: $("contProject").value.trim(),
      target_harness: $("contHarness").value,
      host_name: $("contHostName").value.trim() || null,
      workspace: $("contWorkspace").value.trim(),
      source_session_ids: $("contSourceSessions").value.split(",").map((s) => s.trim()).filter(Boolean),
      source_chatgpt_ids: $("contSourceChatgpt").value.split(",").map((s) => s.trim()).filter(Boolean),
      repository: $("contRepo").value.trim() || null,
      git_branch: $("contBranch").value.trim() || null,
      git_commit: $("contCommit").value.trim() || null,
      issue: issueRaw ? Number(issueRaw) : null,
      objective: $("contObjective").value.trim(),
      project_context_summary: $("contSummary").value.trim() || null,
      server_url: $("serverUrl").value.trim() || null,
      apply: Boolean(apply),
      confirm_continuation: Boolean(confirm),
    }};
  }}

  $("convFilter").addEventListener("input", renderConversations);
  $("btnBuildManifest").addEventListener("click", () => buildManifestFromSelection());

  $("btnLoadPath").addEventListener("click", async () => {{
    try {{
      const data = await postJson("/api/load-path", {{ path: $("archivePath").value.trim() }});
      renderInventory(data.inventory);
      showStatus("step1Status", `Loaded local export: ${{data.archive_path}}`, false);
    }} catch (err) {{
      showStatus("step1Status", err.message, true);
    }}
  }});

  $("btnUploadZip").addEventListener("click", async () => {{
    const file = $("uploadZip").files[0];
    if (!file) return showStatus("step1Status", "Select a .zip file first.", true);
    try {{
      const resp = await fetch("/api/upload-export?filename=" + encodeURIComponent(file.name), {{
        method: "POST",
        headers: {{ "Content-Type": "application/zip", "X-Migration-CSRF": CSRF }},
        body: file,
      }});
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
      renderInventory(data.inventory);
      showStatus("step1Status", `Uploaded & inspected private copy: ${{data.archive_path}}`, false);
    }} catch (err) {{
      showStatus("step1Status", err.message, true);
    }}
  }});

  $("btnPlan").addEventListener("click", async () => {{
    try {{
      const raw = $("manifestJson").value.trim()
        ? JSON.parse($("manifestJson").value)
        : buildManifestFromSelection();
      const data = await postJson("/api/plan", {{
        manifest: raw,
        server_url: $("checkServer").checked ? ($("serverUrl").value.trim() || null) : null,
      }});
      $("planOutput").hidden = false;
      $("planOutput").textContent = JSON.stringify(data.plan, null, 2);
      showStatus("step4Status", "Dry-run plan complete (no server mutations).", false);
    }} catch (err) {{
      showStatus("step4Status", err.message, true);
    }}
  }});

  $("btnImport").addEventListener("click", async () => {{
    try {{
      const manifest = JSON.parse($("manifestJson").value);
      const data = await postJson("/api/import", {{
        manifest,
        server_url: $("serverUrl").value.trim() || null,
        apply: $("confirmImport").checked,
        confirm_import: $("confirmImport").checked,
      }});
      $("importOutput").hidden = false;
      $("importOutput").textContent = JSON.stringify(data, null, 2);
      if (data.mode === "dry_run") {{
        showStatus("step5Status", "Dry-run only: check the confirmation box to execute live import.", false);
      }} else {{
        const sids = (data.imported_sessions || []).map((x) => x.session_id).filter(Boolean);
        const cids = (data.imported_sessions || []).map((x) => x.conversation_id).filter(Boolean);
        if (sids.length) $("contSourceSessions").value = sids.join(",");
        if (cids.length) $("contSourceChatgpt").value = cids.join(",");
        showStatus("step5Status", `Imported ${{sids.length}} session(s), skipped ${{(data.skipped_duplicates || []).length}} duplicate(s).`, (data.failures || []).length > 0);
      }}
    }} catch (err) {{
      showStatus("step5Status", err.message, true);
    }}
  }});

  $("btnPreviewCont").addEventListener("click", async () => {{
    try {{
      const data = await postJson("/api/continuation", readContinuationPayload(false, false));
      $("contPreview").hidden = false;
      $("contPreview").textContent = data.continuation_prompt || JSON.stringify(data, null, 2);
    }} catch (err) {{
      showStatus("step7Status", err.message, true);
    }}
  }});

  $("btnDraft216").addEventListener("click", async () => {{
    try {{
      const data = await postJson("/api/issue-216-draft", readContinuationPayload(false, false));
      $("contPreview").hidden = false;
      $("contPreview").textContent = JSON.stringify(data.task_submission, null, 2);
    }} catch (err) {{
      showStatus("step7Status", err.message, true);
    }}
  }});

  $("btnCreateCont").addEventListener("click", async () => {{
    try {{
      const confirmed = $("confirmCont").checked;
      const data = await postJson("/api/continuation", readContinuationPayload(confirmed, confirmed));
      $("contResult").hidden = false;
      $("contResult").textContent = JSON.stringify(data, null, 2);
      showStatus("step7Status", data.mode === "dry_run" ? "Dry-run only (confirm checkbox not checked)." : `Created continuation session ${{data.session_id}}`, false);
    }} catch (err) {{
      showStatus("step7Status", err.message, true);
    }}
  }});

  fetch("/api/status").then((r) => r.json()).then((st) => {{
    const sel = $("contHarness");
    for (const h of st.harnesses || []) {{
      const opt = document.createElement("option");
      opt.value = h;
      opt.textContent = h;
      sel.append(opt);
    }}
  }}).catch(() => {{}});
}})();
</script>
</body>
</html>
"""
    return html.encode("utf-8")


class _MigrationRequestHandler(BaseHTTPRequestHandler):
    """Loopback-only HTTP handler with CSRF, Host, and Origin enforcement."""

    server: MigrationWebServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default stderr request logs that could echo query strings.
        return

    def _security_headers(self) -> None:
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'none'; base-uri 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_is_loopback(self) -> bool:
        raw_host = (self.headers.get("Host") or "").strip()
        if not raw_host:
            return False
        parsed = urllib.parse.urlsplit(f"//{raw_host}")
        return (parsed.hostname or "").lower() in LOOPBACK_HOSTS

    def _verify_post_security(self) -> bool:
        if not self._host_is_loopback():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host header (loopback required)"})
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            parsed = urllib.parse.urlsplit(origin)
            if parsed.scheme != "http" or (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin POST rejected"})
                return False
        csrf = (self.headers.get("X-Migration-CSRF") or "").strip()
        if not csrf or not secrets.compare_digest(csrf, self.server.state.csrf_token):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Missing or invalid CSRF token"})
            return False
        return True

    def _read_body(self, max_bytes: int) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ValueError("Content-Length header is required")
        length = int(raw_len)
        if length < 0 or length > max_bytes:
            raise ValueError(f"Request body exceeds limit ({length} > {max_bytes} bytes)")
        return self.rfile.read(length)

    def _read_json(self) -> dict[str, Any]:
        payload = json.loads(self._read_body(MAX_JSON_BODY_BYTES).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        return payload

    def do_GET(self) -> None:  # noqa: N802
        if not self._host_is_loopback():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host header"})
            return
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/":
            body = _render_index_html(
                self.server.state.csrf_token, self.server.state.default_server_url or ""
            )
            self.send_response(HTTPStatus.OK)
            self._security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/status":
            self._send_json(HTTPStatus.OK, self.server.state.status_payload())
            return
        if parsed.path == "/api/inventory":
            with self.server.state.lock:
                inv = self.server.state.inventory
            if inv is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No export loaded"})
                return
            self._send_json(HTTPStatus.OK, inv.to_dict())
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._verify_post_security():
            return
        parsed = urllib.parse.urlsplit(self.path)
        try:
            if parsed.path == "/api/load-path":
                body = self._read_json()
                inv = self.server.state.load_archive_path(str(body.get("path") or ""))
                self._send_json(
                    HTTPStatus.OK,
                    {"archive_path": str(self.server.state.archive_path), "inventory": inv.to_dict()},
                )
                return

            if parsed.path == "/api/upload-export":
                qs = urllib.parse.parse_qs(parsed.query)
                filename = (qs.get("filename") or ["export.zip"])[0]
                raw_zip = self._read_body(self.server.state.max_upload_bytes)
                inv = self.server.state.save_and_load_upload(filename, raw_zip)
                self._send_json(
                    HTTPStatus.OK,
                    {"archive_path": str(self.server.state.archive_path), "inventory": inv.to_dict()},
                )
                return

            if parsed.path == "/api/manifest/starter":
                with self.server.state.lock:
                    inv = self.server.state.inventory
                if inv is None:
                    raise ValueError("Load an export before generating a starter manifest")
                self._send_json(HTTPStatus.OK, {"manifest": build_starter_manifest(inv)})
                return

            if parsed.path == "/api/plan":
                body = self._read_json()
                with self.server.state.lock:
                    inv = self.server.state.inventory
                if inv is None:
                    raise ValueError("Load an export before running a migration plan")
                manifest = _parse_manifest_dict(body.get("manifest"))
                ledger = ImportStateLedger(self.server.state.ledger_path)
                client = self.server.state.make_client(body.get("server_url"))
                plan = build_migration_plan(inv, manifest, ledger=ledger, client=client)
                self._send_json(HTTPStatus.OK, {"plan": plan.to_dict()})
                return

            if parsed.path == "/api/import":
                body = self._read_json()
                with self.server.state.lock:
                    inv = self.server.state.inventory
                    archive_path = self.server.state.archive_path
                if inv is None or archive_path is None:
                    raise ValueError("Load an export before importing")
                manifest = _parse_manifest_dict(body.get("manifest"))
                write_private_json(self.server.state.state_dir / "last-manifest.json", body["manifest"])
                ledger = ImportStateLedger(self.server.state.ledger_path)
                apply_flag = bool(body.get("apply") is True)
                confirm_flag = bool(body.get("confirm_import") is True)
                client = self.server.state.make_client(body.get("server_url"))
                if apply_flag and confirm_flag and client is None:
                    raise ValueError("server_url is required for live import")
                plan = build_migration_plan(inv, manifest, ledger=ledger, client=client)
                result = execute_migration_plan(
                    source_path=archive_path,
                    inventory=inv,
                    manifest=manifest,
                    plan=plan,
                    client=client,  # type: ignore[arg-type]
                    ledger=ledger,
                    apply=apply_flag,
                    confirm_import=confirm_flag,
                    archive_agent_id=body.get("archive_agent_id") or None,
                    staged_output_dir=self.server.state.staged_dir,
                )
                with self.server.state.lock:
                    if result.get("mode") == "applied":
                        self.server.state.last_import_result = result
                self._send_json(HTTPStatus.OK, result)
                return

            if parsed.path == "/api/issue-216-draft":
                body = self._read_json()
                spec = ContinuationSpec(
                    project_name=str(body.get("project_name") or "").strip(),
                    target_harness=str(body.get("target_harness") or "antigravity").strip(),
                    objective=str(body.get("objective") or "").strip(),
                    workspace=str(body.get("workspace") or "/").strip(),
                    source_session_ids=tuple(
                        str(x).strip() for x in (body.get("source_session_ids") or []) if str(x).strip()
                    ),
                    source_chatgpt_ids=tuple(
                        str(x).strip() for x in (body.get("source_chatgpt_ids") or []) if str(x).strip()
                    ),
                    git_branch=body.get("git_branch") or None,
                    git_commit=body.get("git_commit") or None,
                    host_name=body.get("host_name") or None,
                    memory_paths=tuple(
                        str(x).strip() for x in (body.get("memory_paths") or []) if str(x).strip()
                    ),
                    project_context_summary=body.get("project_context_summary") or None,
                )
                submission = build_issue_216_task_submission(
                    spec,
                    repository=body.get("repository") or None,
                    issue=body.get("issue") if body.get("issue") is not None else None,
                    acceptance_criteria=tuple(
                        str(x).strip() for x in (body.get("acceptance_criteria") or []) if str(x).strip()
                    ),
                    priority=str(body.get("priority") or "normal"),
                )
                self._send_json(HTTPStatus.OK, {"task_submission": submission})
                return

            if parsed.path == "/api/continuation":
                body = self._read_json()
                spec = ContinuationSpec(
                    project_name=str(body.get("project_name") or "").strip(),
                    target_harness=str(body.get("target_harness") or "").strip(),
                    objective=str(body.get("objective") or "").strip(),
                    workspace=str(body.get("workspace") or "").strip(),
                    source_session_ids=tuple(
                        str(x).strip() for x in (body.get("source_session_ids") or []) if str(x).strip()
                    ),
                    source_chatgpt_ids=tuple(
                        str(x).strip() for x in (body.get("source_chatgpt_ids") or []) if str(x).strip()
                    ),
                    git_branch=body.get("git_branch") or None,
                    git_commit=body.get("git_commit") or None,
                    host_id=body.get("host_id") or None,
                    host_name=body.get("host_name") or None,
                    memory_paths=tuple(
                        str(x).strip() for x in (body.get("memory_paths") or []) if str(x).strip()
                    ),
                    project_context_summary=body.get("project_context_summary") or None,
                    title=body.get("title") or None,
                    explicit_agent_id=body.get("agent_id") or None,
                )
                apply_flag = bool(body.get("apply") is True)
                confirm_flag = bool(body.get("confirm_continuation") is True)
                client = self.server.state.make_client(body.get("server_url"))
                if apply_flag and confirm_flag and client is None:
                    raise ValueError("server_url is required to create a continuation session")
                result = plan_or_create_continuation(
                    spec,
                    client=client,
                    apply=apply_flag,
                    confirm_continuation=confirm_flag,
                )
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


class MigrationWebServer(ThreadingHTTPServer):
    """Loopback-bound ThreadingHTTPServer carrying MigrationWebState."""

    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], state: MigrationWebState) -> None:
        self.state = state
        super().__init__(server_address, _MigrationRequestHandler)


def create_migration_web_server(
    *,
    host: str = "127.0.0.1",
    port: int = 18090,
    state_dir: Path,
    default_server_url: str | None = None,
    token_file: Path | None = None,
    max_upload_bytes: int = MAX_UPLOAD_ZIP_BYTES,
) -> MigrationWebServer:
    """Create a loopback-only local migration operator console server."""
    bound_host = validate_loopback_host(host)
    state = MigrationWebState(
        state_dir=state_dir,
        default_server_url=default_server_url,
        token_file=token_file,
        max_upload_bytes=max_upload_bytes,
    )
    return MigrationWebServer((bound_host, port), state)

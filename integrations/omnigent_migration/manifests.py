"""Reviewed project selection, context, redaction, and durable memory manifests.

Because official ChatGPT exports omit project custom instructions, project sidebar
files, and persistent ChatGPT Memory entries—and because an account-wide export
contains unrelated private records—migration is strictly opt-in through an
operator-reviewed manifest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from . import SCHEMA_VERSION
from .chatgpt import ExportInventory
from .client import (
    MAX_MEMORY_CONTENT_BYTES,
    MAX_MEMORY_DESCRIPTION_LENGTH,
    MAX_MEMORY_PATH_LENGTH,
)
from .redaction import RedactionRule, verify_private_regular_file

VALID_MEMORY_PREFIXES: tuple[str, ...] = ("/user/", "/feedback/", "/projects/", "/reference/")
SAFE_MEMORY_PATH_RE = re.compile(r"^/(?:user|feedback|projects|reference)/[A-Za-z0-9._/-]+$")


class ManifestValidationError(ValueError):
    """Raised when a migration selection/project manifest is invalid or unsafe."""


@dataclass(frozen=True)
class MemoryEntrySpec:
    """One explicitly reviewed durable memory note targeting Omnigent `/v1/memory`."""

    path: str
    description: str
    content: str
    approved: bool = False
    provenance_conversation_ids: tuple[str, ...] = ()
    supersedes_note: str | None = None

    def validate(self) -> None:
        if not SAFE_MEMORY_PATH_RE.fullmatch(self.path) or ".." in self.path or "//" in self.path:
            raise ManifestValidationError(
                f"Memory path {self.path!r} must use Omnigent's /user, /feedback, /projects, or /reference namespace"
            )
        if len(self.path) > MAX_MEMORY_PATH_LENGTH:
            raise ManifestValidationError(
                f"Memory path {self.path!r} exceeds Omnigent v0.24.0 limit ({MAX_MEMORY_PATH_LENGTH} chars)"
            )
        if not self.description.strip():
            raise ManifestValidationError(f"Memory entry {self.path!r} requires a non-empty description")
        if len(self.description) > MAX_MEMORY_DESCRIPTION_LENGTH:
            raise ManifestValidationError(
                f"Memory entry {self.path!r} description exceeds {MAX_MEMORY_DESCRIPTION_LENGTH} chars"
            )
        if not self.content.strip():
            raise ManifestValidationError(f"Memory entry {self.path!r} requires non-empty content")
        if len(self.content.encode("utf-8")) > MAX_MEMORY_CONTENT_BYTES:
            raise ManifestValidationError(
                f"Memory entry {self.path!r} content exceeds Omnigent v0.24.0 limit ({MAX_MEMORY_CONTENT_BYTES} bytes)"
            )


def parse_iso_timestamp_to_epoch(value: str | None, field_name: str) -> float | None:
    """Parse an ISO-8601 date or UTC timestamp string into Unix epoch seconds."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ManifestValidationError(f"Field {field_name!r} must be an ISO-8601 date/timestamp string")
    raw = value.strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt_val = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ManifestValidationError(
            f"Field {field_name!r} has invalid ISO-8601 timestamp {value!r}: {exc}"
        ) from exc
    if dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=timezone.utc)
    return dt_val.timestamp()


@dataclass(frozen=True)
class ProjectContextSpec:
    """Operator-reviewed project metadata, instructions, references, and selection scope."""

    omnigent_project_name: str
    repository: str | None = None
    selected: bool = False
    chatgpt_gizmo_ids: tuple[str, ...] = ()
    conversation_ids: tuple[str, ...] = ()
    exclude_conversation_ids: tuple[str, ...] = ()
    project_instructions: str | None = None
    objectives: tuple[str, ...] = ()
    architecture_decisions: tuple[str, ...] = ()
    operational_conventions: tuple[str, ...] = ()
    repository_references: tuple[str, ...] = ()
    issue_references: tuple[str, ...] = ()
    acceptance_evidence: tuple[str, ...] = ()
    known_limitations: tuple[str, ...] = ()
    terminology: dict[str, str] = field(default_factory=dict)
    local_reference_files: tuple[str, ...] = ()
    default_workspace: str | None = None
    memory_entries: tuple[MemoryEntrySpec, ...] = ()
    created_after: str | None = None
    created_before: str | None = None
    updated_after: str | None = None
    updated_before: str | None = None

    def validate(self) -> None:
        name = self.omnigent_project_name.strip()
        if not name or len(name) > 100:
            raise ManifestValidationError(
                f"omnigent_project_name must be 1..100 chars (got {self.omnigent_project_name!r})"
            )
        if self.selected and not (self.chatgpt_gizmo_ids or self.conversation_ids):
            raise ManifestValidationError(
                f"Selected project {name!r} must specify at least one chatgpt_gizmo_id or conversation_id"
            )
        ca = parse_iso_timestamp_to_epoch(self.created_after, f"{name}.created_after")
        cb = parse_iso_timestamp_to_epoch(self.created_before, f"{name}.created_before")
        if ca is not None and cb is not None and ca > cb:
            raise ManifestValidationError(
                f"Project {name!r} created_after ({self.created_after}) is after created_before ({self.created_before})"
            )
        ua = parse_iso_timestamp_to_epoch(self.updated_after, f"{name}.updated_after")
        ub = parse_iso_timestamp_to_epoch(self.updated_before, f"{name}.updated_before")
        if ua is not None and ub is not None and ua > ub:
            raise ManifestValidationError(
                f"Project {name!r} updated_after ({self.updated_after}) is after updated_before ({self.updated_before})"
            )
        for mem in self.memory_entries:
            mem.validate()

    def render_context_document(self) -> str:
        """Render a structured Markdown context packet for archival reference or reviewed memory."""
        lines: list[str] = [
            f"# {self.omnigent_project_name} — Reviewed Project Context",
            "",
            "> Provenance: Operator-reviewed supplemental project context supplied during ChatGPT migration.",
            "> Verify current repository files, Git state, and live host status before taking operational action.",
            "",
        ]
        if self.repository:
            lines.append(f"- **Repository:** `{self.repository}`")
        if self.default_workspace:
            lines.append(f"- **Default workspace:** `{self.default_workspace}`")
        if self.chatgpt_gizmo_ids:
            lines.append(f"- **Source ChatGPT project IDs:** {', '.join(f'`{g}`' for g in self.chatgpt_gizmo_ids)}")
        if self.repository or self.default_workspace or self.chatgpt_gizmo_ids:
            lines.append("")

        if self.project_instructions and self.project_instructions.strip():
            lines.extend(["## Project instructions", "", self.project_instructions.strip(), ""])

        def _add_bullets(heading: str, items: tuple[str, ...]) -> None:
            if not items:
                return
            lines.extend([f"## {heading}", ""])
            for item in items:
                lines.append(f"- {item}")
            lines.append("")

        _add_bullets("Objectives", self.objectives)
        _add_bullets("Architecture and implementation decisions", self.architecture_decisions)
        _add_bullets("Durable operational conventions", self.operational_conventions)
        _add_bullets("Repository references", self.repository_references)
        _add_bullets("Issue and PR references", self.issue_references)
        _add_bullets("Historical acceptance evidence", self.acceptance_evidence)
        _add_bullets("Known limitations and outstanding work", self.known_limitations)

        if self.terminology:
            lines.extend(["## Project terminology and preferences", ""])
            for term, meaning in sorted(self.terminology.items()):
                lines.append(f"- **{term}:** {meaning}")
            lines.append("")

        if self.local_reference_files:
            lines.extend(["## Approved local reference files", ""])
            for ref in self.local_reference_files:
                lines.append(f"- `{Path(ref).name}`")
            lines.append("")

        return "\n".join(lines).rstrip() + "\n"


@dataclass(frozen=True)
class MigrationManifest:
    """Top-level reviewed migration selection, exclusion, redaction, and context manifest."""

    schema_version: str
    projects: tuple[ProjectContextSpec, ...]
    exclude_conversation_ids: tuple[str, ...] = ()
    exclude_gizmo_ids: tuple[str, ...] = ()
    exclude_title_patterns: tuple[str, ...] = ()
    redaction_rules: tuple[RedactionRule, ...] = ()
    include_bundled_attachments: bool = False
    upload_lossless_tree_artifact: bool = True
    archive_imported_sessions: bool = True
    block_on_probable_secrets: bool = True
    created_after: str | None = None
    created_before: str | None = None
    updated_after: str | None = None
    updated_before: str | None = None

    def compiled_exclude_title_patterns(self) -> tuple[re.Pattern[str], ...]:
        compiled: list[re.Pattern[str]] = []
        for pattern in self.exclude_title_patterns:
            try:
                compiled.append(re.compile(pattern, re.IGNORECASE))
            except re.error as exc:
                raise ManifestValidationError(
                    f"Invalid regex in exclude_title_patterns ({pattern!r}): {exc}"
                ) from exc
        return tuple(compiled)


def _str_tuple(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ManifestValidationError(f"Field {field_name!r} must be a list of strings")
    return tuple(v.strip() for v in raw if v.strip())


def load_manifest(path: Path, *, require_private_mode: bool = False) -> MigrationManifest:
    """Load and validate a JSON migration manifest from disk."""
    verify_private_regular_file(path, require_mode_0600=require_private_mode)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestValidationError(f"Could not parse manifest {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ManifestValidationError("Manifest root must be a JSON object")

    schema_version = str(raw.get("schema_version") or "")
    if schema_version != SCHEMA_VERSION:
        raise ManifestValidationError(
            f"Unsupported manifest schema_version {schema_version!r} (expected {SCHEMA_VERSION!r})"
        )

    raw_projects = raw.get("projects")
    if not isinstance(raw_projects, list):
        raise ManifestValidationError("Manifest 'projects' must be a list")

    projects: list[ProjectContextSpec] = []
    seen_names: set[str] = set()
    for idx, entry in enumerate(raw_projects):
        if not isinstance(entry, dict):
            raise ManifestValidationError(f"projects[{idx}] must be an object")
        name = entry.get("omnigent_project_name")
        if not isinstance(name, str) or not name.strip():
            raise ManifestValidationError(f"projects[{idx}].omnigent_project_name is required")
        name = name.strip()
        if name.lower() in seen_names:
            raise ManifestValidationError(f"Duplicate omnigent_project_name in manifest: {name!r}")
        seen_names.add(name.lower())

        raw_terms = entry.get("terminology") or {}
        if not isinstance(raw_terms, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in raw_terms.items()
        ):
            raise ManifestValidationError(f"projects[{idx}].terminology must be a string map")

        raw_memories = entry.get("memory_entries") or []
        if not isinstance(raw_memories, list):
            raise ManifestValidationError(f"projects[{idx}].memory_entries must be a list")
        memories: list[MemoryEntrySpec] = []
        for m_idx, mem in enumerate(raw_memories):
            if not isinstance(mem, dict):
                raise ManifestValidationError(f"projects[{idx}].memory_entries[{m_idx}] must be an object")
            spec = MemoryEntrySpec(
                path=str(mem.get("path") or ""),
                description=str(mem.get("description") or ""),
                content=str(mem.get("content") or ""),
                approved=bool(mem.get("approved") is True),
                provenance_conversation_ids=_str_tuple(
                    mem.get("provenance_conversation_ids"),
                    f"projects[{idx}].memory_entries[{m_idx}].provenance_conversation_ids",
                ),
                supersedes_note=(
                    str(mem["supersedes_note"])
                    if isinstance(mem.get("supersedes_note"), str) and mem["supersedes_note"].strip()
                    else None
                ),
            )
            spec.validate()
            memories.append(spec)

        proj = ProjectContextSpec(
            omnigent_project_name=name,
            repository=entry.get("repository").strip()
            if isinstance(entry.get("repository"), str) and entry.get("repository").strip()
            else None,
            selected=bool(entry.get("selected") is True),
            chatgpt_gizmo_ids=_str_tuple(entry.get("chatgpt_gizmo_ids"), f"projects[{idx}].chatgpt_gizmo_ids"),
            conversation_ids=_str_tuple(entry.get("conversation_ids"), f"projects[{idx}].conversation_ids"),
            exclude_conversation_ids=_str_tuple(
                entry.get("exclude_conversation_ids"), f"projects[{idx}].exclude_conversation_ids"
            ),
            project_instructions=(
                entry["project_instructions"]
                if isinstance(entry.get("project_instructions"), str)
                else None
            ),
            objectives=_str_tuple(entry.get("objectives"), f"projects[{idx}].objectives"),
            architecture_decisions=_str_tuple(
                entry.get("architecture_decisions"), f"projects[{idx}].architecture_decisions"
            ),
            operational_conventions=_str_tuple(
                entry.get("operational_conventions"), f"projects[{idx}].operational_conventions"
            ),
            repository_references=_str_tuple(
                entry.get("repository_references"), f"projects[{idx}].repository_references"
            ),
            issue_references=_str_tuple(entry.get("issue_references"), f"projects[{idx}].issue_references"),
            acceptance_evidence=_str_tuple(
                entry.get("acceptance_evidence"), f"projects[{idx}].acceptance_evidence"
            ),
            known_limitations=_str_tuple(
                entry.get("known_limitations"), f"projects[{idx}].known_limitations"
            ),
            terminology=dict(raw_terms),
            local_reference_files=_str_tuple(
                entry.get("local_reference_files"), f"projects[{idx}].local_reference_files"
            ),
            default_workspace=(
                entry["default_workspace"].strip()
                if isinstance(entry.get("default_workspace"), str) and entry["default_workspace"].strip()
                else None
            ),
            memory_entries=tuple(memories),
            created_after=entry.get("created_after"),
            created_before=entry.get("created_before"),
            updated_after=entry.get("updated_after"),
            updated_before=entry.get("updated_before"),
        )
        proj.validate()
        projects.append(proj)

    raw_rules = raw.get("redaction_rules") or []
    if not isinstance(raw_rules, list):
        raise ManifestValidationError("Manifest 'redaction_rules' must be a list")
    rules: list[RedactionRule] = []
    for r_idx, r in enumerate(raw_rules):
        if not isinstance(r, dict):
            raise ManifestValidationError(f"redaction_rules[{r_idx}] must be an object")
        rules.append(
            RedactionRule(
                name=str(r.get("name") or ""),
                pattern=str(r.get("pattern") or ""),
                replacement=str(r.get("replacement") or "[REDACTED]"),
            )
        )

    manifest = MigrationManifest(
        schema_version=schema_version,
        projects=tuple(projects),
        exclude_conversation_ids=_str_tuple(raw.get("exclude_conversation_ids"), "exclude_conversation_ids"),
        exclude_gizmo_ids=_str_tuple(raw.get("exclude_gizmo_ids"), "exclude_gizmo_ids"),
        exclude_title_patterns=_str_tuple(raw.get("exclude_title_patterns"), "exclude_title_patterns"),
        redaction_rules=tuple(rules),
        include_bundled_attachments=bool(raw.get("include_bundled_attachments") is True),
        upload_lossless_tree_artifact=bool(raw.get("upload_lossless_tree_artifact", True)),
        archive_imported_sessions=bool(raw.get("archive_imported_sessions", True)),
        block_on_probable_secrets=bool(raw.get("block_on_probable_secrets", True)),
        created_after=raw.get("created_after"),
        created_before=raw.get("created_before"),
        updated_after=raw.get("updated_after"),
        updated_before=raw.get("updated_before"),
    )
    # Validate global date range bounds & regex patterns eagerly.
    ca = parse_iso_timestamp_to_epoch(manifest.created_after, "created_after")
    cb = parse_iso_timestamp_to_epoch(manifest.created_before, "created_before")
    if ca is not None and cb is not None and ca > cb:
        raise ManifestValidationError("Manifest created_after is after created_before")
    ua = parse_iso_timestamp_to_epoch(manifest.updated_after, "updated_after")
    ub = parse_iso_timestamp_to_epoch(manifest.updated_before, "updated_before")
    if ua is not None and ub is not None and ua > ub:
        raise ManifestValidationError("Manifest updated_after is after updated_before")
    manifest.compiled_exclude_title_patterns()
    return manifest


def build_starter_manifest(inventory: ExportInventory) -> dict[str, Any]:
    """Generate a default-deny starter manifest template from a local export inventory."""
    projects: list[dict[str, Any]] = []
    for idx, group in enumerate(inventory.projects, start=1):
        gizmo_id = group.get("gizmo_id")
        if gizmo_id:
            placeholder_name = f"Review-Project-{idx}-{gizmo_id[:10]}"
            projects.append(
                {
                    "omnigent_project_name": placeholder_name,
                    "repository": None,
                    "selected": False,
                    "chatgpt_gizmo_ids": [gizmo_id],
                    "conversation_ids": [],
                    "exclude_conversation_ids": [],
                    "project_instructions": None,
                    "objectives": [],
                    "architecture_decisions": [],
                    "operational_conventions": [],
                    "repository_references": [],
                    "issue_references": [],
                    "acceptance_evidence": [],
                    "known_limitations": [],
                    "terminology": {},
                    "local_reference_files": [],
                    "default_workspace": None,
                    "memory_entries": [],
                    "_inventory_hint": {
                        "project_kind": group.get("project_kind"),
                        "conversation_count": group.get("conversation_count"),
                        "sample_titles": group.get("sample_titles", []),
                    },
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "notes": (
            "Default-deny migration manifest. Keep private (mode 0600) outside Git. "
            "Set selected=true only for explicitly reviewed projects/conversations, "
            "rename omnigent_project_name, supply reviewed project_instructions where "
            "needed, and set approved=true individually on reviewed memory_entries."
        ),
        "exclude_conversation_ids": [],
        "exclude_gizmo_ids": [],
        "exclude_title_patterns": [],
        "redaction_rules": [],
        "include_bundled_attachments": False,
        "upload_lossless_tree_artifact": True,
        "archive_imported_sessions": True,
        "block_on_probable_secrets": True,
        "projects": projects,
    }

"""Official ChatGPT account export parser, normalizer, and inventory builder.

Parses official OpenAI ChatGPT export JSON files (`conversations.json` or split
numbered `conversations-NNN.json`) locally without network access or unofficial
endpoints. Preserves original conversation IDs, message IDs, roles, timestamps,
parent-child branch trees, edited/alternative responses, archived status,
project/gizmo metadata, and attachment references.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any
import urllib.parse

from . import SCHEMA_VERSION
from .archive import ArchiveMemberInfo, ExportArchive


KNOWN_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "text",
        "multimodal_text",
        "code",
        "execution_output",
        "thoughts",
        "reasoning_recap",
        "user_editable_context",
        "tether_browsing_display",
        "tether_quote",
        "sonic_webpage",
        "system_error",
        "model_editable_context",
    }
)

FENCED_CODE_BLOCK_RE = re.compile(r"```[A-Za-z0-9_+-]*\n.*?```", re.DOTALL)

EXPORT_COMPLETENESS_CLASSIFICATION: tuple[dict[str, str], ...] = (
    {
        "category": "conversation_ids_and_titles",
        "status": "present_in_export",
        "details": "Preserved verbatim from id/conversation_id and title; dedup_key derived from chatgpt:<id>.",
    },
    {
        "category": "timestamps_and_chronological_ordering",
        "status": "present_in_export",
        "details": "Conversation create_time/update_time and per-message create_time/update_time preserved as Unix epochs and UTC ISO-8601.",
    },
    {
        "category": "user_assistant_system_role_distinctions",
        "status": "present_in_export",
        "details": "Preserved via author.role (user, assistant, system, tool) in message headers and lossless archive JSON.",
    },
    {
        "category": "branches_and_edited_conversations",
        "status": "present_in_export",
        "details": "Full parent-child mapping tree preserved; active path from current_node rendered linearly, alternate branches appended and preserved losslessly in JSON artifact.",
    },
    {
        "category": "attachments_screenshots_documents_artifacts",
        "status": "partial_requires_verification",
        "details": "Bundled files matched by file_id/filename with SHA-256 verification; expired file-service:// or sediment:// pointers without bundled binaries cannot be fetched from OpenAI and require approved local_reference_files in the manifest if needed.",
    },
    {
        "category": "code_blocks_and_terminal_transcripts",
        "status": "present_in_export",
        "details": "Markdown fenced code blocks, code nodes, and execution_output transcripts preserved as non-executable text.",
    },
    {
        "category": "tool_calls_and_tool_results",
        "status": "present_in_export",
        "details": "Tool author/recipient/content_type metadata and outputs preserved as non-executable historical records where present in export JSON.",
    },
    {
        "category": "source_links_and_citations",
        "status": "present_in_export",
        "details": "Extracted from metadata.citations, metadata.content_references, metadata.search_result_groups, and tether_quote/tether_browsing_display nodes where present.",
    },
    {
        "category": "model_identity",
        "status": "present_in_export",
        "details": "Captured from per-message metadata.model_slug and conversation default_model_slug where exported.",
    },
    {
        "category": "project_associations_and_instructions",
        "status": "requires_supplemental_manifest",
        "details": "Official exports include gizmo_id/gizmo_type grouping only; human project names, custom instructions, and project sidebar files are omitted and must be supplied in a reviewed manifest.",
    },
    {
        "category": "conversation_level_metadata",
        "status": "present_in_export",
        "details": "Preserves is_archived, is_starred, gizmo_id, gizmo_type, default_model_slug, conversation_origin, memory_scope, plugin_ids, and workspace_id where exported.",
    },
    {
        "category": "deleted_unavailable_or_unsupported_content",
        "status": "unrecoverable_from_export",
        "details": "Permanently deleted chats, expired unbundled CDN attachments, tombstoned/null message slots, and unexported ChatGPT cross-chat Memory cannot be recovered from the ZIP; inventory records counts and gaps explicitly.",
    },
)


class MalformedExportError(ValueError):
    """Raised when a ChatGPT export JSON payload is syntactically or structurally invalid."""


UNSUPPORTED_EXPORT_METADATA: tuple[str, ...] = (
    "ChatGPT Project custom instructions (not included in official OpenAI account exports; supply via reviewed project manifest)",
    "ChatGPT Project sidebar reference files (not reliably included in official account exports; supply approved local references via project manifest)",
    "ChatGPT persistent cross-chat Memory entries (omitted from standard export ZIPs; review and author durable entries explicitly in project manifest)",
    "Expired remote attachment/image CDN pointers when raw binaries are absent from the ZIP (metadata is preserved, remote URLs are never fetched automatically)",
)


def epoch_to_iso(value: Any) -> str | None:
    """Convert a ChatGPT Unix timestamp (int/float) or ISO string to UTC ISO-8601."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        if value < 0 or value > 32503680000:
            return None
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            as_float = float(stripped)
            return epoch_to_iso(as_float)
        except ValueError:
            return stripped
    return None


def dedup_key_for_conversation(conversation_id: str) -> str:
    """Compute a stable 32-hex deduplication key derived solely from original source ID."""
    return hashlib.sha256(f"chatgpt:{conversation_id}".encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True)
class CitationReference:
    """Source link or citation attached to a ChatGPT message."""

    title: str | None
    url: str | None
    domain: str | None
    source_message_id: str
    citation_type: str = "citation"

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "domain": self.domain,
            "source_message_id": self.source_message_id,
            "citation_type": self.citation_type,
        }


@dataclass(frozen=True)
class ToolInteractionSummary:
    """Non-executable summary of a historical tool call or tool output node."""

    node_id: str
    message_id: str
    role: str
    tool_name: str | None
    recipient: str | None
    content_type: str
    has_code: bool
    has_output: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "message_id": self.message_id,
            "role": self.role,
            "tool_name": self.tool_name,
            "recipient": self.recipient,
            "content_type": self.content_type,
            "has_code": self.has_code,
            "has_output": self.has_output,
        }


@dataclass(frozen=True)
class AttachmentReference:
    """Metadata for a file/image referenced inside a ChatGPT message."""

    file_id: str | None
    name: str | None
    mime_type: str | None
    size_bytes: int | None
    asset_pointer: str | None
    source_message_id: str
    archive_member: str | None = None
    sha256: str | None = None

    @property
    def availability(self) -> str:
        return "bundled_in_export" if self.archive_member else "external_pointer_only"

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "name": self.name,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "asset_pointer": self.asset_pointer,
            "source_message_id": self.source_message_id,
            "archive_member": self.archive_member,
            "sha256": self.sha256,
            "availability": self.availability,
        }


@dataclass(frozen=True)
class NormalizedMessageNode:
    """One node from ChatGPT's conversation `mapping` tree."""

    node_id: str
    message_id: str | None
    parent_id: str | None
    children_ids: tuple[str, ...]
    role: str
    author_name: str | None
    create_time: float | None
    create_time_iso: str | None
    update_time: float | None
    update_time_iso: str | None
    content_type: str
    text: str
    model_slug: str | None
    is_hidden: bool
    is_active_branch: bool
    branch_index: int
    sibling_count: int
    attachments: tuple[AttachmentReference, ...] = ()
    citations: tuple[CitationReference, ...] = ()
    code_block_count: int = 0
    is_tool_interaction: bool = False
    is_unsupported_content: bool = False
    is_partial_or_unavailable: bool = False
    metadata_summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "message_id": self.message_id,
            "parent_id": self.parent_id,
            "children_ids": list(self.children_ids),
            "role": self.role,
            "author_name": self.author_name,
            "create_time": self.create_time,
            "create_time_iso": self.create_time_iso,
            "update_time": self.update_time,
            "update_time_iso": self.update_time_iso,
            "content_type": self.content_type,
            "text": self.text,
            "model_slug": self.model_slug,
            "is_hidden": self.is_hidden,
            "is_active_branch": self.is_active_branch,
            "branch_index": self.branch_index,
            "sibling_count": self.sibling_count,
            "attachments": [att.to_dict() for att in self.attachments],
            "citations": [cit.to_dict() for cit in self.citations],
            "code_block_count": self.code_block_count,
            "is_tool_interaction": self.is_tool_interaction,
            "is_unsupported_content": self.is_unsupported_content,
            "is_partial_or_unavailable": self.is_partial_or_unavailable,
            "metadata_summary": dict(self.metadata_summary),
        }


@dataclass(frozen=True)
class NormalizedConversation:
    """Lossless normalized representation of one official ChatGPT conversation."""

    conversation_id: str
    dedup_key: str
    title: str
    source_file: str
    create_time: float | None
    create_time_iso: str | None
    update_time: float | None
    update_time_iso: str | None
    is_archived: bool
    gizmo_id: str | None
    gizmo_type: str | None
    project_kind: str  # "chatgpt_project" | "custom_gpt" | "unassigned"
    default_model_slug: str | None
    current_node: str | None
    active_messages: tuple[NormalizedMessageNode, ...]
    alternate_branch_messages: tuple[NormalizedMessageNode, ...]
    all_nodes: tuple[NormalizedMessageNode, ...]
    attachments: tuple[AttachmentReference, ...]
    branch_points: int
    total_leaf_paths: int
    content_hash: str
    warnings: tuple[str, ...] = ()
    citations: tuple[CitationReference, ...] = ()
    tool_interactions: tuple[ToolInteractionSummary, ...] = ()
    code_block_count: int = 0
    conversation_metadata: dict[str, Any] = field(default_factory=dict)
    unavailable_or_deleted_count: int = 0
    unsupported_content_types: tuple[str, ...] = ()

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "dedup_key": self.dedup_key,
            "title": self.title,
            "source_file": self.source_file,
            "create_time_iso": self.create_time_iso,
            "update_time_iso": self.update_time_iso,
            "is_archived": self.is_archived,
            "gizmo_id": self.gizmo_id,
            "gizmo_type": self.gizmo_type,
            "project_kind": self.project_kind,
            "default_model_slug": self.default_model_slug,
            "active_message_count": len(self.active_messages),
            "alternate_branch_message_count": len(self.alternate_branch_messages),
            "total_node_count": len(self.all_nodes),
            "branch_points": self.branch_points,
            "total_leaf_paths": self.total_leaf_paths,
            "attachment_count": len(self.attachments),
            "bundled_attachment_count": sum(
                1 for a in self.attachments if a.availability == "bundled_in_export"
            ),
            "citation_count": len(self.citations),
            "tool_interaction_count": len(self.tool_interactions),
            "code_block_count": self.code_block_count,
            "unavailable_or_deleted_count": self.unavailable_or_deleted_count,
            "unsupported_content_types": list(self.unsupported_content_types),
            "conversation_metadata": dict(self.conversation_metadata),
            "content_hash": self.content_hash,
            "warnings": list(self.warnings),
        }

    def to_lossless_archive_dict(self) -> dict[str, Any]:
        """Full lossless record suitable for artifact preservation alongside the visible transcript."""
        return {
            "schema_version": SCHEMA_VERSION,
            "source": "chatgpt_official_export",
            "executable": False,
            "untrusted_historical_data": True,
            "conversation_id": self.conversation_id,
            "dedup_key": self.dedup_key,
            "title": self.title,
            "source_file": self.source_file,
            "create_time": self.create_time,
            "create_time_iso": self.create_time_iso,
            "update_time": self.update_time,
            "update_time_iso": self.update_time_iso,
            "is_archived": self.is_archived,
            "gizmo_id": self.gizmo_id,
            "gizmo_type": self.gizmo_type,
            "project_kind": self.project_kind,
            "default_model_slug": self.default_model_slug,
            "current_node": self.current_node,
            "branch_points": self.branch_points,
            "total_leaf_paths": self.total_leaf_paths,
            "content_hash": self.content_hash,
            "warnings": list(self.warnings),
            "conversation_metadata": dict(self.conversation_metadata),
            "citations": [c.to_dict() for c in self.citations],
            "tool_interactions": [t.to_dict() for t in self.tool_interactions],
            "code_block_count": self.code_block_count,
            "unavailable_or_deleted_count": self.unavailable_or_deleted_count,
            "unsupported_content_types": list(self.unsupported_content_types),
            "attachments": [att.to_dict() for att in self.attachments],
            "active_branch_node_ids": [m.node_id for m in self.active_messages],
            "nodes": [n.to_dict() for n in self.all_nodes],
        }


@dataclass(frozen=True)
class ExportInventory:
    """Complete local read-only inventory of an official ChatGPT export."""

    source_path: str
    archive_format: str  # "zip" | "directory"
    conversation_files: tuple[str, ...]
    conversations: tuple[NormalizedConversation, ...]
    projects: tuple[dict[str, Any], ...]
    account_meta_files: tuple[str, ...]
    bundled_attachment_files: tuple[str, ...]
    has_user_custom_instructions: bool
    unsupported_metadata: tuple[str, ...] = UNSUPPORTED_EXPORT_METADATA
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "source_path": self.source_path,
            "archive_format": self.archive_format,
            "conversation_files": list(self.conversation_files),
            "conversation_count": len(self.conversations),
            "archived_conversation_count": sum(1 for c in self.conversations if c.is_archived),
            "branched_conversation_count": sum(1 for c in self.conversations if c.branch_points > 0),
            "project_group_count": len(self.projects),
            "projects": list(self.projects),
            "account_meta_files": list(self.account_meta_files),
            "bundled_attachment_file_count": len(self.bundled_attachment_files),
            "has_user_custom_instructions": self.has_user_custom_instructions,
            "unsupported_metadata": list(self.unsupported_metadata),
            "warnings": list(self.warnings),
            "conversations": [c.to_summary_dict() for c in self.conversations],
        }


def _extract_file_id_from_pointer(pointer: str | None) -> str | None:
    if not pointer or not isinstance(pointer, str):
        return None
    for prefix in ("file-service://", "sediment://"):
        if pointer.startswith(prefix):
            return pointer[len(prefix) :].strip() or None
    return None


def _match_archive_member(
    file_id: str | None,
    name: str | None,
    attachment_members: list[ArchiveMemberInfo],
) -> str | None:
    """Match a ChatGPT file ID or filename to an actual member inside the export archive."""
    if not attachment_members:
        return None
    if file_id:
        for member in attachment_members:
            basename = PurePosixPath(member.relpath).name
            if basename == file_id or basename.startswith(f"{file_id}-") or file_id in basename:
                return member.relpath
    if name:
        lowered = name.lower()
        for member in attachment_members:
            if PurePosixPath(member.relpath).name.lower() == lowered:
                return member.relpath
    return None


def _domain_from_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        return (parsed.hostname or "").lower() or None
    except Exception:
        return None


def _extract_citations(
    content: dict[str, Any] | None,
    metadata: dict[str, Any],
    message_id: str,
) -> list[CitationReference]:
    """Extract source links and citations from official ChatGPT message metadata/content."""
    citations: list[CitationReference] = []
    seen: set[tuple[str | None, str | None]] = set()

    def _add(title: Any, url: Any, domain: Any = None, ctype: str = "citation") -> None:
        url_s = url.strip() if isinstance(url, str) and url.strip() else None
        title_s = title.strip() if isinstance(title, str) and title.strip() else None
        dom_s = (
            domain.strip().lower()
            if isinstance(domain, str) and domain.strip()
            else _domain_from_url(url_s)
        )
        if not url_s and not title_s:
            return
        key = (url_s, title_s)
        if key in seen:
            return
        seen.add(key)
        citations.append(
            CitationReference(
                title=title_s,
                url=url_s,
                domain=dom_s,
                source_message_id=message_id,
                citation_type=ctype,
            )
        )

    raw_cits = metadata.get("citations")
    if isinstance(raw_cits, list):
        for entry in raw_cits:
            if not isinstance(entry, dict):
                continue
            inner = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else entry
            _add(inner.get("title"), inner.get("url"), inner.get("domain"), "metadata_citation")

    raw_refs = metadata.get("content_references")
    if isinstance(raw_refs, list):
        for ref in raw_refs:
            if not isinstance(ref, dict):
                continue
            if ref.get("url") or ref.get("title"):
                _add(ref.get("title"), ref.get("url"), ref.get("domain"), "content_reference")
            items = ref.get("items")
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        _add(item.get("title"), item.get("url"), item.get("domain"), "content_reference")

    raw_groups = metadata.get("search_result_groups")
    if isinstance(raw_groups, list):
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            grp_domain = grp.get("domain")
            entries = grp.get("entries")
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict):
                        _add(entry.get("title"), entry.get("url"), grp_domain, "search_result")

    if isinstance(content, dict):
        ctype = str(content.get("content_type") or "")
        if ctype in ("tether_quote", "tether_browsing_display", "sonic_webpage"):
            _add(content.get("title"), content.get("url"), content.get("domain"), ctype)

    return citations


def _extract_conversation_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    """Capture conversation-level metadata fields preserved in official ChatGPT exports."""
    meta: dict[str, Any] = {}
    for key in (
        "is_starred",
        "conversation_origin",
        "memory_scope",
        "workspace_id",
        "conversation_template_id",
        "voice",
        "sugar_item_id",
    ):
        val = raw.get(key)
        if val is not None and val != "" and isinstance(val, (str, int, float, bool)):
            meta[key] = val
    plugin_ids = raw.get("plugin_ids")
    if isinstance(plugin_ids, list) and plugin_ids:
        meta["plugin_ids"] = [str(p) for p in plugin_ids if isinstance(p, str)]
    safe_urls = raw.get("safe_urls")
    if isinstance(safe_urls, list) and safe_urls:
        meta["safe_urls_count"] = len(safe_urls)
    blocked_urls = raw.get("blocked_urls")
    if isinstance(blocked_urls, list) and blocked_urls:
        meta["blocked_urls_count"] = len(blocked_urls)
    mod = raw.get("moderation_results")
    if isinstance(mod, list) and mod:
        meta["moderation_results_count"] = len(mod)
    return meta


def _render_content(
    content: dict[str, Any] | None,
    metadata: dict[str, Any],
    message_id: str,
    attachment_members: list[ArchiveMemberInfo],
) -> tuple[str, str, list[AttachmentReference]]:
    """Render ChatGPT message `content` into readable text and extract attachment references."""
    if not isinstance(content, dict):
        return "empty", "", []
    content_type = str(content.get("content_type") or "unknown")
    attachments: list[AttachmentReference] = []
    seen_att_keys: set[tuple[str | None, str | None, str | None]] = set()

    def _add_attachment(
        *,
        file_id: str | None,
        name: str | None,
        mime_type: str | None,
        size_bytes: int | None,
        asset_pointer: str | None,
    ) -> None:
        key = (file_id, name, asset_pointer)
        if key in seen_att_keys:
            return
        seen_att_keys.add(key)
        matched = _match_archive_member(file_id, name, attachment_members)
        attachments.append(
            AttachmentReference(
                file_id=file_id,
                name=name,
                mime_type=mime_type,
                size_bytes=size_bytes,
                asset_pointer=asset_pointer,
                source_message_id=message_id,
                archive_member=matched,
            )
        )

    raw_meta_attachments = metadata.get("attachments")
    if isinstance(raw_meta_attachments, list):
        for entry in raw_meta_attachments:
            if not isinstance(entry, dict):
                continue
            file_id = entry.get("id") if isinstance(entry.get("id"), str) else None
            name = entry.get("name") if isinstance(entry.get("name"), str) else None
            mime_type = entry.get("mimeType") or entry.get("mime_type")
            size_val = entry.get("size")
            _add_attachment(
                file_id=file_id,
                name=name,
                mime_type=str(mime_type) if isinstance(mime_type, str) else None,
                size_bytes=int(size_val) if isinstance(size_val, (int, float)) else None,
                asset_pointer=None,
            )

    text_chunks: list[str] = []
    parts = content.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, str):
                if part:
                    text_chunks.append(part)
            elif isinstance(part, dict):
                part_type = str(part.get("content_type") or part.get("type") or "part")
                pointer = part.get("asset_pointer") if isinstance(part.get("asset_pointer"), str) else None
                if pointer:
                    fid = _extract_file_id_from_pointer(pointer)
                    size_val = part.get("size_bytes")
                    _add_attachment(
                        file_id=fid,
                        name=part.get("name") if isinstance(part.get("name"), str) else None,
                        mime_type=part.get("mime_type") if isinstance(part.get("mime_type"), str) else None,
                        size_bytes=int(size_val) if isinstance(size_val, (int, float)) else None,
                        asset_pointer=pointer,
                    )
                    label = part.get("name") or fid or pointer
                    text_chunks.append(f"[Historical attachment reference ({part_type}): {label}]")
                elif isinstance(part.get("text"), str) and part["text"]:
                    text_chunks.append(part["text"])
                elif isinstance(part.get("result"), str) and part["result"]:
                    text_chunks.append(part["result"])
    elif isinstance(content.get("text"), str) and content["text"]:
        text_chunks.append(content["text"])
    elif isinstance(content.get("result"), str) and content["result"]:
        text_chunks.append(content["result"])
    elif content_type == "thoughts" and isinstance(content.get("thoughts"), list):
        for thought in content["thoughts"]:
            if isinstance(thought, dict):
                summary = thought.get("summary") or ""
                body = thought.get("content") or ""
                combined = "\n".join(x for x in (str(summary).strip(), str(body).strip()) if x)
                if combined:
                    text_chunks.append(combined)
    elif content_type == "user_editable_context":
        profile = content.get("user_profile")
        instructions = content.get("user_instructions")
        for label, val in (("User profile", profile), ("User instructions", instructions)):
            if isinstance(val, str) and val.strip():
                text_chunks.append(f"{label}: {val.strip()}")

    return content_type, "\n\n".join(text_chunks).strip(), attachments


def _classify_project_kind(gizmo_id: str | None, gizmo_type: str | None) -> str:
    if not gizmo_id:
        return "unassigned"
    if gizmo_type == "snorlax" or gizmo_id.startswith("g-p-"):
        return "chatgpt_project"
    return "custom_gpt"


def normalize_conversation(
    raw: dict[str, Any],
    *,
    source_file: str,
    attachment_members: list[ArchiveMemberInfo],
) -> NormalizedConversation:
    """Normalize a single raw ChatGPT conversation dict into a lossless structure."""
    if not isinstance(raw, dict):
        raise MalformedExportError(f"{source_file}: conversation entry must be a JSON object")
    conv_id = raw.get("conversation_id") or raw.get("id")
    if not isinstance(conv_id, str) or not conv_id.strip():
        raise MalformedExportError(f"{source_file}: conversation is missing 'id'/'conversation_id'")
    conv_id = conv_id.strip()

    mapping = raw.get("mapping")
    if not isinstance(mapping, dict):
        raise MalformedExportError(f"{source_file}: conversation {conv_id!r} has invalid 'mapping'")

    warnings: list[str] = []
    title_raw = raw.get("title")
    title = title_raw.strip() if isinstance(title_raw, str) and title_raw.strip() else f"Untitled ChatGPT conversation ({conv_id[:8]})"

    create_time = float(raw["create_time"]) if isinstance(raw.get("create_time"), (int, float)) else None
    update_time = float(raw["update_time"]) if isinstance(raw.get("update_time"), (int, float)) else None
    is_archived = bool(raw.get("is_archived") is True)
    gizmo_id = raw.get("gizmo_id").strip() if isinstance(raw.get("gizmo_id"), str) and raw.get("gizmo_id").strip() else None
    gizmo_type = raw.get("gizmo_type").strip() if isinstance(raw.get("gizmo_type"), str) and raw.get("gizmo_type").strip() else None
    project_kind = _classify_project_kind(gizmo_id, gizmo_type)
    default_model_slug = (
        raw.get("default_model_slug").strip()
        if isinstance(raw.get("default_model_slug"), str) and raw.get("default_model_slug").strip()
        else None
    )

    current_node = raw.get("current_node") if isinstance(raw.get("current_node"), str) else None

    # Validate node structures and compute parent -> children mapping consistently.
    children_by_parent: dict[str | None, list[str]] = {}
    roots: list[str] = []
    for node_key, node_obj in mapping.items():
        if not isinstance(node_obj, dict):
            raise MalformedExportError(
                f"{source_file}: conversation {conv_id!r} node {node_key!r} is not an object"
            )
        parent = node_obj.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise MalformedExportError(
                f"{source_file}: conversation {conv_id!r} node {node_key!r} has non-string parent"
            )
        if parent is None or parent not in mapping:
            roots.append(node_key)
        raw_children = node_obj.get("children")
        if raw_children is not None and not isinstance(raw_children, list):
            raise MalformedExportError(
                f"{source_file}: conversation {conv_id!r} node {node_key!r} has invalid children"
            )
        children_by_parent[node_key] = [
            c for c in (raw_children or []) if isinstance(c, str) and c in mapping
        ]

    # Walk active branch backwards from current_node with cycle detection.
    active_node_order: list[str] = []
    active_node_set: set[str] = set()
    if current_node and current_node in mapping:
        cursor: str | None = current_node
        visited: set[str] = set()
        while cursor is not None and cursor in mapping:
            if cursor in visited:
                raise MalformedExportError(
                    f"{source_file}: conversation {conv_id!r} contains a parent cycle at node {cursor!r}"
                )
            visited.add(cursor)
            active_node_order.append(cursor)
            parent = mapping[cursor].get("parent")
            cursor = parent if isinstance(parent, str) else None
        active_node_order.reverse()
        active_node_set = set(active_node_order)
    else:
        if current_node is not None:
            warnings.append(
                f"current_node {current_node!r} not found in mapping; fell back to chronological DFS order"
            )

    # Walk the entire tree deterministically (roots -> children) to preserve all branches.
    dfs_order: list[str] = []
    seen_dfs: set[str] = set()

    def _dfs(nid: str) -> None:
        if nid in seen_dfs:
            return
        seen_dfs.add(nid)
        dfs_order.append(nid)
        for child_id in children_by_parent.get(nid, []):
            _dfs(child_id)

    for root_id in roots:
        _dfs(root_id)
    for nid in mapping:
        if nid not in seen_dfs:
            _dfs(nid)

    if not active_node_order:
        # Fallback when current_node was omitted: pick longest path from first root.
        active_node_order = list(dfs_order)
        active_node_set = set(active_node_order)

    branch_points = 0
    leaf_count = 0
    for nid in dfs_order:
        kids = children_by_parent.get(nid, [])
        if len(kids) > 1:
            branch_points += 1
        if not kids:
            leaf_count += 1

    # Build normalized nodes.
    node_by_id: dict[str, NormalizedMessageNode] = {}
    all_attachments: list[AttachmentReference] = []
    all_citations: list[CitationReference] = []
    all_tool_interactions: list[ToolInteractionSummary] = []
    total_code_blocks = 0
    unavailable_or_deleted_count = 0
    unsupported_content_types: set[str] = set()
    conv_metadata = _extract_conversation_metadata(raw)

    for nid in dfs_order:
        node_obj = mapping[nid]
        parent_id = node_obj.get("parent") if isinstance(node_obj.get("parent"), str) else None
        if parent_id is not None and parent_id not in mapping:
            unavailable_or_deleted_count += 1
        kids = tuple(children_by_parent.get(nid, []))
        siblings = children_by_parent.get(parent_id, []) if parent_id in children_by_parent else [nid]
        sibling_count = max(1, len(siblings))
        branch_index = siblings.index(nid) if nid in siblings else 0

        msg = node_obj.get("message")
        if not isinstance(msg, dict):
            # Structural root/placeholder node without message payload.
            # Non-root null messages indicate tombstoned/deleted turns.
            if parent_id is not None:
                unavailable_or_deleted_count += 1
            continue

        msg_id = str(msg.get("id") or nid)
        author = msg.get("author") if isinstance(msg.get("author"), dict) else {}
        role = str(author.get("role") or "unknown")
        author_name = author.get("name") if isinstance(author.get("name"), str) else None
        msg_create = float(msg["create_time"]) if isinstance(msg.get("create_time"), (int, float)) else None
        msg_update = float(msg["update_time"]) if isinstance(msg.get("update_time"), (int, float)) else None
        metadata = msg.get("metadata") if isinstance(msg.get("metadata"), dict) else {}
        is_hidden = bool(metadata.get("is_visually_hidden_from_conversation") is True)
        model_slug = (
            metadata.get("model_slug")
            if isinstance(metadata.get("model_slug"), str)
            else default_model_slug
        )

        content_type, rendered_text, msg_attachments = _render_content(
            msg.get("content"), metadata, msg_id, attachment_members
        )
        msg_citations = _extract_citations(msg.get("content"), metadata, msg_id)
        all_attachments.extend(msg_attachments)
        all_citations.extend(msg_citations)

        meta_summary: dict[str, Any] = {}
        for keep_key in ("finish_details", "status", "recipient", "command", "request_id"):
            val = metadata.get(keep_key) if keep_key in metadata else msg.get(keep_key)
            if isinstance(val, (str, int, float, bool)):
                meta_summary[keep_key] = val

        # Skip empty structural system nodes while keeping meaningful content or attachments.
        if role == "system" and not rendered_text and not msg_attachments and not msg_citations:
            continue

        fenced_count = len(FENCED_CODE_BLOCK_RE.findall(rendered_text)) if rendered_text else 0
        if content_type in ("code", "execution_output") and fenced_count == 0 and rendered_text:
            fenced_count = 1
        total_code_blocks += fenced_count

        recipient = msg.get("recipient") if isinstance(msg.get("recipient"), str) else None
        if recipient is None and isinstance(metadata.get("recipient"), str):
            recipient = metadata["recipient"]
        is_tool = (
            role == "tool"
            or content_type in ("code", "execution_output", "tether_browsing_display")
            or (recipient is not None and recipient not in ("all", ""))
        )
        if is_tool:
            all_tool_interactions.append(
                ToolInteractionSummary(
                    node_id=nid,
                    message_id=msg_id,
                    role=role,
                    tool_name=author_name,
                    recipient=recipient,
                    content_type=content_type,
                    has_code=content_type == "code" or fenced_count > 0,
                    has_output=content_type == "execution_output" or role == "tool",
                )
            )

        is_unsupported = content_type not in KNOWN_CONTENT_TYPES and content_type != "empty"
        if is_unsupported:
            unsupported_content_types.add(content_type)
            unavailable_or_deleted_count += 1

        msg_status = str(msg.get("status") or "")
        is_partial = (
            msg_status in ("in_progress", "finished_partial", "error")
            or content_type == "system_error"
            or (not rendered_text and not msg_attachments and not msg_citations and role != "system")
        )
        if is_partial:
            unavailable_or_deleted_count += 1

        node_by_id[nid] = NormalizedMessageNode(
            node_id=nid,
            message_id=msg_id,
            parent_id=parent_id,
            children_ids=kids,
            role=role,
            author_name=author_name,
            create_time=msg_create,
            create_time_iso=epoch_to_iso(msg_create),
            update_time=msg_update,
            update_time_iso=epoch_to_iso(msg_update),
            content_type=content_type,
            text=rendered_text,
            model_slug=model_slug,
            is_hidden=is_hidden,
            is_active_branch=nid in active_node_set,
            branch_index=branch_index,
            sibling_count=sibling_count,
            attachments=tuple(msg_attachments),
            citations=tuple(msg_citations),
            code_block_count=fenced_count,
            is_tool_interaction=is_tool,
            is_unsupported_content=is_unsupported,
            is_partial_or_unavailable=is_partial,
            metadata_summary=meta_summary,
        )

    unavailable_or_deleted_count += sum(
        1 for att in all_attachments if att.availability != "bundled_in_export"
    )

    active_messages = tuple(node_by_id[nid] for nid in active_node_order if nid in node_by_id)
    alternate_branch_messages = tuple(
        node_by_id[nid] for nid in dfs_order if nid in node_by_id and nid not in active_node_set
    )
    all_nodes = tuple(node_by_id[nid] for nid in dfs_order if nid in node_by_id)

    canonical_blob = json.dumps(
        {
            "conversation_id": conv_id,
            "title": title,
            "update_time": update_time,
            "is_archived": is_archived,
            "gizmo_id": gizmo_id,
            "nodes": [n.to_dict() for n in all_nodes],
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    content_hash = hashlib.sha256(canonical_blob).hexdigest()

    return NormalizedConversation(
        conversation_id=conv_id,
        dedup_key=dedup_key_for_conversation(conv_id),
        title=title,
        source_file=source_file,
        create_time=create_time,
        create_time_iso=epoch_to_iso(create_time),
        update_time=update_time,
        update_time_iso=epoch_to_iso(update_time),
        is_archived=is_archived,
        gizmo_id=gizmo_id,
        gizmo_type=gizmo_type,
        project_kind=project_kind,
        default_model_slug=default_model_slug,
        current_node=current_node,
        active_messages=active_messages,
        alternate_branch_messages=alternate_branch_messages,
        all_nodes=all_nodes,
        attachments=tuple(all_attachments),
        branch_points=branch_points,
        total_leaf_paths=max(1, leaf_count) if all_nodes else 0,
        content_hash=content_hash,
        warnings=tuple(warnings),
        citations=tuple(all_citations),
        tool_interactions=tuple(all_tool_interactions),
        code_block_count=total_code_blocks,
        conversation_metadata=conv_metadata,
        unavailable_or_deleted_count=unavailable_or_deleted_count,
        unsupported_content_types=tuple(sorted(unsupported_content_types)),
    )


def load_export_inventory(source_path: Path) -> ExportInventory:
    """Safely inspect and parse an official ChatGPT export ZIP or directory locally."""
    with ExportArchive(source_path) as archive:
        conv_files = archive.conversation_files()
        if not conv_files:
            raise MalformedExportError(
                f"No conversations.json or conversations-*.json found in {source_path}"
            )
        attachment_members = archive.attachment_members()
        account_meta_files: list[str] = []
        has_user_custom_instructions = False
        warnings: list[str] = []

        for meta_name in (
            "user.json",
            "shared_conversations.json",
            "message_feedback.json",
            "model_comparisons.json",
            "export_manifest.json",
            "chat.html",
            "index.html",
        ):
            found = archive.find_root_file(meta_name)
            if found:
                account_meta_files.append(found)
                if meta_name == "user.json":
                    try:
                        user_obj = json.loads(archive.read_bytes(found).decode("utf-8"))
                        if isinstance(user_obj, dict) and any(
                            user_obj.get(k) for k in ("custom_instructions", "about_user_message", "about_model_message")
                        ):
                            has_user_custom_instructions = True
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        warnings.append(f"Could not parse optional metadata file {found}")

        conversations: list[NormalizedConversation] = []
        seen_ids: set[str] = set()
        for relpath in conv_files:
            raw_bytes = archive.read_bytes(relpath)
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise MalformedExportError(f"{relpath}: invalid JSON ({exc})") from exc
            if not isinstance(parsed, list):
                raise MalformedExportError(f"{relpath}: expected a JSON array of conversations")
            for item in parsed:
                conv = normalize_conversation(
                    item, source_file=relpath, attachment_members=attachment_members
                )
                if conv.conversation_id in seen_ids:
                    warnings.append(
                        f"Duplicate conversation_id {conv.conversation_id!r} encountered in {relpath}; keeping first occurrence"
                    )
                    continue
                seen_ids.add(conv.conversation_id)
                conversations.append(conv)

        # Group discovered conversations by gizmo_id / unassigned bucket.
        grouped: dict[str, dict[str, Any]] = {}
        for conv in conversations:
            bucket_key = conv.gizmo_id or "__unassigned__"
            entry = grouped.get(bucket_key)
            if entry is None:
                entry = {
                    "gizmo_id": conv.gizmo_id,
                    "gizmo_type": conv.gizmo_type,
                    "project_kind": conv.project_kind,
                    "conversation_count": 0,
                    "archived_count": 0,
                    "conversation_ids": [],
                    "sample_titles": [],
                    "earliest_create_time_iso": conv.create_time_iso,
                    "latest_update_time_iso": conv.update_time_iso,
                    "note": (
                        "Official ChatGPT export includes gizmo_id grouping only; "
                        "project title, custom instructions, sidebar files and memory must be "
                        "supplied in a reviewed project manifest."
                        if conv.gizmo_id
                        else "Conversations without a ChatGPT project or Custom GPT gizmo_id."
                    ),
                }
                grouped[bucket_key] = entry
            entry["conversation_count"] += 1
            if conv.is_archived:
                entry["archived_count"] += 1
            entry["conversation_ids"].append(conv.conversation_id)
            if len(entry["sample_titles"]) < 5:
                entry["sample_titles"].append(conv.title)
            if conv.create_time_iso and (
                not entry["earliest_create_time_iso"]
                or conv.create_time_iso < entry["earliest_create_time_iso"]
            ):
                entry["earliest_create_time_iso"] = conv.create_time_iso
            if conv.update_time_iso and (
                not entry["latest_update_time_iso"]
                or conv.update_time_iso > entry["latest_update_time_iso"]
            ):
                entry["latest_update_time_iso"] = conv.update_time_iso

        # Sort projects deterministically: chatgpt_project first, then custom_gpt, then unassigned.
        kind_order = {"chatgpt_project": 0, "custom_gpt": 1, "unassigned": 2}
        projects = tuple(
            sorted(
                grouped.values(),
                key=lambda item: (kind_order.get(item["project_kind"], 9), item["gizmo_id"] or ""),
            )
        )

        return ExportInventory(
            source_path=str(source_path),
            archive_format="zip" if archive.is_zip else "directory",
            conversation_files=tuple(conv_files),
            conversations=tuple(conversations),
            projects=projects,
            account_meta_files=tuple(account_meta_files),
            bundled_attachment_files=tuple(m.relpath for m in attachment_members),
            has_user_custom_instructions=has_user_custom_instructions,
            warnings=tuple(warnings),
        )


def build_sanitized_completeness_report(
    source_path: Path,
    *,
    inventory: ExportInventory | None = None,
    include_member_checksums: bool = True,
) -> dict[str, Any]:
    """Produce a local, sanitized completeness report safe to inspect without leaking private text.

    Contains NO conversation titles, NO message text, NO raw filenames, NO user PII,
    NO raw URLs, and NO secrets. Preserves the original export unchanged.
    """
    inv = inventory or load_export_inventory(source_path)

    role_counts: Counter[str] = Counter()
    content_type_counts: Counter[str] = Counter()
    model_counts: Counter[str] = Counter()
    month_counts: Counter[str] = Counter()
    tool_counts: Counter[str] = Counter()
    citation_type_counts: Counter[str] = Counter()
    citation_domains: set[str] = set()
    unsupported_types: Counter[str] = Counter()
    metadata_field_presence: Counter[str] = Counter()
    attachment_ext_counts: Counter[str] = Counter()

    active_msg_total = 0
    alt_msg_total = 0
    hidden_msg_total = 0
    code_block_total = 0
    tool_interaction_total = 0
    citation_total = 0
    unavailable_total = 0
    starred_count = 0
    total_attachments = 0
    bundled_attachments = 0
    external_pointer_attachments = 0
    referenced_members: set[str] = set()
    earliest_created: str | None = None
    latest_updated: str | None = None
    missing_timestamp_conversations = 0
    missing_timestamp_messages = 0

    for conv in inv.conversations:
        if conv.create_time_iso:
            if not earliest_created or conv.create_time_iso < earliest_created:
                earliest_created = conv.create_time_iso
            month_counts[conv.create_time_iso[:7]] += 1
        else:
            missing_timestamp_conversations += 1
        if conv.update_time_iso:
            if not latest_updated or conv.update_time_iso > latest_updated:
                latest_updated = conv.update_time_iso
        if conv.default_model_slug:
            model_counts[conv.default_model_slug] += 1
        else:
            model_counts["(unspecified)"] += 1
        if conv.conversation_metadata.get("is_starred") is True:
            starred_count += 1
        for k in conv.conversation_metadata:
            metadata_field_presence[k] += 1

        active_msg_total += len(conv.active_messages)
        alt_msg_total += len(conv.alternate_branch_messages)
        code_block_total += conv.code_block_count
        tool_interaction_total += len(conv.tool_interactions)
        citation_total += len(conv.citations)
        unavailable_total += conv.unavailable_or_deleted_count
        for ut in conv.unsupported_content_types:
            unsupported_types[ut] += 1

        for node in conv.all_nodes:
            role_counts[node.role] += 1
            content_type_counts[node.content_type] += 1
            if node.is_hidden:
                hidden_msg_total += 1
            if node.create_time_iso is None:
                missing_timestamp_messages += 1

        for ti in conv.tool_interactions:
            tool_label = ti.tool_name or ti.recipient or ti.content_type
            tool_counts[tool_label] += 1

        for cit in conv.citations:
            citation_type_counts[cit.citation_type] += 1
            if cit.domain:
                citation_domains.add(cit.domain)

        for att in conv.attachments:
            total_attachments += 1
            if att.archive_member:
                bundled_attachments += 1
                referenced_members.add(att.archive_member)
            else:
                external_pointer_attachments += 1

    # Inspect archive-level stats and checksums without duplicating or modifying the export.
    with ExportArchive(source_path) as archive:
        archive_sha = archive.archive_sha256()
        total_uncompressed_bytes = archive.total_member_bytes
        all_members = archive.list_members()
        att_members = archive.attachment_members()
        bundled_total_bytes = sum(m.size for m in att_members)
        for m in att_members:
            ext = PurePosixPath(m.relpath).suffix.lower() or "(no-ext)"
            attachment_ext_counts[ext] += 1
        unreferenced_bundled_count = sum(
            1 for m in att_members if m.relpath not in referenced_members
        )
        verified_member_checksum_count = 0
        if include_member_checksums:
            for m in att_members:
                if m.relpath in referenced_members:
                    archive.sha256_member(m.relpath)
                    verified_member_checksum_count += 1
        source_size_bytes = source_path.stat().st_size if archive.is_zip else total_uncompressed_bytes

    sanitized_projects: list[dict[str, Any]] = []
    for grp in inv.projects:
        gid = grp.get("gizmo_id")
        sanitized_projects.append(
            {
                "project_kind": grp.get("project_kind"),
                "gizmo_type": grp.get("gizmo_type"),
                "gizmo_id_hash": hashlib.sha256(gid.encode("utf-8")).hexdigest()[:12] if gid else None,
                "conversation_count": grp.get("conversation_count", 0),
                "archived_count": grp.get("archived_count", 0),
                "earliest_create_time_iso": grp.get("earliest_create_time_iso"),
                "latest_update_time_iso": grp.get("latest_update_time_iso"),
            }
        )

    return {
        "schema_version": SCHEMA_VERSION,
        "report_type": "sanitized_chatgpt_export_completeness",
        "sanitized": True,
        "contains_raw_titles_or_text": False,
        "archive": {
            "archive_format": inv.archive_format,
            "source_size_bytes": source_size_bytes,
            "total_uncompressed_bytes": total_uncompressed_bytes,
            "archive_sha256": archive_sha,
            "total_member_count": len(all_members),
            "conversation_file_count": len(inv.conversation_files),
            "account_meta_files_present": list(inv.account_meta_files),
            "has_user_custom_instructions": inv.has_user_custom_instructions,
        },
        "conversations": {
            "total": len(inv.conversations),
            "archived": sum(1 for c in inv.conversations if c.is_archived),
            "starred": starred_count,
            "branched": sum(1 for c in inv.conversations if c.branch_points > 0),
            "total_branch_points": sum(c.branch_points for c in inv.conversations),
            "earliest_create_time_iso": earliest_created,
            "latest_update_time_iso": latest_updated,
            "missing_timestamp_count": missing_timestamp_conversations,
            "by_month": dict(sorted(month_counts.items())),
            "by_default_model": dict(sorted(model_counts.items())),
            "metadata_fields_observed": dict(sorted(metadata_field_presence.items())),
        },
        "messages": {
            "total_nodes": active_msg_total + alt_msg_total,
            "active_branch_messages": active_msg_total,
            "alternate_branch_messages": alt_msg_total,
            "hidden_messages": hidden_msg_total,
            "missing_timestamp_count": missing_timestamp_messages,
            "by_role": dict(sorted(role_counts.items())),
            "by_content_type": dict(sorted(content_type_counts.items())),
            "code_block_count": code_block_total,
            "tool_interaction_count": tool_interaction_total,
            "tool_interactions_by_name": dict(sorted(tool_counts.items())),
            "citation_count": citation_total,
            "citation_distinct_domains": len(citation_domains),
            "citations_by_type": dict(sorted(citation_type_counts.items())),
        },
        "projects": {
            "group_count": len(sanitized_projects),
            "groups": sanitized_projects,
        },
        "attachments": {
            "referenced_total": total_attachments,
            "bundled_referenced": bundled_attachments,
            "external_pointer_only": external_pointer_attachments,
            "bundled_archive_files_total": len(inv.bundled_attachment_files),
            "bundled_archive_total_bytes": bundled_total_bytes,
            "unreferenced_bundled_files": unreferenced_bundled_count,
            "verified_member_checksum_count": verified_member_checksum_count,
            "bundled_by_extension": dict(sorted(attachment_ext_counts.items())),
        },
        "gaps_and_unavailable": {
            "unavailable_or_deleted_references": unavailable_total,
            "unsupported_content_types": dict(sorted(unsupported_types.items())),
            "warning_count": len(inv.warnings),
            "unsupported_export_metadata": list(inv.unsupported_metadata),
        },
        "completeness_matrix": [dict(row) for row in EXPORT_COMPLETENESS_CLASSIFICATION],
    }

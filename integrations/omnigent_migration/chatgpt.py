"""Official ChatGPT account export parser, normalizer, and inventory builder.

Parses official OpenAI ChatGPT export JSON files (`conversations.json` or split
numbered `conversations-NNN.json`) locally without network access or unofficial
endpoints. Preserves original conversation IDs, message IDs, roles, timestamps,
parent-child branch trees, edited/alternative responses, archived status,
project/gizmo metadata, and attachment references.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from . import SCHEMA_VERSION
from .archive import ArchiveMemberInfo, ExportArchive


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
class AttachmentReference:
    """Metadata for a file/image referenced inside a ChatGPT message."""

    file_id: str | None
    name: str | None
    mime_type: str | None
    size_bytes: int | None
    asset_pointer: str | None
    source_message_id: str
    archive_member: str | None = None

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

    for nid in dfs_order:
        node_obj = mapping[nid]
        parent_id = node_obj.get("parent") if isinstance(node_obj.get("parent"), str) else None
        kids = tuple(children_by_parent.get(nid, []))
        siblings = children_by_parent.get(parent_id, []) if parent_id in children_by_parent else [nid]
        sibling_count = max(1, len(siblings))
        branch_index = siblings.index(nid) if nid in siblings else 0

        msg = node_obj.get("message")
        if not isinstance(msg, dict):
            # Structural root/placeholder node without message payload.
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
        all_attachments.extend(msg_attachments)

        meta_summary: dict[str, Any] = {}
        for keep_key in ("finish_details", "status", "recipient", "command", "request_id"):
            val = metadata.get(keep_key) if keep_key in metadata else msg.get(keep_key)
            if isinstance(val, (str, int, float, bool)):
                meta_summary[keep_key] = val

        # Skip empty structural system nodes while keeping meaningful content or attachments.
        if role == "system" and not rendered_text and not msg_attachments:
            continue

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
            metadata_summary=meta_summary,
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

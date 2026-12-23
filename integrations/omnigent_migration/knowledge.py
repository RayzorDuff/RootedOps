"""Durable project knowledge proposal and conflict/supersession detection.

Enforces explicit 5-layer knowledge separation:
  1. Original historical records (immutable ChatGPT/Omnigent archives)
  2. Disposable search and semantic indexes
  3. Reviewed durable decisions and preferences (Omnigent /v1/memory, approved=true)
  4. Current authoritative repository specifications (AGENTS.md, docs/)
  5. Verified operational and worker acceptance evidence

NEVER silently promotes historical statements, worker claims, or unreviewed
summaries into authoritative instructions. All generated proposals default to
`approved: false` and preserve full source references, original dates, and
detected conflicts/supersessions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from . import SCHEMA_VERSION
from .chatgpt import NormalizedConversation
from .manifests import MemoryEntrySpec

DECISION_CUE_RE = re.compile(
    r"\b(?:decided|decision|normative|must|never|always|authoritative|owns|authority|"
    r"confirmed|approved|policy|boundary|convention|remediation|superseded|replaced)\b",
    re.IGNORECASE,
)

# Pairs of opposing domain claims used to detect likely superseded or conflicting decisions.
CONFLICT_SIGNATURES: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "commerce_inventory_authority",
        re.compile(r"\bwoo(?:commerce)?\b.{0,80}\b(?:owns|authority|master|source of truth)\b.{0,60}\binventory\b", re.IGNORECASE),
        re.compile(r"\bmushroomprocess\b.{0,80}\b(?:owns|authority|source of truth)\b.{0,80}\b(?:inventory|lineage)\b", re.IGNORECASE),
    ),
    (
        "cross_app_orchestration_plane",
        re.compile(r"\b(?:appsmith|cron|polling|direct database)\b.{0,80}\b(?:orchestrat|direct write|bypass)\b", re.IGNORECASE),
        re.compile(r"\bn8n\b.{0,80}\b(?:default|orchestration|external)\b", re.IGNORECASE),
    ),
    (
        "backup_quiescence",
        re.compile(r"\bunquiesced\b.{0,60}\b(?:dump|backup)\b", re.IGNORECASE),
        re.compile(r"\b(?:stop|quiesce)\b.{0,60}\b(?:writers|containers)\b.{0,60}\b(?:pg_dump|backup)\b", re.IGNORECASE),
    ),
    (
        "omnigent_import_execution",
        re.compile(r"\b(?:resume|replay|execute)\b.{0,60}\bchatgpt\b.{0,60}\b(?:session|commands|tools)\b", re.IGNORECASE),
        re.compile(r"\b(?:non-executable|archived|never replay|separate native session)\b", re.IGNORECASE),
    ),
)


@dataclass(frozen=True)
class KnowledgeConflict:
    """A detected conflict or supersession between historical/durable/authoritative statements."""

    topic: str
    conflict_kind: str  # "superseded_by_newer_conversation" | "conflicts_with_existing_memory" | "conflicts_with_authoritative_spec"
    older_source_id: str
    older_timestamp: str | None
    older_excerpt: str
    newer_source_id: str
    newer_timestamp: str | None
    newer_excerpt: str
    resolution_guidance: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "conflict_kind": self.conflict_kind,
            "older_source_id": self.older_source_id,
            "older_timestamp": self.older_timestamp,
            "older_excerpt": self.older_excerpt,
            "newer_source_id": self.newer_source_id,
            "newer_timestamp": self.newer_timestamp,
            "newer_excerpt": self.newer_excerpt,
            "resolution_guidance": self.resolution_guidance,
        }


@dataclass(frozen=True)
class ProposedMemoryCandidate:
    """An unapproved (`approved=False`) durable memory proposal awaiting operator review."""

    suggested_path: str
    description: str
    proposed_content: str
    approved: bool  # ALWAYS False until explicit human operator review
    project_name: str
    repository: str | None
    source_conversation_id: str
    source_message_id: str
    source_timestamp_iso: str | None
    source_layer: str
    conflict_warnings: tuple[str, ...] = ()
    supersedes_note: str | None = None

    def to_manifest_memory_dict(self) -> dict[str, Any]:
        """Emit a manifest-compatible memory entry (always `approved: false`)."""
        return {
            "path": self.suggested_path,
            "description": self.description[:512],
            "content": self.proposed_content,
            "approved": False,
            "provenance_conversation_ids": [self.source_conversation_id],
            "supersedes_note": self.supersedes_note,
            "_proposal_metadata": {
                "source_message_id": self.source_message_id,
                "source_timestamp_iso": self.source_timestamp_iso,
                "source_layer": self.source_layer,
                "conflict_warnings": list(self.conflict_warnings),
                "requires_operator_review": True,
            },
        }


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug or "decision-note")[:max_len].strip("-")


def detect_conflicts(
    conversations: tuple[NormalizedConversation, ...] | list[NormalizedConversation],
    *,
    existing_memories: list[MemoryEntrySpec] | tuple[MemoryEntrySpec, ...] = (),
    authoritative_specs: dict[str, str] | None = None,
) -> list[KnowledgeConflict]:
    """Detect conflicting or superseded decisions across history, existing memories, and specs.

    Original evidence is always preserved; conflicts are surfaced for operator review.
    """
    conflicts: list[KnowledgeConflict] = []
    ordered = sorted(conversations, key=lambda c: c.update_time or c.create_time or 0.0)

    for topic, old_pat, new_pat in CONFLICT_SIGNATURES:
        old_hits: list[tuple[float, str, str | None, str]] = []
        new_hits: list[tuple[float, str, str | None, str]] = []

        for conv in ordered:
            for node in conv.all_nodes:
                if not node.text:
                    continue
                ts = node.create_time if node.create_time is not None else (conv.update_time or conv.create_time or 0.0)
                iso = node.create_time_iso or conv.update_time_iso or conv.create_time_iso
                src = f"{conv.conversation_id}:{node.message_id or node.node_id}"
                if old_pat.search(node.text):
                    old_hits.append((ts, src, iso, node.text[:240]))
                if new_pat.search(node.text):
                    new_hits.append((ts, src, iso, node.text[:240]))

        # Compare older historical claims against newer historical claims
        if old_hits and new_hits:
            oldest = old_hits[0]
            newest = new_hits[-1]
            if oldest[1] != newest[1]:
                conflicts.append(
                    KnowledgeConflict(
                        topic=topic,
                        conflict_kind="superseded_by_newer_conversation",
                        older_source_id=oldest[1],
                        older_timestamp=oldest[2],
                        older_excerpt=oldest[3],
                        newer_source_id=newest[1],
                        newer_timestamp=newest[2],
                        newer_excerpt=newest[3],
                        resolution_guidance=(
                            "Preserve both historical records unchanged; cite the newer decision and verify "
                            "against current repository specifications before approving any durable memory."
                        ),
                    )
                )

        # Compare historical claims against authoritative repository specifications
        if old_hits and authoritative_specs:
            for spec_path, spec_text in authoritative_specs.items():
                if new_pat.search(spec_text):
                    oldest = old_hits[0]
                    conflicts.append(
                        KnowledgeConflict(
                            topic=topic,
                            conflict_kind="conflicts_with_authoritative_spec",
                            older_source_id=oldest[1],
                            older_timestamp=oldest[2],
                            older_excerpt=oldest[3],
                            newer_source_id=spec_path,
                            newer_timestamp="current_repo",
                            newer_excerpt=spec_text[:240],
                            resolution_guidance=(
                                f"Authoritative repository specification ({spec_path}) supersedes the historical "
                                "statement; do not promote the historical statement into durable memory."
                            ),
                        )
                    )
                    break

        # Compare historical claims against existing reviewed durable memories
        if old_hits and existing_memories:
            for mem in existing_memories:
                if new_pat.search(mem.content):
                    oldest = old_hits[0]
                    conflicts.append(
                        KnowledgeConflict(
                            topic=topic,
                            conflict_kind="conflicts_with_existing_memory",
                            older_source_id=oldest[1],
                            older_timestamp=oldest[2],
                            older_excerpt=oldest[3],
                            newer_source_id=mem.path,
                            newer_timestamp=None,
                            newer_excerpt=mem.content[:240],
                            resolution_guidance=(
                                f"Existing reviewed memory {mem.path} conflicts with the historical statement; "
                                "keep existing memory unless explicitly superseded by operator review."
                            ),
                        )
                    )
                    break

    return conflicts


def propose_durable_memories(
    conversations: tuple[NormalizedConversation, ...] | list[NormalizedConversation],
    *,
    project_name: str,
    repository: str | None = None,
    existing_memories: list[MemoryEntrySpec] | tuple[MemoryEntrySpec, ...] = (),
    authoritative_specs: dict[str, str] | None = None,
    max_proposals: int = 20,
) -> dict[str, Any]:
    """Generate unapproved durable memory proposals with provenance, dates, and conflict flags.

    Never sets `approved=True` and never writes to Omnigent memory automatically.
    """
    conflicts = detect_conflicts(
        conversations,
        existing_memories=existing_memories,
        authoritative_specs=authoritative_specs,
    )
    conflict_by_source: dict[str, list[KnowledgeConflict]] = {}
    for c in conflicts:
        conflict_by_source.setdefault(c.older_source_id, []).append(c)

    repo_slug = _slugify(repository or project_name, max_len=40)
    existing_paths = {m.path for m in existing_memories}
    proposals: list[ProposedMemoryCandidate] = []
    seen_paths: set[str] = set()

    # Chronologically newest first so latest decisions surface ahead of stale drafts.
    ordered = sorted(conversations, key=lambda c: c.update_time or c.create_time or 0.0, reverse=True)
    for conv in ordered:
        if len(proposals) >= max_proposals:
            break
        for node in conv.active_messages:
            if len(proposals) >= max_proposals:
                break
            if node.role != "assistant" or len(node.text.strip()) < 40:
                continue
            if not DECISION_CUE_RE.search(node.text):
                continue
            src_key = f"{conv.conversation_id}:{node.message_id or node.node_id}"
            node_conflicts = conflict_by_source.get(src_key, [])
            topic_slug = _slugify(conv.title, max_len=36)
            candidate_path = f"/projects/{repo_slug}/{topic_slug}"
            if candidate_path in seen_paths:
                continue
            seen_paths.add(candidate_path)

            ts_iso = node.create_time_iso or conv.update_time_iso or conv.create_time_iso
            warnings = tuple(
                f"{c.conflict_kind} ({c.topic}): superseded/conflicted by {c.newer_source_id}"
                for c in node_conflicts
            )
            supersedes = (
                f"Review against existing memory at {candidate_path}"
                if candidate_path in existing_paths
                else None
            )
            body = (
                f"Proposed durable summary from ChatGPT conversation `{conv.conversation_id}` "
                f"(message `{node.message_id or node.node_id}`, date `{ts_iso or 'unknown'}`):\n\n"
                f"{node.text.strip()[:1200]}\n\n"
                "Operator check required: verify against current repository files before setting approved=true."
            )
            proposals.append(
                ProposedMemoryCandidate(
                    suggested_path=candidate_path,
                    description=f"Proposed durable note from {conv.title[:120]} ({ts_iso or 'unknown'})",
                    proposed_content=body,
                    approved=False,
                    project_name=project_name,
                    repository=repository,
                    source_conversation_id=conv.conversation_id,
                    source_message_id=node.message_id or node.node_id,
                    source_timestamp_iso=ts_iso,
                    source_layer="historical_record",
                    conflict_warnings=warnings,
                    supersedes_note=supersedes,
                )
            )
            break  # At most one proposal per conversation

    return {
        "schema_version": SCHEMA_VERSION,
        "auto_promoted": False,
        "project_name": project_name,
        "repository": repository,
        "proposal_count": len(proposals),
        "conflict_count": len(conflicts),
        "conflicts": [c.to_dict() for c in conflicts],
        "proposals": [p.to_manifest_memory_dict() for p in proposals],
    }

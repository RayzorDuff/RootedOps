"""Look before importing, and take an import back out.

``review`` writes, locally and privately, the exact text an import would send, with counts of what looks sensitive.
``remove`` deletes imported sessions from Omnigent and remembers that, so the same or a newer export does not bring
them back. Durable memory entries are approved one by one and are not removed here.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Sequence

from .client import MAX_LABEL_VALUE_LEN, OmnigentClient
from .planner import (
    IMPORT_EXTERNAL_SESSION_ID_LABEL_KEY,
    IMPORT_SOURCE_LABEL_KEY,
    LABEL_MIGRATION_CONTENT_HASH,
    LABEL_MIGRATION_DEDUP_KEY,
    ImportStateLedger,
    MigrationPlan,
    build_omnigent_session_items,
)
from .redaction import RedactionRule, ensure_private_dir, write_private_json, write_private_text

# Hints for the reviewer, not a classifier: nothing is blocked or changed on the strength of these.
PERSONAL = {
    "email_address": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "phone_number": re.compile(r"(?<!\w)\+?\d[\d ().-]{8,}\d(?!\w)"),
}
REVIEWABLE = ("import", "blocked_secrets")


def write_review(plan: MigrationPlan, rules: tuple[RedactionRule, ...], output: Path) -> dict[str, Any]:
    ensure_private_dir(output)
    if any(output.iterdir()):
        raise ValueError(f"The review directory {output} must be empty, so that it holds only this selection")
    rows = []
    for planned in plan.conversations:
        if planned.action not in REVIEWABLE:
            continue
        conv = planned.conversation
        items, lossless, redactions, secrets = build_omnigent_session_items(
            conv, target_project_name=planned.target_project_name, redaction_rules=rules
        )
        text = "\n\n---\n\n".join(block["text"] for item in items for block in item["data"]["content"])
        name = f"{len(rows) + 1:05d}.txt"
        write_private_text(output / name, text + "\n")
        personal = {key: len(found) for key, pattern in PERSONAL.items() if (found := pattern.findall(text))}
        rows.append({
            "file": name, "conversation_id": conv.conversation_id, "title": lossless["title"],
            "project": planned.target_project_name, "action": planned.action, "reason": planned.reason,
            "created": conv.create_time_iso, "updated": conv.update_time_iso, "redactions": redactions,
            "probable_secrets": dict(secrets) or dict(planned.secret_findings), "possibly_personal": personal,
            "attachments_not_shown": list(planned.bundled_attachments_to_upload),
        })
    write_private_json(output / "index.json", {"conversations": rows})
    return {"output": str(output), "conversations": rows}


def _label(value: str) -> str:
    return value[:MAX_LABEL_VALUE_LEN]


def remove_imports(
    client: OmnigentClient,
    ledger: ImportStateLedger,
    *,
    conversation_ids: Sequence[str] = (),
    project: str | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Delete every imported version of the selected conversations. A dry run unless ``apply``."""
    if not conversation_ids and not project:
        raise ValueError("Name what to remove: --conversation <id> or --project <name>")
    wanted = {_label(c) for c in conversation_ids}
    matches = []
    for session in client.list_sessions(include_archived=True, project=project):
        labels = session.get("labels") or {}
        external = labels.get(IMPORT_EXTERNAL_SESSION_ID_LABEL_KEY)
        if labels.get(IMPORT_SOURCE_LABEL_KEY) != "chatgpt" or not external:
            continue  # never a conversation that did not come from an import
        if wanted and external not in wanted:
            continue
        matches.append({"session_id": session["id"], "conversation_id": external,
                        "dedup_key": labels.get(LABEL_MIGRATION_DEDUP_KEY),
                        "content_hash": labels.get(LABEL_MIGRATION_CONTENT_HASH) or ""})
    result: dict[str, Any] = {
        "mode": "removed" if apply else "dry_run",
        "sessions": [{k: m[k] for k in ("session_id", "conversation_id")} for m in matches],
        "not_found": sorted(wanted - {m["conversation_id"] for m in matches}),
        "failures": [],
    }
    if not apply:
        return result
    for match in matches:
        key = match["dedup_key"]
        # Recorded before deleting, including imports made from another machine, so that none is imported again.
        if key and ledger.get_conversation_record(key) is None:
            ledger.record_conversation(
                dedup_key=key, conversation_id=match["conversation_id"], session_id=match["session_id"],
                project_id="", project_name=project or "", content_hash=match["content_hash"], uploaded_files=[],
            )
        try:
            client.delete_session(match["session_id"])
        except Exception as exc:  # report and continue; a repeat run picks up whatever remains
            result["failures"].append({"session_id": match["session_id"], "error": str(exc)[:200]})
    return result

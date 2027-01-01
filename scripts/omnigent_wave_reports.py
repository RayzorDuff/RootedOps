#!/usr/bin/env python3
"""Export bounded assistant reports from operator-owned AgentWorks wave receipts.

Read-only Omnigent access; never launch, resume, stop or revoke a session.
A public-wave label and repository allowlist are routing guards, not a
guarantee that an assistant's prose contains no confidential information.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlencode

from omnigent_cli_smoke import API, BASE, Stop, private_token

PUBLIC_REPOSITORIES = frozenset({
    "rayzorduff/rootedops", "rayzorduff/mushroomprocess",
    "rayzorduff/signaturegate", "rayzorduff/signaturegate-appsmith",
    "rayzorduff/bookworks", "rayzorduff/mailflow",
})
WAVE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
SESSION = re.compile(r"^[a-f0-9]{32}$")
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MAX_TEXT = 24000
MAX_PAGES = 20
MAX_RECEIPT = 16 * 1024 * 1024
TERMINAL_CANDIDATES = {"idle", "failed", "completed"}
SECRET = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]+|"
    r"sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]+|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?"
    r"(?:-----END[^-]*-----|$)|"
    r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
    re.IGNORECASE,
)


def redacted(value):
    return SECRET.sub("[REDACTED]", value)


def require(ok, message):
    if not ok:
        raise Stop(message)


def public_wave(name):
    parts = name.lower().split("-")
    return "public" in parts and "private" not in parts


def read_receipt(path):
    # No symlinks, shared files, sockets, or unbounded reads.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o600,
                "Receipt must be operator-owned regular mode 0600")
        raw = stream.read(MAX_RECEIPT + 1)
        require(len(raw) <= MAX_RECEIPT, "Receipt exceeds size limit")
    try:
        receipt = json.loads(raw)
    except ValueError:
        raise Stop("Invalid receipt JSON") from None
    require(isinstance(receipt, dict) and receipt.get("version") == 1,
            "Unsupported receipt version")
    return receipt


def select_jobs(directory, wave=None, all_public=False, private=False,
                public_repositories=PUBLIC_REPOSITORIES):
    st = directory.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
            and not stat.S_IMODE(st.st_mode) & 0o077,
            "Receipt directory must be private and operator-owned")
    require(bool(wave) != bool(all_public) and not (private and all_public),
            "Select one wave or all public waves; private exports require one wave")
    if wave:
        require(WAVE.fullmatch(wave), "Invalid wave ID")
        require(private or public_wave(wave),
                "Non-public wave requires explicit --private")
        paths = [directory / (wave + ".json")]
    else:
        paths = sorted(p for p in directory.glob("*.json") if public_wave(p.stem))
    require(paths, "No matching wave receipts")
    result = []
    seen_sessions = set()
    for path in paths:
        require(WAVE.fullmatch(path.stem), "Invalid receipt name")
        receipt = read_receipt(path)
        plan, states = receipt.get("plan"), receipt.get("jobs")
        require(isinstance(plan, dict) and isinstance(states, dict)
                and plan.get("wave_id") == path.stem
                and isinstance(plan.get("sessions"), list), "Invalid receipt plan")
        job_ids = set()
        for job in plan["sessions"]:
            require(isinstance(job, dict), "Invalid plan job")
            name, description, repos = job.get("id"), job.get("description"), job.get("repositories")
            require(isinstance(name, str) and WAVE.fullmatch(name)
                    and name not in job_ids and isinstance(description, str)
                    and isinstance(repos, list) and repos, "Invalid plan job")
            job_ids.add(name)
            names = [r.get("name") if isinstance(r, dict) else None for r in repos]
            require(all(isinstance(n, str) and REPO.fullmatch(n) for n in names),
                    "Invalid repository in receipt")
            # Validate every selected job before contacting Omnigent. A public
            # wave name alone cannot make a repository public.
            require(private or all(n.lower() in public_repositories for n in names),
                    "Public wave has a repository outside the reviewed public allowlist; "
                    "review scope or use a separate explicit private export")
            state = states.get(name)
            require(isinstance(state, dict) and isinstance(state.get("stage"), str),
                    "Missing job state")
            # A planned/deferred job has no conversation. Uncertain dispatches
            # remain a diagnostic, not a report or a completion claim.
            if state["stage"] != "dispatched":
                continue
            sid = state.get("session")
            require(isinstance(sid, str) and SESSION.fullmatch(sid)
                    and sid not in seen_sessions, "Invalid or duplicated session ID")
            seen_sessions.add(sid)
            result.append({
                "wave": path.stem, "job": name,
                "description": redacted(description)[:1000],
                "repositories": names, "dispatch_stage": state["stage"],
                "session_id": sid, "session_url": BASE + "/c/" + sid,
            })
        require(job_ids == set(states), "Receipt contains unplanned job states")
    require(result, "No dispatched jobs in selected receipts")
    return result


def assistant_text(item):
    if not isinstance(item, dict) or item.get("type") != "message":
        return ""
    data = item.get("data")
    if not isinstance(data, dict):
        data = {}
    role = item.get("role") or data.get("role")
    if role != "assistant":
        return ""
    content = item.get("content") or data.get("content") or []
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block["text"] for block in content
        if isinstance(block, dict) and block.get("type") in (None, "text", "output_text")
        and isinstance(block.get("text"), str)
    ).strip()


def collect_reports(api, sid, limit):
    reports, cursors, items = [], set(), set()
    cursor = None
    for _ in range(MAX_PAGES):
        query = {"limit": 100, "order": "desc"}
        if cursor:
            query["after"] = cursor
        page = api.get(f"/v1/sessions/{sid}/items?" + urlencode(query))
        require(isinstance(page, dict) and isinstance(page.get("data"), list),
                "Unexpected items response")
        for item in page["data"]:
            value = assistant_text(item)
            if not value:
                continue
            item_id = item.get("id")
            if isinstance(item_id, str):
                if item_id in items:
                    continue
                items.add(item_id)
            value = redacted(value)
            created = item.get("created_at")
            reports.append({
                "created_at": redacted(created)[:100] if isinstance(created, str)
                else created if isinstance(created, (int, float)) else None,
                "text": value[:MAX_TEXT], "truncated": len(value) > MAX_TEXT,
            })
            if len(reports) >= limit:
                return reports[::-1], "report_limit"
        if not page.get("has_more"):
            return reports[::-1], "history_exhausted"
        cursor = page.get("last_id")
        require(isinstance(cursor, str) and cursor and cursor not in cursors,
                "Missing or repeated pagination cursor")
        cursors.add(cursor)
    return reports[::-1], "page_limit"


def session_state(info):
    require(isinstance(info, dict), "Unexpected session response")
    live = info.get("live_status")
    live = live if isinstance(live, dict) else {}
    status = info.get("status")
    if not isinstance(status, str):
        status = live.get("status")
    # Never copy arbitrary server fields, process details or approval payloads.
    status = status if status in {
        "idle", "failed", "completed", "running", "archived", "pending",
        "needs_response", "waiting", "cancelled", "starting"
    } else "unknown"
    pending = any(bool(source.get(key)) for source in (info, live)
                  for key in ("pending_approval", "pending_input", "needs_response"))
    return status, pending


def collect(api, jobs, limit=12, completed_only=False):
    rows = []
    auth_failed = False
    for job in jobs:
        row = dict(job)
        row["recent_assistant_reports"] = []
        try:
            require(not auth_failed, "Authentication lost; no further requests")
            sid = row["session_id"]
            info = api.get(f"/v1/sessions/{sid}?include_items=false&include_live_status=true")
            status, pending = session_state(info)
            row.update(status=status, pending_approval_or_input=pending,
                       completion_verified=False)
            if completed_only and (status not in TERMINAL_CANDIDATES or pending):
                row["collection_status"] = "excluded_by_status"
            else:
                reports, window = collect_reports(api, sid, limit)
                row.update(recent_assistant_reports=reports, report_window=window,
                           collection_status="collected" if reports else "no_assistant_reports")
        except (Stop, OSError, ValueError, TypeError) as exc:
            # API Stop messages can identify HTTP errors; avoid printing arbitrary
            # response bodies or sensitive error details.
            match = re.search(r"HTTP (\d{3})", str(exc)) if isinstance(exc, Stop) else None
            code = match.group(1) if match else None
            row["collection_status"] = "error"
            row["collection_error"] = "HTTP " + code if code else type(exc).__name__
            if code == "401":
                auth_failed = True
        rows.append(row)
    return rows


def write_export(directory, rows, private, now=None):
    st = directory.stat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid()
            and not stat.S_IMODE(st.st_mode) & 0o022,
            "Output directory must be operator-owned and not group/world writable")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    scope = "private" if private else "public"
    path = directory / f"wave-reports-{scope}-{stamp}.json"
    fd, temp = tempfile.mkstemp(prefix=".wave-report-", dir=directory)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(rows, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Atomic, no replacement of a previous export.
        os.link(temp, path)
    finally:
        os.unlink(temp)
    return path


def main(argv=None):
    os.umask(0o077)
    home = Path.home()
    p = argparse.ArgumentParser(description=__doc__)
    scope = p.add_mutually_exclusive_group(required=True)
    scope.add_argument("--wave", help="Exact receipt wave ID")
    scope.add_argument("--all-public", action="store_true", help="Select public-labeled waves")
    p.add_argument("--private", action="store_true",
                   help="Explicitly allow confidential export of ONE selected wave")
    p.add_argument("--public-repo", action="append", default=[],
                   help="Additional operator-reviewed public owner/repo (repeatable)")
    p.add_argument("--completed-only", action="store_true",
                   help="Only idle/failed/completed candidates without observed pending input; not proof of completion")
    p.add_argument("--max-reports", type=int, default=12,
                   help="Newest assistant messages per session (1–50)")
    p.add_argument("--receipt-dir", type=Path, default=home / ".local/state/rootedops/omnigent-cli")
    p.add_argument("--token-file", type=Path, default=home / ".config/rootedops/omnigent-client.token")
    p.add_argument("--output-dir", type=Path, default=home)
    args = p.parse_args(argv)
    if not 1 <= args.max_reports <= 50:
        p.error("--max-reports must be 1–50")
    if args.private and not args.wave:
        p.error("--private requires an exact --wave")
    if any(not REPO.fullmatch(n) for n in args.public_repo):
        p.error("--public-repo must be owner/repo")
    try:
        jobs = select_jobs(args.receipt_dir.expanduser(), args.wave, args.all_public,
                           args.private, PUBLIC_REPOSITORIES | {n.lower() for n in args.public_repo})
        api = API(private_token(args.token_file))
        api.get("/v1/hosts")  # validate operator token before collecting
        rows = collect(api, jobs, args.max_reports, args.completed_only)
        path = write_export(args.output_dir.expanduser(), rows, args.private)
        for row in rows:
            print(row["wave"], row["job"], row.get("status", "unknown"),
                  len(row["recent_assistant_reports"]), "reports",
                  row["collection_status"], row.get("collection_error", ""))
        print(f"\n{path}: {len(rows)} sessions")
        print("Review all content locally for confidential information before sharing.")
        return 1 if any(row["collection_status"] == "error" or row.get("report_window") == "page_limit"
                        for row in rows) else 0
    except Stop as exc:
        # Stop messages from local validation or the existing pinned API client
        # are designed for operators and do not include response bodies/tokens.
        print("STOP:", exc, file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print("STOP:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

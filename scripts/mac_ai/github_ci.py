"""Read-only, exact-commit GitHub PR and CI monitor.

This module intentionally offers no publication, rerun, merge, approval, or
bypass operations. Required checks come from the caller's reviewed policy;
observed workflow names never define policy implicitly.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterable, Optional

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SUCCESS = {"success"}
NEUTRAL = {"neutral"}
BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale", "skipped", "unknown"}


class MonitorError(Exception):
    """A safe, user-facing monitor error without command output or credentials."""


@dataclass(frozen=True)
class CheckState:
    name: str
    state: str
    source: str
    url: Optional[str] = None
    conclusion: Optional[str] = None


def _run_gh(args: list[str], *, runner: Callable = subprocess.run) -> str:
    binary = shutil.which("gh")
    if not binary:
        raise MonitorError("GitHub CLI (gh) is not installed")
    env = os.environ.copy()
    # The CLI's stored GitHub.com login is authoritative for this tool. Do not
    # let stale injected environment tokens silently override it.
    env.pop("GH_TOKEN", None)
    env.pop("GITHUB_TOKEN", None)
    try:
        result = runner([binary, *args], capture_output=True, text=True,
                        check=False, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MonitorError("GitHub CLI request failed or timed out") from exc
    if result.returncode != 0:
        raise MonitorError("GitHub CLI request failed; check GitHub.com authentication and repository access")
    return result.stdout


def _json_output(args: list[str], *, runner: Callable = subprocess.run):
    text = _run_gh(args, runner=runner)
    try:
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        raise MonitorError("GitHub CLI returned invalid structured data") from exc


def _head(repo: str, number: int, *, runner: Callable = subprocess.run) -> dict:
    data = _json_output(["pr", "view", str(number), "--repo", repo,
                         "--json", "headRefOid,state,url"], runner=runner)
    if not isinstance(data, dict) or not SHA_RE.fullmatch(str(data.get("headRefOid", ""))):
        raise MonitorError("Pull request head could not be verified")
    return data


def _checks(repo: str, sha: str, *, runner: Callable = subprocess.run) -> list[CheckState]:
    # --paginate + --slurp collects every check-run page; jq emits stable
    # normalized JSON records, never raw annotations or log output.
    check_args = ["api", "--paginate", "--slurp",
                  f"repos/{repo}/commits/{sha}/check-runs?per_page=100",
                  "--jq", "[.[] | .check_runs[] | {id,name,status,conclusion,started_at,completed_at,details_url}]"]
    raw = _run_gh(check_args, runner=runner)
    try:
        records = json.loads(raw)
    except ValueError as exc:
        raise MonitorError("GitHub returned invalid check-run data") from exc
    if not isinstance(records, list):
        raise MonitorError("GitHub returned invalid check-run data")
    records = [item for item in records if isinstance(item, dict) and isinstance(item.get("name"), str)]

    # Keep only the newest attempt for a named check, so a rerun supersedes an
    # earlier failure and a pending rerun supersedes an earlier success.
    newest: dict[str, dict] = {}
    for item in records:
        name = item["name"]
        previous = newest.get(name)
        order = (str(item.get("started_at") or ""), int(item.get("id") or 0))
        old_order = ((str(previous.get("started_at") or ""), int(previous.get("id") or 0))
                     if previous else None)
        if previous is None or order > old_order:
            newest[name] = item
    states = [CheckState(name, _check_conclusion(item), "check-run",
                         _safe_url(item.get("details_url")), item.get("conclusion"))
              for name, item in newest.items()]

    # GitHub commit statuses are a separate API family from check runs.
    status_args = ["api", f"repos/{repo}/commits/{sha}/status",
                   "--jq", "[.statuses[] | {context,state,target_url}]"]
    raw_status = _run_gh(status_args, runner=runner)
    try:
        status_items = json.loads(raw_status)
    except ValueError as exc:
        raise MonitorError("GitHub returned invalid commit-status data") from exc
    if not isinstance(status_items, list):
        raise MonitorError("GitHub returned invalid commit-status data")
    for item in status_items:
        if isinstance(item, dict) and isinstance(item.get("context"), str):
            state = item.get("state")
            normalized = "success" if state == "success" else "pending" if state == "pending" else "failure" if state == "failure" else "unknown"
            states.append(CheckState(item["context"], normalized, "commit-status",
                                     _safe_url(item.get("target_url")), state))
    return states


def _review_feedback(repo: str, number: int, *, runner: Callable = subprocess.run) -> list[dict]:
    """Read review summaries; treat their text as untrusted data, never commands."""
    raw = _run_gh(["api", "--paginate",
                   f"repos/{repo}/pulls/{number}/reviews?per_page=100",
                   "--slurp", "--jq", "[.[][] | {state,submitted_at,body,user:.user.login}]"], runner=runner)
    try:
        review_items = json.loads(raw)
    except ValueError as exc:
        raise MonitorError("GitHub returned invalid review data") from exc
    reviews = []
    if not isinstance(review_items, list):
        raise MonitorError("GitHub returned invalid review data")
    for item in review_items:
        if isinstance(item, dict):
            reviews.append({"state": str(item.get("state", "unknown"))[:40],
                            "submitted_at": str(item.get("submitted_at", ""))[:40],
                            "author": str(item.get("user", ""))[:80],
                            "body_excerpt": _sanitize_review(str(item.get("body", "")))})
    return reviews[-20:]


def _best_effort_reviews(repo: str, number: int, *, runner: Callable = subprocess.run) -> list[dict]:
    try:
        return _review_feedback(repo, number, runner=runner)
    except MonitorError:
        return [{"state": "unavailable", "body_excerpt": "Review feedback could not be retrieved."}]


def _sanitize_review(text: str) -> str:
    text = re.sub(r"(?i)bearer\s+[^\s]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}", "[redacted-token]", text)
    text = re.sub(r"(?i)((?:api[_-]?key|authorization|password)\s*[=:]\s*)[^\s,}]+", r"\1[redacted]", text)
    return text.replace("\x00", "")[:1200]


def _check_conclusion(item: dict) -> str:
    status = item.get("status")
    conclusion = item.get("conclusion")
    if status != "completed":
        return "pending" if status in ("queued", "in_progress", "waiting", "requested", "pending") else "unknown"
    if conclusion == "success":
        return "success"
    if conclusion == "neutral":
        return "neutral"
    if conclusion in BAD:
        return conclusion
    return "unknown"


def _safe_url(value) -> Optional[str]:
    if isinstance(value, str) and value.startswith("https://github.com/") and len(value) < 2048:
        return value
    return None


def evaluate_checks(required: Iterable[str], observed: Iterable[CheckState], *, neutral_ok: Iterable[str] = ()) -> dict:
    policy = tuple(dict.fromkeys(required))
    if not policy or any(not isinstance(name, str) or not name.strip() for name in policy):
        raise MonitorError("At least one explicit required check name is required")
    allowed_neutral = set(neutral_ok)
    if not allowed_neutral.issubset(policy):
        raise MonitorError("Neutral-result policy may only name required checks")
    all_states = list(observed)
    result = {}
    for name in policy:
        matches = [item for item in all_states if item.name == name]
        if not matches:
            result[name] = {"state": "missing", "source": None}
            continue
        # _checks collapses reruns of check-runs to the newest attempt. If a
        # status context and check-run share a name, require both to be good.
        states_for_name = {item.state for item in matches}
        if "unknown" in states_for_name:
            state = "unknown"
        elif states_for_name & BAD:
            state = sorted(states_for_name & BAD)[0]
        elif "pending" in states_for_name:
            state = "pending"
        elif "neutral" in states_for_name:
            state = "success-neutral-approved" if name in allowed_neutral else "neutral"
        else:
            state = "success"
        result[name] = {"state": state,
                        "sources": sorted({item.source for item in matches}),
                        "urls": [item.url for item in matches if item.url],
                        "conclusion": [item.conclusion for item in matches if item.conclusion]}
    states = {entry["state"] for entry in result.values()}
    complete = states.issubset({"success", "success-neutral-approved"})
    failed = bool(states & BAD) or "unknown" in states or "neutral" in states
    pending = not complete and not failed
    return {"complete": complete, "failed": failed, "pending": pending, "checks": result}


def _private_receipt(path: Path, payload: dict) -> None:
    path = path.expanduser().absolute()
    resolved_parent = path.parent.resolve()
    safe_roots = (Path.home().resolve(), Path(tempfile.gettempdir()).resolve())
    if not any(resolved_parent == root or root in resolved_parent.parents for root in safe_roots):
        raise MonitorError("Receipt must be stored under the home or private temporary directory")
    path = resolved_parent / path.name
    if path.exists() and path.is_symlink():
        raise MonitorError("Receipt path contains a symlink")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_mode & 0o077:
        path.parent.chmod(0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".github-ci-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
        os.chmod(path, 0o600)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def monitor_pr(repo: str, number: int, expected_head: str, required_checks: Iterable[str], *,
               timeout: float = 900, interval: float = 10, receipt_path: Path,
               neutral_ok: Iterable[str] = (), runner: Callable = subprocess.run,
               clock: Callable = time.monotonic, sleep: Callable = time.sleep) -> dict:
    if not REPO_RE.fullmatch(repo) or number < 1 or not SHA_RE.fullmatch(expected_head):
        raise MonitorError("Repository, pull request, or expected commit is invalid")
    required = tuple(dict.fromkeys(required_checks))
    neutral_policy = tuple(dict.fromkeys(neutral_ok))
    previous = None
    if receipt_path.expanduser().exists():
        try:
            previous = json.loads(receipt_path.expanduser().read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MonitorError("Existing receipt cannot be read; move it aside before starting a new run") from exc
        if any(previous.get(key) != value for key, value in {
            "repo": repo, "pull_request": number, "expected_head": expected_head,
            "required_checks": list(required), "neutral_ok": list(neutral_policy),
        }.items()):
            raise MonitorError("Existing receipt belongs to a different PR or check policy")
    state = {"repo": repo, "pull_request": number, "expected_head": expected_head,
             "required_checks": list(required), "neutral_ok": list(neutral_policy),
             "started_at_epoch": time.time(), "resume_count": int((previous or {}).get("resume_count", -1)) + 1,
             "observations": []}
    deadline = clock() + max(1.0, timeout)
    while True:
        pr = _head(repo, number, runner=runner)
        if pr.get("headRefOid") != expected_head:
            state.update(status="stale-head", observed_head=pr.get("headRefOid"), pr_url=_safe_url(pr.get("url")))
            state["reviews"] = _best_effort_reviews(repo, number, runner=runner)
            _private_receipt(receipt_path, state)
            return state
        observed = _checks(repo, expected_head, runner=runner)
        evaluation = evaluate_checks(required, observed, neutral_ok=neutral_policy)
        observation = {"at_epoch": time.time(), **evaluation}
        state["observations"] = (state["observations"] + [observation])[-100:]
        state["pr_url"] = _safe_url(pr.get("url"))
        state["status"] = "passed" if evaluation["complete"] else "failed" if evaluation["failed"] else "pending"
        state["checks"] = evaluation["checks"]
        if evaluation["complete"]:
            final_pr = _head(repo, number, runner=runner)
            if final_pr.get("headRefOid") == expected_head:
                state["status"] = "passed"
                state["reviews"] = _best_effort_reviews(repo, number, runner=runner)
                _private_receipt(receipt_path, state)
                return state
            state.update(status="stale-head", observed_head=final_pr.get("headRefOid"))
            state["reviews"] = _best_effort_reviews(repo, number, runner=runner)
            _private_receipt(receipt_path, state)
            return state
        if evaluation["failed"] or clock() >= deadline:
            if clock() >= deadline and not evaluation["failed"]:
                state["status"] = "deadline"
            state["reviews"] = _best_effort_reviews(repo, number, runner=runner)
            _private_receipt(receipt_path, state)
            return state
        _private_receipt(receipt_path, state)
        sleep(min(interval, max(0, deadline - clock())))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only exact-SHA GitHub PR check monitor")
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head", required=True, help="exact expected 40-character commit SHA")
    parser.add_argument("--required-check", action="append", required=True,
                        help="exact required check name; repeat once per policy entry")
    parser.add_argument("--allow-neutral", action="append", default=[],
                        help="explicitly accept neutral for this required check only")
    parser.add_argument("--timeout", type=float, default=900)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--receipt", type=Path,
                        default=Path.home() / ".local/share/rootedops/mac-ai/github-ci/receipt.json")
    args = parser.parse_args(argv)
    try:
        result = monitor_pr(args.repo, args.pr, args.head, args.required_check,
                            timeout=args.timeout, interval=args.interval,
                            receipt_path=args.receipt, neutral_ok=args.allow_neutral)
    except MonitorError as exc:
        print(f"github-ci: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": result["status"], "repo": result["repo"],
                      "pull_request": result["pull_request"], "expected_head": result["expected_head"],
                      "checks": result.get("checks", {})}, sort_keys=True))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

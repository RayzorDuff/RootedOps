"""Read-only GitHub PR CI monitor bound to exact check identities and policy."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import Callable, Iterable, Optional

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "skipped", "stale", "unknown", "ambiguous"}
MAX_TIMEOUT = 3600.0
MAX_INTERVAL = 300.0
MAX_POLLS = 400
GH_OUTPUT_LIMIT = 1_000_000
RECEIPT_SCHEMA = 3


class MonitorError(Exception):
    """Safe operator-facing monitor error."""


@dataclass(frozen=True)
class CheckIdentity:
    """Approved stable identity mapped to GitHub's actual check/workflow APIs."""

    kind: str
    name: str = ""
    app_id: Optional[int] = None
    workflow_id: Optional[int] = None
    context: Optional[str] = None

    @classmethod
    def parse(cls, value: str | dict | "CheckIdentity") -> "CheckIdentity":
        if isinstance(value, cls):
            identity = value
        else:
            try:
                raw = json.loads(value) if isinstance(value, str) else value
            except (ValueError, TypeError) as exc:
                raise MonitorError("Required check identity must be JSON") from exc
            if not isinstance(raw, dict):
                raise MonitorError("Required check identity must be a JSON object")
            kind = raw.get("kind")
            if kind == "check-run":
                app_id = raw.get("app_id")
                workflow_id = raw.get("workflow_id")
                name = raw.get("name")
                if isinstance(app_id, bool) or not isinstance(app_id, int) or app_id < 1:
                    raise MonitorError("Check-run identity requires the exact positive app_id")
                if isinstance(workflow_id, bool) or not isinstance(workflow_id, int) or workflow_id < 1:
                    raise MonitorError("Check-run identity requires the exact positive Actions workflow_id")
                if not isinstance(name, str) or not name.strip():
                    raise MonitorError("Check-run identity requires an exact name value")
                identity = cls(kind, name.strip(), app_id, workflow_id, None)
            elif kind == "commit-status":
                context = raw.get("context")
                if not isinstance(context, str) or not context.strip():
                    raise MonitorError("Commit-status identity requires an exact context")
                identity = cls(kind, "", None, None, context.strip())
            else:
                raise MonitorError("Required check identity kind must be check-run or commit-status")
        if identity.kind == "check-run":
            if (identity.app_id is None or identity.app_id < 1 or identity.workflow_id is None or identity.workflow_id < 1
                    or not identity.name or identity.context is not None):
                raise MonitorError("Invalid check-run identity")
        elif identity.kind == "commit-status":
            if not identity.context or identity.name or identity.app_id is not None or identity.workflow_id is not None:
                raise MonitorError("Invalid commit-status identity")
        else:
            raise MonitorError("Unsupported required check identity kind")
        return identity

    def to_dict(self) -> dict:
        if self.kind == "check-run":
            return {"kind": self.kind, "app_id": self.app_id, "workflow_id": self.workflow_id, "name": self.name}
        return {"kind": self.kind, "context": self.context}

    @property
    def key(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class CheckState:
    identity: CheckIdentity
    state: str
    url: Optional[str] = None
    conclusion: Optional[str] = None
    observed_head: Optional[str] = None


def _run_gh(args: list[str], *, runner: Callable = subprocess.run,
            deadline: Optional[float] = None, clock: Callable = time.monotonic) -> str:
    binary = shutil.which("gh")
    if not binary:
        raise MonitorError("GitHub CLI (gh) is not installed")
    timeout = 15.0 if deadline is None else min(15.0, deadline - clock())
    if timeout <= 0:
        raise MonitorError("GitHub CLI request exceeded the polling deadline")
    env = os.environ.copy()
    env.pop("GH_TOKEN", None)
    env.pop("GITHUB_TOKEN", None)
    try:
        result = runner([binary, *args], capture_output=True, text=True,
                        check=False, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MonitorError("GitHub CLI request failed or timed out") from exc
    output = result.stdout or ""
    if len(output.encode("utf-8", errors="replace")) > GH_OUTPUT_LIMIT:
        raise MonitorError("GitHub CLI output exceeded the monitor size limit")
    if result.returncode != 0:
        raise MonitorError("GitHub CLI request failed; check GitHub.com authentication and repository access")
    return output


def _json_output(args: list[str], **kwargs):
    try:
        return json.loads(_run_gh(args, **kwargs))
    except (ValueError, TypeError) as exc:
        raise MonitorError("GitHub CLI returned invalid structured data") from exc


def _head(repo: str, number: int, **kwargs) -> dict:
    data = _json_output(["pr", "view", str(number), "--repo", repo,
                         "--json", "number,headRefOid,state,url,baseRepository"], **kwargs)
    expected_url = f"https://github.com/{repo}/pull/{number}"
    if (not isinstance(data, dict) or data.get("number") != number
            or data.get("state") != "OPEN"
            or data.get("url") != expected_url
            or not SHA_RE.fullmatch(str(data.get("headRefOid", "")))
            or not isinstance(data.get("baseRepository"), dict)
            or data["baseRepository"].get("nameWithOwner") != repo):
        raise MonitorError("Pull request repository, number, open state, or head could not be verified")
    return data


def _check_state(status: str, conclusion: Optional[str]) -> str:
    if status in ("queued", "in_progress", "waiting", "requested", "pending"):
        return "pending"
    if status != "completed":
        return "unknown"
    if conclusion == "success":
        return "success"
    if conclusion == "neutral":
        return "neutral"
    return conclusion if conclusion in BAD else "unknown"


def _checks(repo: str, sha: str, *, runner: Callable = subprocess.run,
            deadline: Optional[float] = None, clock: Callable = time.monotonic) -> list[CheckState]:
    # CheckRun.check_suite omits workflow_name in GitHub's REST schema. Join
    # check_suite_id to Actions workflow runs to obtain the real workflow_id.
    check_query = "[.[] | .check_runs[] | {id,name,status,conclusion,created_at,started_at,completed_at,details_url,head_sha,app_id:.app.id,check_suite_id:.check_suite.id}]"
    records = _json_output(["api", "--paginate", "--slurp",
        f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--jq", check_query],
        runner=runner, deadline=deadline, clock=clock)
    if not isinstance(records, list):
        raise MonitorError("GitHub returned invalid check-run data")
    workflow_query = "[.[] | .workflow_runs[] | {check_suite_id,workflow_id,path,head_sha,event}]"
    workflows = _json_output(["api", "--paginate", "--slurp",
        f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100", "--jq", workflow_query],
        runner=runner, deadline=deadline, clock=clock)
    if not isinstance(workflows, list):
        raise MonitorError("GitHub returned invalid Actions workflow-run data")
    workflow_ids: dict[int, set[int]] = {}
    for run in workflows:
        if not isinstance(run, dict) or run.get("head_sha") != sha:
            continue
        try:
            suite_id, workflow_id = int(run.get("check_suite_id")), int(run.get("workflow_id"))
        except (TypeError, ValueError):
            continue
        if suite_id > 0 and workflow_id > 0:
            workflow_ids.setdefault(suite_id, set()).add(workflow_id)
    by_identity: dict[str, list[dict]] = {}
    for item in records:
        if not isinstance(item, dict):
            continue
        try:
            linked_workflows = workflow_ids.get(int(item.get("check_suite_id")), set())
        except (TypeError, ValueError):
            linked_workflows = set()
        # Missing or conflicting workflow provenance cannot satisfy any
        # approved check identity; omit it so the required identity stays missing.
        if len(linked_workflows) != 1:
            continue
        try:
            identity = CheckIdentity.parse({"kind":"check-run", "app_id":item.get("app_id"),
                "workflow_id":next(iter(linked_workflows)), "name":item.get("name")})
        except MonitorError:
            continue
        by_identity.setdefault(identity.key, []).append(item)

    states: list[CheckState] = []
    for key, items in by_identity.items():
        identity = CheckIdentity.parse(json.loads(key))
        # created_at is set when queued; started_at is absent for queued reruns.
        # Use run ID as a deterministic tie-breaker, never started_at alone.
        normalized = []
        for item in items:
            try:
                run_id = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            created = str(item.get("created_at") or item.get("started_at") or "")
            normalized.append((created, run_id, item))
        if not normalized:
            states.append(CheckState(identity, "ambiguous"))
            continue
        latest_key = max((created, run_id) for created, run_id, _ in normalized)
        latest = [item for created, run_id, item in normalized if (created, run_id) == latest_key]
        if latest and any(item.get("head_sha") != sha for item in latest):
            observed = str(latest[-1].get("head_sha") or "")
            stale_state = "stale" if observed else "ambiguous"
            states.append(CheckState(identity, stale_state, observed_head=observed))
            continue
        if not latest:
            states.append(CheckState(identity, "ambiguous"))
            continue
        interpretations = {_check_state(str(item.get("status") or ""), item.get("conclusion")) for item in latest}
        state = interpretations.pop() if len(interpretations) == 1 else "ambiguous"
        item = latest[-1]
        states.append(CheckState(identity, state, _safe_url(item.get("details_url")),
                                 str(item.get("conclusion")) if item.get("conclusion") else None,
                                 item.get("head_sha")))

    status_query = "[.statuses[] | {context,state,created_at,updated_at,target_url}]"
    status_items = _json_output(["api", "--paginate", "--slurp",
        f"repos/{repo}/commits/{sha}/status?per_page=100",
        "--jq", "[.[] | .statuses[] | {context,state,created_at,updated_at,target_url}]"],
                                runner=runner, deadline=deadline, clock=clock)
    if not isinstance(status_items, list):
        raise MonitorError("GitHub returned invalid commit-status data")
    latest_status: dict[str, dict] = {}
    for item in status_items:
        if isinstance(item, dict) and isinstance(item.get("context"), str):
            context = item["context"]
            previous = latest_status.get(context)
            order = (str(item.get("updated_at") or item.get("created_at") or ""), context)
            old = ((str(previous.get("updated_at") or previous.get("created_at") or ""), context)
                   if previous else None)
            if previous is None or order > old:
                latest_status[context] = item
    for context, item in latest_status.items():
        identity = CheckIdentity.parse({"kind":"commit-status", "context":context})
        value = item.get("state")
        state = "success" if value == "success" else "pending" if value == "pending" else "failure" if value == "failure" else "unknown"
        states.append(CheckState(identity, state, _safe_url(item.get("target_url")), value, sha))
    return states


def _sanitize_review(text: str) -> str:
    text = re.sub(r"(?i)bearer\s+[^\s]+", "Bearer [redacted]", text)
    text = re.sub(r"(?i)github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}", "[redacted-token]", text)
    text = re.sub(r"(?i)((?:api[_-]?key|authorization|password)\s*[=:]\s*)[^\s,}]+", r"\1[redacted]", text)
    text = re.sub(r"(?i)(token|secret|password)=([^\s&]+)", r"\1=[redacted]", text)
    return "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in text)[:1200]


def _review_feedback(repo: str, number: int, *, runner: Callable = subprocess.run,
                     deadline: Optional[float] = None, clock: Callable = time.monotonic) -> list[dict]:
    # Truncate body in jq before it crosses the subprocess boundary.
    query = "[.[][] | {state,submitted_at,body:(.body[0:2400]),user:.user.login}]"
    items = _json_output(["api", "--paginate", "--slurp",
        f"repos/{repo}/pulls/{number}/reviews?per_page=100", "--jq", query],
        runner=runner, deadline=deadline, clock=clock)
    if not isinstance(items, list):
        raise MonitorError("GitHub returned invalid review data")
    return [{"state":str(item.get("state","unknown"))[:40],
             "submitted_at":str(item.get("submitted_at",""))[:40],
             "author":str(item.get("user",""))[:80],
             "body_excerpt":_sanitize_review(str(item.get("body","")))}
            for item in items[-20:] if isinstance(item,dict)]


def _best_effort_reviews(repo: str, number: int, **kwargs) -> list[dict]:
    try:
        return _review_feedback(repo, number, **kwargs)
    except MonitorError:
        return [{"state":"unavailable","body_excerpt":"Review feedback could not be retrieved."}]


def _safe_url(value) -> Optional[str]:
    if isinstance(value, str) and value.startswith("https://github.com/") and len(value) < 2048:
        return value
    return None


def evaluate_checks(required: Iterable[CheckIdentity | dict | str], observed: Iterable[CheckState],
                    *, neutral_ok: Iterable[str] = ()) -> dict:
    approved = [CheckIdentity.parse(value) for value in required]
    if not approved or len({item.key for item in approved}) != len(approved):
        raise MonitorError("Provide a nonempty set of unique, approved check identities")
    approved_keys = {item.key for item in approved}
    if not set(neutral_ok).issubset(approved_keys):
        raise MonitorError("Neutral-result policy may only name exact required identity keys")
    all_states = list(observed)
    result = {}
    for identity in approved:
        matches = [item for item in all_states if item.identity.key == identity.key]
        if not matches:
            entry = {"state":"missing"}
        elif len(matches) != 1:
            entry = {"state":"ambiguous"}
        else:
            item = matches[0]
            entry = {"state":item.state, "source":identity.kind, "url":item.url,
                     "conclusion":item.conclusion, "observed_head":item.observed_head}
            if item.state == "neutral":
                entry["state"] = "success-neutral-approved" if identity.key in neutral_ok else "neutral"
        result[identity.key] = entry
    states = {entry["state"] for entry in result.values()}
    complete = states.issubset({"success","success-neutral-approved"})
    failed = bool(states & BAD) or "neutral" in states
    return {"complete":complete, "failed":failed, "pending":not complete and not failed,
            "checks":result}


def _safe_receipt_location(path: Path) -> tuple[Path, Path]:
    candidate = path.expanduser().absolute()
    if candidate.name in ("", ".", ".."):
        raise MonitorError("Receipt path must name a file")
    roots = (Path.home().absolute(), Path(tempfile.gettempdir()).absolute())
    root = next((r for r in roots if candidate == r or r in candidate.parents), None)
    if root is None or candidate == root:
        raise MonitorError("Receipt must be below the home directory or private temporary root")
    return root, candidate


def _safe_receipt_root(root: Path, info: os.stat_result) -> bool:
    """Accept a private root or the OS sticky shared temp root; descendants stay private."""
    if os.path.islink(root) or not os.path.isdir(root):
        return False
    if root == Path.home().absolute():
        return info.st_uid == os.getuid() and not (info.st_mode & 0o022)
    if root != Path(tempfile.gettempdir()).absolute():
        return False
    if info.st_uid == os.getuid() and not (info.st_mode & 0o077):
        return True
    return bool(info.st_mode & stat.S_ISVTX and info.st_mode & 0o002)


def _validate_existing_receipt_tree(path: Path) -> bool:
    """Validate existing components without following links or changing modes."""
    root, path = _safe_receipt_location(path)
    root_info = root.lstat()
    if not _safe_receipt_root(root, root_info):
        raise MonitorError("Receipt root must be an owned safe directory")
    directory = root
    for component in path.parent.relative_to(root).parts:
        directory = directory / component
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return False
        if (os.path.islink(directory) or not os.path.isdir(directory)
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise MonitorError("Receipt path contains a symlink or non-private existing directory")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if os.path.islink(path) or not os.path.isfile(path) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise MonitorError("Existing receipt must be an owned private regular file")
    return True


def _private_receipt(path: Path, payload: dict) -> None:
    root, path = _safe_receipt_location(path)
    try:
        root_info = root.lstat()
    except OSError as exc:
        raise MonitorError("Receipt root is unavailable") from exc
    if not root_info or not _safe_receipt_root(root, root_info):
        raise MonitorError("Receipt root must be an owned private directory")

    directory = root
    for component in path.parent.relative_to(root).parts:
        directory = directory / component
        try:
            info = directory.lstat()
        except FileNotFoundError:
            try:
                directory.mkdir(mode=0o700)
                info = directory.lstat()
            except OSError as exc:
                raise MonitorError("Cannot create a private receipt directory") from exc
        except OSError as exc:
            raise MonitorError("Cannot inspect receipt directory") from exc
        if os.path.islink(directory) or not os.path.isdir(directory) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise MonitorError("Receipt path contains a symlink or non-private existing directory")

    try:
        target_info = path.lstat()
        if os.path.islink(path) or not os.path.isfile(path) or target_info.st_uid != os.getuid() or target_info.st_mode & 0o077:
            raise MonitorError("Existing receipt must be an owned private regular file")
    except FileNotFoundError:
        pass
    directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    temp_name = f".github-ci-{os.getpid()}-{time.time_ns()}"
    try:
        fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600, dir_fd=directory_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    except OSError as exc:
        raise MonitorError("Could not safely write the private receipt") from exc
    finally:
        try:
            os.unlink(temp_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        os.close(directory_fd)


def _receipt_policy(repo: str, number: int, expected_head: str, required: list[CheckIdentity],
                    neutral_ok: Iterable[str]) -> dict:
    identities = [item.to_dict() for item in required]
    canonical = json.dumps({"repo":repo,"pull_request":number,"expected_head":expected_head,
                            "required_identities":identities,"neutral_ok":sorted(neutral_ok)},
                           sort_keys=True,separators=(",",":"))
    return {"repo":repo, "pull_request":number, "expected_head":expected_head,
            "required_identities":identities, "neutral_ok":sorted(neutral_ok),
            "policy_sha256":__import__("hashlib").sha256(canonical.encode()).hexdigest()}


def monitor_pr(repo: str, number: int, expected_head: str,
               required_checks: Iterable[CheckIdentity | dict | str], *,
               timeout: float = 900, interval: float = 10, receipt_path: Path,
               neutral_ok: Iterable[str] = (), runner: Callable = subprocess.run,
               clock: Callable = time.monotonic, sleep: Callable = time.sleep,
               wall_clock: Callable = time.time) -> dict:
    if not isinstance(repo,str) or not REPO_RE.fullmatch(repo) or isinstance(number,bool) or not isinstance(number,int) or number < 1 or not SHA_RE.fullmatch(str(expected_head)):
        raise MonitorError("Repository, pull request, or expected commit is invalid")
    if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not 1 <= timeout <= MAX_TIMEOUT:
        raise MonitorError(f"Timeout must be between 1 and {int(MAX_TIMEOUT)} seconds")
    if isinstance(interval,bool) or not isinstance(interval,(int,float)) or not 0.1 <= interval <= MAX_INTERVAL:
        raise MonitorError(f"Polling interval must be between 0.1 and {int(MAX_INTERVAL)} seconds")
    required = [CheckIdentity.parse(x) for x in required_checks]
    if not required or len({x.key for x in required}) != len(required):
        raise MonitorError("Required checks must be unique, approved identities")
    neutral_policy = tuple(dict.fromkeys(neutral_ok))
    policy = _receipt_policy(repo, number, expected_head, required, neutral_policy)

    previous = None
    if _validate_existing_receipt_tree(receipt_path):
        safe_path = _safe_receipt_location(receipt_path)[1]
        try:
            fd = os.open(safe_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "r", encoding="utf-8") as stream:
                previous = json.load(stream)
        except FileNotFoundError:
            previous = None
        except (OSError, ValueError) as exc:
            raise MonitorError("Existing receipt cannot be safely read") from exc
        if not isinstance(previous,dict) or previous.get("schema") != RECEIPT_SCHEMA or any(previous.get(k) != v for k,v in policy.items()):
            raise MonitorError("Existing receipt belongs to a different repository, PR, revision, or approved check policy")
    now = clock()
    deadline = now + float(timeout)
    observations = list((previous or {}).get("observations",[]))
    polls = 0
    state = {**policy, "schema":RECEIPT_SCHEMA,
             "started_at_epoch":(previous or {}).get("started_at_epoch",wall_clock()),
             "resume_count":int((previous or {}).get("resume_count",-1))+1,
             "observations":observations}
    while polls < MAX_POLLS:
        polls += 1
        try:
            pr = _head(repo,number,runner=runner,deadline=deadline,clock=clock)
            if pr.get("headRefOid") != expected_head:
                state.update(status="stale-head",observed_head=pr.get("headRefOid"))
                state["reviews"] = _best_effort_reviews(repo,number,runner=runner,deadline=deadline,clock=clock)
                _private_receipt(receipt_path,state)
                return state
            observed = _checks(repo,expected_head,runner=runner,deadline=deadline,clock=clock)
        except MonitorError as exc:
            if clock() >= deadline or "deadline" in str(exc).lower() or "timed out" in str(exc).lower():
                state["status"]="deadline"
                state["diagnostic"]="GitHub observation exceeded the bounded polling deadline"
                _private_receipt(receipt_path,state)
                return state
            state["status"]="unknown"
            state["diagnostic"]="GitHub observations could not be verified"
            state["reviews"]=_best_effort_reviews(repo,number,runner=runner,deadline=deadline,clock=clock)
            _private_receipt(receipt_path,state)
            return state
        evaluation = evaluate_checks(required,observed,neutral_ok=neutral_policy)
        observation={"at_epoch":wall_clock(),"states":evaluation}
        observations.append(observation)
        state["observations"]=observations[-100:]
        state["status"]="passed" if evaluation["complete"] else "failed" if evaluation["failed"] else "pending"
        state["checks"]=evaluation["checks"]
        state["pr_url"]=_safe_url(pr.get("url"))
        if evaluation["complete"]:
            try:
                final_pr=_head(repo,number,runner=runner,deadline=deadline,clock=clock)
            except MonitorError:
                state["status"]="unknown"
                state["diagnostic"]="Final PR head recheck failed"
                _private_receipt(receipt_path,state)
                return state
            if final_pr.get("headRefOid") != expected_head:
                state.update(status="stale-head",observed_head=final_pr.get("headRefOid"))
                _private_receipt(receipt_path,state)
                return state
            state["reviews"]=_best_effort_reviews(repo,number,runner=runner,deadline=deadline,clock=clock)
            _private_receipt(receipt_path,state)
            return state
        if evaluation["failed"]:
            state["reviews"]=_best_effort_reviews(repo,number,runner=runner,deadline=deadline,clock=clock)
            _private_receipt(receipt_path,state)
            return state
        _private_receipt(receipt_path,state)
        remaining=deadline-clock()
        if remaining <= 0:
            state["status"]="deadline"
            _private_receipt(receipt_path,state)
            return state
        sleep(min(float(interval),remaining))
    state["status"]="deadline"
    state["diagnostic"]="Maximum poll count exceeded"
    _private_receipt(receipt_path,state)
    return state


def main(argv: Optional[list[str]] = None) -> int:
    parser=argparse.ArgumentParser(description="Read-only GitHub PR monitor; requires exact approved check-identity JSON")
    parser.add_argument("--repo",required=True,help="base repository owner/name")
    parser.add_argument("--pr",required=True,type=int)
    parser.add_argument("--head",required=True,help="exact expected 40-character head commit SHA")
    parser.add_argument("--required-check",action="append",required=True,metavar="JSON",
        help='approved identity JSON, e.g. \'{"kind":"check-run","app_id":15368,"workflow_id":441555778,"name":"native-client"}\'')
    parser.add_argument("--allow-neutral",action="append",default=[],metavar="IDENTITY-JSON",
        help="canonical identity key whose neutral conclusion is explicitly accepted")
    parser.add_argument("--timeout",type=float,default=900)
    parser.add_argument("--interval",type=float,default=10)
    parser.add_argument("--receipt",type=Path,default=Path.home()/".rootedops/github-ci/receipt.json")
    args=parser.parse_args(argv)
    try:
        identities=[CheckIdentity.parse(value) for value in args.required_check]
        neutral_keys=[CheckIdentity.parse(value).key for value in args.allow_neutral]
        result=monitor_pr(args.repo,args.pr,args.head,identities,timeout=args.timeout,interval=args.interval,
                          receipt_path=args.receipt,neutral_ok=neutral_keys)
    except MonitorError as exc:
        print(f"github-ci: {exc}",file=sys.stderr)
        return 2
    print(json.dumps({"status":result["status"],"repo":result["repo"],"pull_request":result["pull_request"],
                      "expected_head":result["expected_head"],"policy_sha256":result["policy_sha256"],
                      "checks":result.get("checks",{})},sort_keys=True))
    return 0 if result["status"]=="passed" else 1


if __name__=="__main__":
    raise SystemExit(main())

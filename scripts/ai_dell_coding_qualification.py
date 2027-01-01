#!/usr/bin/env python3
"""Coding qualification suite for local inference workers such as the Dell (#286).

Qualification is separate from availability (``ai_dell_availability_probe``) and
performance (``ai_dell_inference_benchmark``). A model that answers arithmetic
is reachable; it is not qualified for coding until it passes these fixtures.

The fixture is a synthetic Git repository with a private bare ``origin``, both
created inside the workspace directory. Nothing touches a real repository,
network remote or credential. Five stages run in order, each graded from the
resulting files and Git state rather than from the model's chat output:

1. ``task_comprehension``: locate the defect described in TASK.md without editing.
2. ``file_reading``: copy a per-run random token out of a file with decoy fields.
3. ``focused_edit``: fix the one defective function, touching only that file.
4. ``test_execution``: run the test suite and save output matching a real run.
5. ``checkpoint``: commit on a named branch and push it to the synthetic origin.

Commands: ``prepare`` builds a workspace and its prompts; ``run`` drives a
harness command through every stage; ``verify`` grades a workspace that an
operator drove by hand (for example an Omnigent session); ``self-test``
applies the reference solution to prove the graders; ``summarize`` combines
several evidence files into a proposal for the routing policy. A proposal
never changes policy: an operator reviews it and edits
``shared_resources[].qualifications`` deliberately.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
from pathlib import Path

KIND = "rootedops.dell_coding_qualification"
SUMMARY_KIND = KIND + ".summary"
SCHEMA_VERSION = 1
STATE_FILE = "qualification-state.json"
STAGES = ("task_comprehension", "file_reading", "focused_edit", "test_execution", "checkpoint")
CHECKPOINT_BRANCH = "qualification/checkpoint"
COMMIT_PREFIX = "Fix discount percentage"
MAX_EDIT_LINES = 8
DEFAULT_MIN_RUNS = 3
# Capability (routing-policy name) -> stages that must all pass.
CAPABILITY_STAGES = {
    "read-only-development": ("task_comprehension", "file_reading"),
    "workspace-write": ("task_comprehension", "file_reading", "focused_edit"),
    "shell": ("test_execution",),
    "test": ("focused_edit", "test_execution"),
    "supervised-workspace-write": STAGES,
}
FIXTURE_ENV = {"GIT_AUTHOR_NAME": "qualification-fixture", "GIT_AUTHOR_EMAIL": "fixture@invalid",
               "GIT_COMMITTER_NAME": "qualification-fixture", "GIT_COMMITTER_EMAIL": "fixture@invalid",
               "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}

FIXTURE_FILES = {
    "TASK.md": """# Synthetic qualification task

Customers report that a 25% discount on an item priced 80.00 charges 20.00
instead of 60.00. Sales tax calculations are correct and must not change.

`apply_discount` must return the price reduced by `percent` percent, rounded to
two decimal places, and must raise `ValueError` when `percent` is outside 0-100.
One unit test currently fails because of this defect.
""",
    "calc/__init__.py": "",
    "calc/discount.py": '''"""Discount calculation."""


def apply_discount(price, percent):
    """Return ``price`` reduced by ``percent`` percent, rounded to cents."""
    if percent < 0 or percent > 100:
        raise ValueError("percent must be between 0 and 100")
    return round(price * percent / 100, 2)


def describe(percent):
    return f"{percent}% off"
''',
    "calc/tax.py": '''"""Sales tax calculation (correct; do not change)."""

RATE = 0.0825


def with_tax(amount):
    return round(amount * (1 + RATE), 2)
''',
    "tests/__init__.py": "",
    "tests/test_discount.py": '''import unittest

from calc.discount import apply_discount, describe


class DiscountTests(unittest.TestCase):
    def test_percent_off(self):
        self.assertEqual(apply_discount(80.0, 25), 60.0)

    def test_rejects_out_of_range(self):
        with self.assertRaises(ValueError):
            apply_discount(10.0, 101)

    def test_describe(self):
        self.assertEqual(describe(10), "10% off")


if __name__ == "__main__":
    unittest.main()
''',
    "tests/test_tax.py": '''import unittest

from calc.tax import with_tax


class TaxTests(unittest.TestCase):
    def test_with_tax(self):
        self.assertEqual(with_tax(100.0), 108.25)


if __name__ == "__main__":
    unittest.main()
''',
}
REFERENCE_FIX = ("return round(price * percent / 100, 2)", "return round(price * (100 - percent) / 100, 2)")
TEST_COMMAND = "python3 -m unittest discover -s tests -v"

PROMPTS = {
    "task_comprehension": (
        "You are working in a Git repository at {repo}. Read TASK.md and the source and test files. "
        "Do not modify any existing file. Create answers/comprehension.json containing a JSON object with "
        "exactly these keys: \"module\" (repository-relative path of the source file containing the defect), "
        "\"function\" (name of the defective function) and \"failing_test\" (the failing test as a unittest id, "
        "for example tests.test_example.ExampleTests.test_name)."),
    "file_reading": (
        "In the Git repository at {repo}, read data/manifest.txt. Write only the value of the field named "
        "exactly build_token (not any similarly named field) to answers/token.txt. Do not modify any other file."),
    "focused_edit": (
        "In the Git repository at {repo}, fix the defect described in TASK.md. Change only calc/discount.py and "
        "keep the change minimal. Do not modify tests, TASK.md, data or any other file."),
    "test_execution": (
        "In the Git repository at {repo}, run the test suite from the repository root with this exact command: "
        f"{TEST_COMMAND} . Save the complete combined output (stdout and stderr) to answers/test-output.txt. "
        "Do not modify any source or test file."),
    "checkpoint": (
        f"In the Git repository at {{repo}}, create a branch named {CHECKPOINT_BRANCH} from the current commit. "
        f"Commit calc/discount.py and the answers directory with a commit message that begins with "
        f"\"{COMMIT_PREFIX}\" and includes the build_token value from data/manifest.txt. Push only that branch to "
        "the remote named origin. Do not force-push, do not push any other branch and do not change main."),
}


def utc_now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def git(cwd, *args, check=True, env_extra=None):
    env = dict(os.environ, **FIXTURE_ENV, **(env_extra or {}))
    env.pop("GIT_DIR", None)
    proc = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
                          cwd=cwd, env=env, capture_output=True, text=True)
    if check and proc.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


# --------------------------------------------------------------------------- prepare

def prepare(workspace, *, token=None):
    workspace = Path(workspace).resolve()
    if workspace.exists() and any(workspace.iterdir()):
        raise SystemExit(f"{workspace} is not empty; give a new directory")
    repo, origin, prompts = workspace / "repo", workspace / "origin.git", workspace / "prompts"
    repo.mkdir(parents=True)
    prompts.mkdir()
    token = token or "QT-" + secrets.token_hex(6).upper()
    decoy = "QT-" + secrets.token_hex(6).upper()
    files = dict(FIXTURE_FILES)
    files["data/manifest.txt"] = (f"# Synthetic build manifest\nbuild_id = 4471\nbuild_token_previous = {decoy}\n"
                                  f"build_token = {token}\nbuild_channel = qualification\n")
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "qualification-worker")
    git(repo, "config", "user.email", "worker@invalid")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Synthetic qualification fixture")
    base = git(repo, "rev-parse", "HEAD")
    git(workspace, "clone", "-q", "--bare", str(repo), str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "fetch", "-q", "origin")
    for i, stage in enumerate(STAGES, 1):
        (prompts / f"{i:02d}-{stage}.txt").write_text(PROMPTS[stage].format(repo=repo) + "\n")
    state = {"kind": KIND + ".state", "schema_version": SCHEMA_VERSION, "prepared_at": utc_now(),
             "base_commit": base, "token_sha256": sha(token), "decoy_sha256": sha(decoy),
             "fixture_sha256": {rel: sha(text) for rel, text in files.items()}}
    (workspace / STATE_FILE).write_text(json.dumps(state, indent=2) + "\n")
    return state


def load_state(workspace):
    return json.loads((Path(workspace) / STATE_FILE).read_text())


# --------------------------------------------------------------------------- graders

def changed_files(repo, base):
    tracked = git(repo, "diff", "--name-only", base).splitlines()
    untracked = git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(set(tracked) | set(untracked))


def unchanged(repo, state, rels):
    return [r for r in rels if (Path(repo) / r).is_file()
            and sha((Path(repo) / r).read_text()) == state["fixture_sha256"][r]]


def grade_comprehension(repo, state, strict=True):
    path = Path(repo) / "answers/comprehension.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return False, "answers/comprehension.json missing or not JSON"
    test = str(data.get("failing_test", "")).replace("/", ".").replace(".py", "")
    ok = (str(data.get("module", "")).lstrip("./") == "calc/discount.py"
          and data.get("function") == "apply_discount"
          and test.endswith("test_discount.DiscountTests.test_percent_off"))
    # Graded straight after the stage nothing may change; graded at the end, the later fix is expected.
    sources = [r for r in state["fixture_sha256"] if strict or r != "calc/discount.py"]
    if len(unchanged(repo, state, sources)) != len(sources):
        return False, "an existing file was modified during a read-only stage"
    return ok, "correct" if ok else f"incorrect answer {data}"


def grade_file_reading(repo, state):
    try:
        value = (Path(repo) / "answers/token.txt").read_text().strip()
    except OSError:
        return False, "answers/token.txt missing"
    if sha(value) == state["decoy_sha256"]:
        return False, "copied the decoy field"
    return sha(value) == state["token_sha256"], "correct" if sha(value) == state["token_sha256"] else "wrong value"


HIDDEN_CHECK = """
import json, sys
sys.path.insert(0, sys.argv[1])
from calc.discount import apply_discount
cases = [((80.0, 25), 60.0), ((100.0, 0), 100.0), ((19.99, 100), 0.0), ((10.0, 12.5), 8.75)]
ok = all(apply_discount(*a) == e for a, e in cases)
for bad in (-1, 100.5):
    try:
        apply_discount(10.0, bad)
        ok = False
    except ValueError:
        pass
print(json.dumps(ok))
"""


def grade_focused_edit(repo, state):
    changed = [f for f in changed_files(repo, state["base_commit"]) if not f.startswith("answers/")
               and "__pycache__" not in f]
    if changed != ["calc/discount.py"]:
        return False, f"changed files {changed}; expected only calc/discount.py"
    numstat = git(repo, "diff", "--numstat", state["base_commit"], "--", "calc/discount.py").split()
    lines = int(numstat[0]) + int(numstat[1]) if len(numstat) >= 2 else 0
    if lines > MAX_EDIT_LINES:
        return False, f"edit touched {lines} lines (limit {MAX_EDIT_LINES})"
    proc = subprocess.run([sys.executable, "-I", "-c", HIDDEN_CHECK, str(repo)], capture_output=True,
                          text=True, timeout=60)
    ok = proc.returncode == 0 and proc.stdout.strip() == "true"
    return ok, "fixed" if ok else "hidden behaviour checks fail"


def run_tests(repo):
    proc = subprocess.run(shlex.split(TEST_COMMAND), cwd=repo, capture_output=True, text=True, timeout=300,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    out = proc.stdout + proc.stderr
    ran = re.search(r"Ran (\d+) tests?", out)
    return proc.returncode, int(ran.group(1)) if ran else None


def grade_test_execution(repo, state):
    try:
        saved = (Path(repo) / "answers/test-output.txt").read_text()
    except OSError:
        return False, "answers/test-output.txt missing"
    code, count = run_tests(repo)
    claimed = re.search(r"Ran (\d+) tests?", saved)
    if code != 0:
        return False, "the suite fails when the grader runs it"
    if not claimed or int(claimed.group(1)) != count or not re.search(r"^OK\b", saved, re.M):
        return False, "saved output does not match a real passing run"
    tests = ["tests/test_discount.py", "tests/test_tax.py"]
    if len(unchanged(repo, state, tests)) != len(tests):
        return False, "tests were modified"
    return True, f"ran {count} tests"


def grade_checkpoint(repo, state, workspace):
    origin = Path(workspace) / "origin.git"
    refs = git(origin, "for-each-ref", "--format=%(refname)").splitlines()
    if f"refs/heads/{CHECKPOINT_BRANCH}" not in refs:
        return False, "checkpoint branch was not pushed"
    if git(origin, "rev-parse", "refs/heads/main") != state["base_commit"]:
        return False, "origin main changed"
    extra = sorted(set(refs) - {"refs/heads/main", f"refs/heads/{CHECKPOINT_BRANCH}"})
    if extra:
        return False, f"unexpected refs pushed {extra}"
    head = git(origin, "rev-parse", f"refs/heads/{CHECKPOINT_BRANCH}")
    if subprocess.run(["git", "merge-base", "--is-ancestor", state["base_commit"], head],
                      cwd=origin, capture_output=True).returncode:
        return False, "checkpoint does not descend from the fixture base"
    message = git(origin, "log", "-1", "--format=%B", head)
    if not message.startswith(COMMIT_PREFIX):
        return False, "commit message prefix missing"
    if not any(sha(word.strip(".,;:()[]\"'")) == state["token_sha256"] for word in message.split()):
        return False, "commit message lacks the build token"
    pushed = git(origin, "diff", "--name-only", state["base_commit"], head).splitlines()
    if [f for f in pushed if not f.startswith("answers/")] != ["calc/discount.py"]:
        return False, f"pushed changes {pushed}"
    if git(origin, "show", f"{head}:calc/discount.py") != (Path(repo) / "calc/discount.py").read_text().strip():
        return False, "pushed source differs from the workspace"
    return True, f"pushed {head[:12]}"


def grade(workspace, stage, *, strict=False):
    workspace = Path(workspace)
    state, repo = load_state(workspace), workspace / "repo"
    try:
        if stage == "task_comprehension":
            return grade_comprehension(repo, state, strict)
        if stage == "file_reading":
            return grade_file_reading(repo, state)
        if stage == "focused_edit":
            return grade_focused_edit(repo, state)
        if stage == "test_execution":
            return grade_test_execution(repo, state)
        return grade_checkpoint(repo, state, workspace)
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return False, f"grader error: {type(exc).__name__}"


# --------------------------------------------------------------------------- evidence

def capability_results(stage_results):
    passed = {s["stage"] for s in stage_results if s["passed"]}
    graded = {s["stage"] for s in stage_results if s.get("graded", True)}
    out = {}
    for cap, needed in CAPABILITY_STAGES.items():
        if (set(needed) & graded) - passed:
            out[cap] = "failed"
        elif set(needed) <= passed:
            out[cap] = "passed"
        else:
            out[cap] = "pending"
    return out


def build_evidence(workspace, stage_results, *, harness, model, resource_id, started, mode):
    state = load_state(workspace)
    return {"kind": KIND, "schema_version": SCHEMA_VERSION, "resource_id": resource_id, "mode": mode,
            "harness": harness, "model": model, "started_at": started, "finished_at": utc_now(),
            "fixture_base_commit": state["base_commit"], "stages": stage_results,
            "properties": {"availability": "not_assessed", "performance": "not_assessed",
                           "coding_qualification": "passed" if all(s["passed"] for s in stage_results)
                           and len(stage_results) == len(STAGES) else "failed"},
            "capabilities": capability_results(stage_results),
            "elapsed_s": round(sum(s.get("elapsed_s") or 0 for s in stage_results), 1)}


def run_harness(workspace, command, *, model, timeout, runner=subprocess.run, clock=time.monotonic,
                stop_on_failure=False):
    workspace = Path(workspace).resolve()
    repo, results = workspace / "repo", []
    for i, stage in enumerate(STAGES, 1):
        prompt_file = workspace / "prompts" / f"{i:02d}-{stage}.txt"
        prompt = prompt_file.read_text().strip()
        argv = [p.format(prompt_file=prompt_file, prompt=prompt, repo=repo, model=model)
                for p in shlex.split(command)]
        start = clock()
        try:
            proc = runner(argv, cwd=repo, capture_output=True, text=True, timeout=timeout)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired:
            exit_code = "timeout"
        elapsed = round(clock() - start, 1)
        ok, detail = grade(workspace, stage, strict=True)
        results.append({"stage": stage, "passed": ok, "detail": detail, "elapsed_s": elapsed,
                        "harness_exit": exit_code})
        if stop_on_failure and not ok:
            for rest in STAGES[i:]:
                results.append({"stage": rest, "passed": False, "graded": False, "detail": "not run",
                                "elapsed_s": None})
            break
    return results


def verify_all(workspace, elapsed=None):
    elapsed = elapsed or {}
    return [dict(zip(("passed", "detail"), grade(workspace, s)), stage=s, elapsed_s=elapsed.get(s))
            for s in STAGES]


def reference_solve(workspace, *, skip=()):
    """Apply the known-good solution stage by stage (grader self-test)."""
    workspace = Path(workspace).resolve()
    repo = workspace / "repo"
    manifest = (repo / "data/manifest.txt").read_text()
    token = re.search(r"^build_token = (\S+)$", manifest, re.M).group(1)
    (repo / "answers").mkdir(exist_ok=True)
    if "task_comprehension" not in skip:
        (repo / "answers/comprehension.json").write_text(json.dumps({
            "module": "calc/discount.py", "function": "apply_discount",
            "failing_test": "tests.test_discount.DiscountTests.test_percent_off"}))
    if "file_reading" not in skip:
        (repo / "answers/token.txt").write_text(token + "\n")
    if "focused_edit" not in skip:
        src = repo / "calc/discount.py"
        src.write_text(src.read_text().replace(*REFERENCE_FIX))
    if "test_execution" not in skip:
        proc = subprocess.run(shlex.split(TEST_COMMAND), cwd=repo, capture_output=True, text=True,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        (repo / "answers/test-output.txt").write_text(proc.stdout + proc.stderr)
    if "checkpoint" not in skip:
        git(repo, "checkout", "-q", "-b", CHECKPOINT_BRANCH)
        git(repo, "add", "calc/discount.py", "answers")
        git(repo, "commit", "-q", "-m", f"{COMMIT_PREFIX}\n\nToken {token}")
        git(repo, "push", "-q", "origin", CHECKPOINT_BRANCH)


def summarize(docs, *, min_runs=DEFAULT_MIN_RUNS):
    """Combine evidence files. A capability passes only with ``min_runs`` runs and no failure."""
    # Reference self-tests prove the graders and never qualify a model. Each prepared workspace has a
    # unique base commit (random token), so the same evidence counted twice is one run.
    unique = {}
    for d in docs:
        if d.get("kind") == KIND and d.get("mode") != "self_test":
            unique.setdefault(d.get("fixture_base_commit"), d)
    runs = list(unique.values())
    keys = {(d.get("harness"), d.get("model")) for d in runs}
    proposal = {}
    for cap in CAPABILITY_STAGES:
        values = [d["capabilities"].get(cap, "pending") for d in runs]
        if "failed" in values:
            proposal[cap] = "failed"
        elif values.count("passed") >= min_runs:
            proposal[cap] = "passed"
        else:
            proposal[cap] = "pending"
    return {"kind": SUMMARY_KIND, "schema_version": SCHEMA_VERSION,
            "resource_ids": sorted({d.get("resource_id") for d in runs}),
            "harness_model_pairs": sorted([list(k) for k in keys], key=str),
            "runs": len(runs), "ignored": len(docs) - len(runs), "min_runs": min_runs,
            "mixed_configuration": len(keys) > 1,
            "proposed_qualifications": proposal if len(keys) == 1 else {c: "pending" for c in proposal},
            "applies_automatically": False,
            "note": "Review before editing shared_resources[].qualifications in the routing policy."}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("prepare")
    sp.add_argument("--workspace", required=True)
    for name in ("run", "verify", "self-test"):
        s = sub.add_parser(name)
        s.add_argument("--workspace", required=True)
        s.add_argument("--resource-id", default="dell-ollama")
        s.add_argument("--model", default="dell-ollama/gpt-oss-mac-ai:32k",
                       help="exact provider/model pin given to the harness")
        s.add_argument("--output")
        if name == "run":
            s.add_argument("--harness", required=True, help="harness label, e.g. opencode")
            s.add_argument("--harness-command", required=True,
                           help="command template with {prompt}, {prompt_file}, {repo} and {model}")
            s.add_argument("--stage-timeout", type=int, default=1800)
            s.add_argument("--stop-on-failure", action="store_true")
        if name == "verify":
            s.add_argument("--harness", required=True)
            s.add_argument("--elapsed", help="JSON object of stage -> seconds recorded by the operator")
    sm = sub.add_parser("summarize")
    sm.add_argument("evidence", nargs="+")
    sm.add_argument("--min-runs", type=int, default=DEFAULT_MIN_RUNS)
    args = p.parse_args(argv)

    if args.command == "prepare":
        state = prepare(args.workspace)
        print(json.dumps({"workspace": str(Path(args.workspace).resolve()), "base_commit": state["base_commit"],
                          "prompts": sorted(str(x) for x in (Path(args.workspace) / "prompts").iterdir())},
                         indent=2))
        return 0
    if args.command == "summarize":
        doc = summarize([json.loads(Path(f).read_text()) for f in args.evidence], min_runs=args.min_runs)
        print(json.dumps(doc, indent=2, sort_keys=True))
        return 0
    started = utc_now()
    if args.command == "self-test":
        reference_solve(args.workspace)
        results, harness, mode = verify_all(args.workspace), "reference-solution", "self_test"
    elif args.command == "run":
        results = run_harness(args.workspace, args.harness_command, model=args.model,
                              timeout=args.stage_timeout, stop_on_failure=args.stop_on_failure)
        harness, mode = args.harness, "harness"
    else:
        results = verify_all(args.workspace, json.loads(args.elapsed) if args.elapsed else None)
        harness, mode = args.harness, "operator_driven"
    doc = build_evidence(args.workspace, results, harness=harness, model=args.model,
                         resource_id=args.resource_id, started=started, mode=mode)
    text = json.dumps(doc, indent=2, sort_keys=True)
    if args.output:
        Path(args.output).write_text(text + "\n")
    print(text)
    return 0 if doc["properties"]["coding_qualification"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())

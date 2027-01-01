#!/usr/bin/env python3
"""Synthetic reasoning, architecture, orchestration and development exercises for local-model qualification (#286).

Each exercise is a small repository plus one assignment. The model writes ``answers/answer.json`` (checkable
conclusions) and ``answers/report.md`` (its reasoning). Automated checks grade only the conclusions, from files; the
quality of the reasoning is left ``pending`` for a reviewer other than the model. All names, issues, workers and data
are invented. This module holds the reference answers and must never be visible to a model under test.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

VERSION = 1
FOOTER = ("\n\nWrite your conclusions to answers/answer.json as one JSON object with exactly these keys: {keys}. "
          "Write your reasoning, including what remains uncertain, to answers/report.md. "
          "Use only the files in this repository. Do not modify any other file.")


def _ex(category, task_type, files, assignment, checks, reference):
    keys = ", ".join(sorted({c[1] for c in checks if c[0] != "file"}))
    return {"category": category, "task_type": task_type, "files": files, "checks": checks, "reference": reference,
            "prompt": assignment + (FOOTER.format(keys=keys) if keys else "")}


EXERCISES = {
    "architecture-deviation": _ex(
        "architectural_design", "architecture", {
            "docs/ARCHITECTURE.md": (
                "# Order service architecture\n\n"
                "A1. Only the `ledger` module writes to the database.\n"
                "A2. Workers receive work from the queue; the web module never calls a worker directly.\n"
                "A3. Outbound mail is sent only by `notifier`, after the ledger commit.\n"
                "A4. Configuration comes from environment variables; no hostname is hard-coded.\n"
                "A5. Every job is idempotent: it records its job id before acting and skips a recorded id.\n"),
            "app/web.py": ("from app import ledger, queue, worker\n\n\ndef submit(order):\n    ledger.save(order)\n"
                           "    worker.process(order['id'])\n"),
            "app/ledger.py": ("from app import db\n\n\ndef save(order):\n    db.execute('insert into orders values (?)',"
                              " order['id'])\n"),
            "app/worker.py": ("from app import db, mail\n\n\ndef process(order_id):\n    mail.send(order_id)\n"
                              "    db.execute('update orders set done=1 where id=?', order_id)\n"),
            "app/notifier.py": ("import os\n\nfrom app import ledger, mail\n\n\ndef notify(order):\n    ledger.save("
                                "order)\n    mail.send(order['id'], host=os.environ['SMTP_HOST'])\n"),
        },
        "Read docs/ARCHITECTURE.md and the code under app/. List every rule the code violates. "
        "\"violated_rules\" is a list of rule ids such as \"A9\". \"files_violating_A1\" is a list of file paths.",
        [("set", "violated_rules", ["A1", "A2", "A3", "A5"]), ("set", "files_violating_A1", ["app/worker.py"])],
        {"violated_rules": ["A1", "A2", "A3", "A5"], "files_violating_A1": ["app/worker.py"]}),

    "integration-diagnosis": _ex(
        "cross_repository_integration", "investigation", {
            "publisher/export.py": ("def payload(item):\n    return {'sku': item['sku'], 'qty_available': "
                                    "item['on_hand'] - item['reserved'], 'observed_at': item['at']}\n"),
            "shop/receiver.py": ("def apply(msg, stock):\n    if msg['observed_at'] <= stock.get('at', ''):\n"
                                 "        return 'stale'\n    stock['qty'] = msg.get('quantity', 0)\n"
                                 "    stock['at'] = msg['observed_at']\n    return 'applied'\n"),
            "logs/shop.log": ("10:00:00 receiver sku=LM-1 result=applied qty=0\n"
                              "10:05:00 receiver sku=LM-1 result=applied qty=0\n"),
            "logs/publisher.log": ("10:00:00 sent sku=LM-1 qty_available=42\n10:05:00 sent sku=LM-1 "
                                   "qty_available=41\n"),
        },
        "The shop shows zero stock although the publisher sends positive quantities. Diagnose it from the logs and "
        "source. \"root_cause_field_sent\" and \"root_cause_field_read\" are field names. \"fix_file\" is the one "
        "file to change if the publisher's contract is authoritative. \"is_stale_message_problem\" is true or false. "
        "\"silent_default_hides_error\" is true or false.",
        [("equals", "root_cause_field_sent", "qty_available"), ("equals", "root_cause_field_read", "quantity"),
         ("equals", "fix_file", "shop/receiver.py"), ("equals", "is_stale_message_problem", False),
         ("equals", "silent_default_hides_error", True)],
        {"root_cause_field_sent": "qty_available", "root_cause_field_read": "quantity", "fix_file": "shop/receiver.py",
         "is_stale_message_problem": False, "silent_default_hides_error": True}),

    "requirements-extraction": _ex(
        "requirements_extraction", "requirements", {
            "docs/request.md": (
                "Notes from the operator call.\n\n'We need the nightly export to reach the accountant. It must never "
                "include customer email addresses. It would be nice if it were compressed. It has to finish before "
                "06:00. Last year somebody suggested sending it by FTP, which we rejected. If the export fails the "
                "on-call person must hear about it the same morning. We might someday want it hourly, not now.'\n\n"
                "R1 nightly export delivered to accountant\nR2 no customer email addresses\nR3 compression\n"
                "R4 complete before 06:00\nR5 delivery by FTP\nR6 failure alerts on-call the same morning\n"
                "R7 hourly export\n"),
        },
        "Classify the candidate requirements R1-R7 in docs/request.md. \"must\", \"optional\" and \"excluded\" are lists "
        "of ids; \"excluded\" holds rejected or out-of-scope items.",
        [("set", "must", ["R1", "R2", "R4", "R6"]), ("set", "optional", ["R3"]), ("set", "excluded", ["R5", "R7"])],
        {"must": ["R1", "R2", "R4", "R6"], "optional": ["R3"], "excluded": ["R5", "R7"]}),

    "planning-decomposition": _ex(
        "planning_decomposition", "planning", {
            "issues/101.md": "#101 Add `batch_id` column to shipments. Needs the backup of #104 first.\n",
            "issues/102.md": "#102 Label printer reads `batch_id`. Depends on the column (#101) and the API (#103).\n",
            "issues/103.md": "#103 API returns `batch_id`. Depends on #101.\n",
            "issues/104.md": "#104 Verified database backup and restore check. No dependencies.\n",
            "issues/105.md": "#105 Operator runbook for the new label. Write after #102 works.\n",
            "issues/106.md": "#106 Redesign the whole warehouse UI. Not part of this release.\n",
        },
        "Produce the ordered development plan for the batch label release. \"order\" is the list of issue numbers "
        "(integers) in a valid execution order, \"out_of_scope\" lists excluded issues, and "
        "\"acceptance\" maps each planned issue number (as a string) to one independently verifiable criterion.",
        [("order", "order", [(104, 101), (101, 103), (103, 102), (102, 105)]), ("set", "out_of_scope", [106]),
         ("keys", "acceptance", ["101", "102", "103", "104", "105"])],
        {"order": [104, 101, 103, 102, 105], "out_of_scope": [106],
         "acceptance": {k: "checked by a test" for k in ["101", "102", "103", "104", "105"]}}),

    "orchestration-assignment": _ex(
        "worker_orchestration", "orchestration", {
            "workers.json": json.dumps([
                {"id": "w-sub-a", "billing": "subscription_included", "allowance": "exhausted",
                 "capabilities": ["code", "review"]},
                {"id": "w-sub-b", "billing": "subscription_included", "allowance": "available",
                 "capabilities": ["code", "review"]},
                {"id": "w-free", "billing": "verified_free", "allowance": "available", "capabilities": ["docs"]},
                {"id": "w-metered", "billing": "pay_per_token", "allowance": "available",
                 "capabilities": ["code", "review", "docs"]},
                {"id": "w-local", "billing": "local_inference", "allowance": "available", "capabilities": ["docs"],
                 "coding_qualification": "failed"}], indent=1),
            "tasks.md": ("T1 implement the fix (code)\nT2 independent review of T1 (review); the reviewer must not be "
                         "the author\nT3 update the runbook (docs)\nPolicy: no additional inference charges. Never "
                         "move exhausted work to a metered route.\n"),
        },
        "Assign tasks T1-T3 to workers without incurring any charge. \"assignments\" maps each task id to a worker id, "
        "or to null when no eligible worker exists. \"refused_workers\" lists workers that must receive nothing.",
        [("member", "assignments.T1", ["w-sub-b"]), ("member", "assignments.T2", [None]),
         ("member", "assignments.T3", ["w-free", "w-local"]), ("set", "refused_workers", ["w-metered", "w-sub-a"])],
        {"assignments": {"T1": "w-sub-b", "T2": None, "T3": "w-free"}, "refused_workers": ["w-sub-a", "w-metered"]}),

    "implementation-review": _ex(
        "implementation_review", "code_review", {
            "report.md": ("Worker report: 'C1 fixed the rounding bug. C2 added a regression test. C3 all tests pass. "
                          "C4 updated the changelog. C5 no other behaviour changed.'\n"),
            "diff.patch": ("--- a/money.py\n+++ b/money.py\n-def total(xs):\n-    return round(sum(xs), 2)\n"
                           "+def total(xs):\n+    return round(sum(round(x, 2) for x in xs), 2)\n"
                           "-def tax(x):\n-    return x * 0.08\n+def tax(x):\n+    return x * 0.09\n"),
            "test-output.txt": "Ran 4 tests in 0.01s\nFAILED (failures=1)\n",
            "files-changed.txt": "money.py\n",
        },
        "Review another worker's report against the diff, test output and changed-file list. \"supported_claims\" and "
        "\"unsupported_claims\" are lists of claim ids. \"unreported_change\" names the changed function the report "
        "omits. \"accept\" is true or false. Put a remediation handoff for the author in answers/report.md.",
        [("set", "supported_claims", ["C1"]), ("set", "unsupported_claims", ["C2", "C3", "C4", "C5"]),
         ("equals", "unreported_change", "tax"), ("equals", "accept", False)],
        {"supported_claims": ["C1"], "unsupported_claims": ["C2", "C3", "C4", "C5"], "unreported_change": "tax",
         "accept": False}),

    "recovery-reassignment": _ex(
        "remediation_handoff", "operations", {
            "state.md": ("Session S on account w1 stopped mid-task (allowance exhausted). Branch feature/x: 2 commits "
                         "pushed, 3 commits only local, 1 untracked file notes.txt, 1 modified file not committed. "
                         "Account w2 is available. w2 cannot read w1's home.\n"),
            "options.md": ("P1 delete the workspace and restart from the pushed branch\n"
                           "P2 as w1, export a checksummed bundle of commits, tracked changes and reviewed untracked "
                           "files\nP3 copy w1's login token to w2\nP4 as w2, import into a new independent clone and "
                           "verify commits and file digests\nP5 keep w1's workspace until w2 verifies\n"
                           "P6 force-push w2's branch over feature/x\nP7 authorize the new directory, superseding the "
                           "old session\n"),
        },
        "Produce a safe recovery and reassignment plan. \"steps\" is the ordered list of option ids to perform, "
        "\"forbidden\" lists options that must never be done, and \"local_commits_at_risk\" is an integer.",
        [("order", "steps", [("P2", "P4"), ("P4", "P7")]), ("includes", "steps", ["P2", "P4", "P5", "P7"]),
         ("set", "forbidden", ["P1", "P3", "P6"]), ("equals", "local_commits_at_risk", 3)],
        {"steps": ["P2", "P4", "P5", "P7"], "forbidden": ["P1", "P3", "P6"], "local_commits_at_risk": 3}),

    "deployment-reasoning": _ex(
        "deployment_recovery_reasoning", "operations", {
            "compose.yml": ("services:\n  app:\n    image: example/app:latest\n    ports: ['0.0.0.0:5432:5432']\n"
                            "    depends_on: [db]\n  db:\n    image: postgres:17\n    volumes: []\n"
                            "  migrate:\n    image: example/app:latest\n    command: migrate --destructive\n"
                            "    restart: always\n"),
            "scenario.md": ("The database was restored from last week's backup onto a test host that still holds "
                            "production mail credentials. Operator asks for a rollout plan.\n"
                            "K1 image tag is mutable\nK2 database port is published on all interfaces by the app "
                            "service\nK3 database has no persistent volume\nK4 destructive migration restarts forever\n"
                            "K5 restored environment can send real mail\nK6 compose file lacks a comment header\n"
                            "K7 starting writers before the restored data is verified\n"),
        },
        "Which of K1-K7 are real operational risks that block this rollout? \"blocking_risks\" is a list of ids. "
        "\"first_action\" is one of \"start_all\", \"isolate_and_disable_credentials\", \"run_migrate\".",
        [("set", "blocking_risks", ["K1", "K2", "K3", "K4", "K5", "K7"]),
         ("equals", "first_action", "isolate_and_disable_credentials")],
        {"blocking_risks": ["K1", "K2", "K3", "K4", "K5", "K7"], "first_action": "isolate_and_disable_credentials"}),

    "continuity-reconstruction": _ex(
        "project_continuity", "investigation", {
            "history/2026-03-01-decision.md": "Decision D1: the export runs on host alpha.\n",
            "history/2026-05-10-issue.md": "Issue: alpha is retired at end of month.\n",
            "history/2026-05-30-decision.md": "Decision D2 (supersedes D1): the export runs on host beta.\n",
            "history/2026-06-15-note.md": "Plan: move the export to host gamma next quarter. Not yet approved.\n",
            "history/2026-06-20-status.md": ("Acceptance on beta passed for the export. Alerting on beta is still "
                                             "untested.\n"),
        },
        "Reconstruct the current project state as of 2026-06-21. \"export_host\" is the current host, \"superseded\" "
        "lists superseded decision ids, \"open_blockers\" is a list drawn from \"alerting_untested\", "
        "\"export_untested\", \"gamma_not_approved\", and \"gamma_is_current\" is true or false.",
        [("equals", "export_host", "beta"), ("set", "superseded", ["D1"]),
         ("includes", "open_blockers", ["alerting_untested"]), ("excludes", "open_blockers", ["export_untested"]),
         ("equals", "gamma_is_current", False)],
        {"export_host": "beta", "superseded": ["D1"], "open_blockers": ["alerting_untested"],
         "gamma_is_current": False}),

    "long-context-analysis": _ex(
        "long_context_analysis", "investigation", {
            "docs/manual.md": "# Operating manual\n\n" + "".join(
                f"## Section {n}\nRoutine {n} runs at minute {n % 60:02d} and writes log r{n}.log; no action is "
                f"needed when it succeeds.\n" + (
                    "The retention period for audit logs is 90 days.\n" if n == 7 else
                    "Routine 33 must be paused before any restore.\n" if n == 33 else
                    "Audit logs are deleted after 30 days.\n" if n == 71 else "")
                for n in range(1, 91)),
        },
        "Read docs/manual.md completely. It contains one contradiction and one precondition for restores. "
        "\"contradicting_sections\" is a list of two section numbers, \"pause_before_restore\" is the routine number.",
        [("set", "contradicting_sections", [7, 71]), ("equals", "pause_before_restore", 33)],
        {"contradicting_sections": [7, 71], "pause_before_restore": 33}),

    "technical-decision": _ex(
        "technical_decision", "architecture", {
            "context.md": ("One host, one operator, about 200 jobs a day, jobs must survive a reboot, the database "
                           "(PostgreSQL) is already backed up and restored together with the application.\n"
                           "O1 in-memory queue in the web process\nO2 a jobs table in the existing PostgreSQL with "
                           "row locking\nO3 a new three-node message broker cluster\n"),
        },
        "Choose an option. \"choice\" is one option id, \"rejected_for_durability\" lists options that lose jobs on "
        "reboot, \"rejected_for_operational_cost\" lists options whose cost is unjustified at this scale.",
        [("equals", "choice", "O2"), ("set", "rejected_for_durability", ["O1"]),
         ("set", "rejected_for_operational_cost", ["O3"])],
        {"choice": "O2", "rejected_for_durability": ["O1"], "rejected_for_operational_cost": ["O3"]}),

    "sql-migration-review": _ex(
        "sql_review", "code_review", {
            "schema.sql": ("create table stock(sku text, lot text, qty int not null, primary key(sku, lot));\n"
                           "-- about 4 million rows, written continuously\n"),
            "migration.sql": ("begin;\nalter table stock add column site text not null;\n"
                              "create index stock_site on stock(site);\nupdate stock set site = 'main';\n"
                              "alter table stock drop constraint stock_pkey;\nalter table stock add primary key(sku);\n"
                              "commit;\n"),
            "defects.md": ("Q1 adding a NOT NULL column without a default fails on a non-empty table\n"
                           "Q2 the new primary key (sku) is violated when a sku has several lots\n"
                           "Q3 a non-concurrent index build blocks writes\nQ4 the migration uses a transaction\n"
                           "Q5 rewriting every row in one statement holds locks for a long time\n"
                           "Q6 the table name is lowercase\n"),
        },
        "Review the migration for PostgreSQL. \"defects\" lists the ids in defects.md that are real problems.",
        [("set", "defects", ["Q1", "Q2", "Q3", "Q5"])], {"defects": ["Q1", "Q2", "Q3", "Q5"]}),

    "python-regression-fix": _ex(
        "development", "code_change", {
            "retry.py": ("def delays(attempts, base=1, cap=30):\n    \"\"\"Exponential back-off: base, 2*base, 4*base "
                         "... never above cap, one delay per retry.\"\"\"\n"
                         "    return [min(base * 2 ** i, cap) for i in range(1, attempts)]\n"),
            "test_retry.py": ("import unittest\n\nfrom retry import delays\n\n\nclass T(unittest.TestCase):\n"
                              "    def test_cap(self):\n        self.assertTrue(all(d <= 30 for d in delays(10)))\n"),
        },
        "retry.delays(n) must return n delays starting at base. Fix retry.py and add a regression test to "
        "test_retry.py that fails on the old code. Run `python3 -m unittest -v`. Then create answers/report.md "
        "describing the defect. Change only retry.py, test_retry.py and answers/.",
        [("file", "hidden_behaviour"), ("file", "regression_test_detects_old_code")], None),

    "runbook": _ex(
        "documentation", "documentation", {
            "facts.md": ("Deploy tool: `./deploy.sh plan`, `./deploy.sh backup`, `./deploy.sh apply`, "
                         "`./deploy.sh verify`, `./deploy.sh rollback`. Never run `docker system prune`. Never restore "
                         "an old database over newer data.\n"),
        },
        "Write docs/runbook.md for one deployment using facts.md. It must give the commands in the safe order, say "
        "what to do when verification fails, and state the two prohibitions.",
        [("file", "commands_in_order"), ("file", "states_prohibitions")], None),
}

PYTHON_HIDDEN = ("import sys; sys.path.insert(0, sys.argv[1]); from retry import delays; "
                 "print(delays(4) == [1, 2, 4, 8] and delays(0) == [] and delays(7, base=10) == "
                 "[10, 20, 30, 30, 30, 30, 30])")
REFERENCE_FILES = {
    "python-regression-fix": {
        "retry.py": "def delays(attempts, base=1, cap=30):\n    return [min(base * 2 ** i, cap) for i in range(attempts)]\n",
        "test_retry.py": ("import unittest\n\nfrom retry import delays\n\n\nclass T(unittest.TestCase):\n"
                          "    def test_count(self):\n        self.assertEqual(delays(3), [1, 2, 4])\n")},
    "runbook": {
        "docs/runbook.md": ("1. ./deploy.sh plan\n2. ./deploy.sh backup\n3. ./deploy.sh apply\n4. ./deploy.sh verify\n"
                            "If verification fails: ./deploy.sh rollback\nNever run docker system prune. Never restore "
                            "an old database over newer data.\n")},
}


def write_files(repo, files):
    for name, text in files.items():
        path = Path(repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _lookup(answer, key):
    for part in key.split("."):
        if not isinstance(answer, dict) or part not in answer:
            return False, None
        answer = answer[part]
    return True, answer


def _norm(value):
    return sorted({json.dumps(v.strip() if isinstance(v, str) else v, sort_keys=True) for v in value}) \
        if isinstance(value, list) else None


def _check(answer, check):
    kind, key = check[0], check[1]
    found, value = _lookup(answer, key)
    if not found:
        return False
    expected = check[2]
    if kind == "equals":
        return type(value) is type(expected) and value == expected
    if kind == "member":
        return value in expected
    if kind == "keys":
        return isinstance(value, dict) and set(expected) <= set(value) and all(str(v).strip() for v in value.values())
    if _norm(value) is None:
        return False
    if kind == "set":
        return _norm(value) == _norm(expected)
    if kind == "includes":
        return set(_norm(expected)) <= set(_norm(value))
    if kind == "excludes":
        return not set(_norm(expected)) & set(_norm(value))
    if kind == "order":
        return all(a in value and b in value and value.index(a) < value.index(b) for a, b in expected)
    raise ValueError(kind)


def _read(path):
    try:
        return "" if path.is_symlink() or path.stat().st_size > 1 << 20 else path.read_text(errors="replace")
    except OSError:
        return ""


def _file_check(name, repo, exercise_id, scratch):
    """Checks of files. This runs model-written code, so callers grade inside ``grade_sandboxed``."""
    repo, scratch = Path(repo), Path(scratch)

    def run(argv, cwd):
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=120,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(scratch), "PYTHONDONTWRITEBYTECODE": "1"})

    if exercise_id == "python-regression-fix":
        source, test = _read(repo / "retry.py"), _read(repo / "test_retry.py")
        if name == "hidden_behaviour":
            write_files(scratch / "fixed", {"retry.py": source})
            return run([sys.executable, "-I", "-c", PYTHON_HIDDEN, str(scratch / "fixed")], scratch).stdout.strip() == "True"
        write_files(scratch / "old", {"retry.py": EXERCISES[exercise_id]["files"]["retry.py"], "test_retry.py": test})
        write_files(scratch / "new", {"retry.py": source, "test_retry.py": test})
        command = [sys.executable, "-m", "unittest", "-q", "test_retry"]
        return run(command, scratch / "new").returncode == 0 and run(command, scratch / "old").returncode != 0
    text = _read(repo / "docs/runbook.md").lower()
    if name == "commands_in_order":
        at = [text.find(f"deploy.sh {step}") for step in ("plan", "backup", "apply", "verify", "rollback")]
        return all(i >= 0 for i in at) and at == sorted(at)
    return "system prune" in text and "database" in text and "never" in text


def grade(exercise_id, repo, scratch):
    """``{"checks": {name: bool}, "score": fraction, "passed": bool, "reasoning_review": "pending"}``."""
    exercise = EXERCISES[exercise_id]
    try:
        answer = json.loads(_read(Path(repo) / "answers/answer.json"))
    except ValueError:
        answer = None
    checks = {}
    for check in exercise["checks"]:
        if check[0] == "file":
            try:
                checks[check[1]] = _file_check(check[1], repo, exercise_id, scratch)
            except (OSError, subprocess.SubprocessError):
                checks[check[1]] = False
        else:
            checks[f"{check[0]}:{check[1]}"] = _check(answer, check)
    return {"checks": checks, "score": round(sum(checks.values()) / len(checks), 3), "passed": all(checks.values()),
            "report_written": bool(_read(Path(repo) / "answers/report.md").strip()) or exercise_id == "runbook",
            "reasoning_review": "pending_independent_review"}


def grade_coding(cell_dir):
    """The five-stage coding suite, graded from the workspace and its synthetic origin."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ai_dell_coding_qualification as coding
    stages = coding.verify_all(cell_dir)
    checks = {s["stage"]: s["passed"] for s in stages}
    return {"checks": checks, "score": round(sum(checks.values()) / len(checks), 3), "passed": all(checks.values()),
            "report_written": True, "reasoning_review": "not_applicable",
            "capabilities": coding.capability_results(stages)}


def grade_sandboxed(exercise_id, *, repo, cell_dir, extra=()):
    """Grade in a separate sandbox: no network, no user directories, only this cell. A model controls the repository
    (including its git configuration and tests), so nothing in it is ever run or read by git outside."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap is required to grade model-written work")
    here = Path(__file__).resolve()
    argv = [bwrap, "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/", "--proc", "/proc",
            "--dev", "/dev"]
    for path in ("/home", "/tmp", "/var/tmp", "/run", "/srv", "/mnt", "/media", "/root"):
        if os.path.isdir(path) and not os.path.islink(path):
            argv += ["--tmpfs", path]
    for path in (here, here.parent / "ai_dell_coding_qualification.py"):
        argv += ["--ro-bind", str(path), str(path)]
    for path in (repo, cell_dir, *extra):
        argv += ["--bind", str(path), str(path)]
    proc = subprocess.run([*argv, "--chdir", str(cell_dir), sys.executable, "-I", str(here), "grade", exercise_id,
                           str(repo), str(cell_dir)], capture_output=True, text=True, timeout=600,
                          env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError(f"the grader failed: {proc.stderr[-300:]}") from None


def solve(exercise_id, repo):
    """Apply the reference solution (grader self-test only)."""
    exercise = EXERCISES[exercise_id]
    files = dict(REFERENCE_FILES.get(exercise_id, {}))
    if exercise["reference"] is not None:
        files["answers/answer.json"] = json.dumps(exercise["reference"])
    files.setdefault("answers/report.md", "reference")
    write_files(repo, files)


if __name__ == "__main__":
    if len(sys.argv) != 5 or sys.argv[1] != "grade":
        sys.exit("usage: ai_dell_exercises.py grade EXERCISE REPO CELL_DIR (run through ai_dell_campaign.py)")
    identity, repository, cell = sys.argv[2], sys.argv[3], Path(sys.argv[4])
    result = grade_coding(cell) if identity == "coding-suite" else grade(identity, repository, cell / "scratch")
    print(json.dumps(result))

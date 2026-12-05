"""Deterministic contracts for assignment plans, scheduling and scoped workspaces."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from mac_ai.objectives import (
    DevelopmentObjective, ObjectiveError, changed_files, create_scoped_workspace,
    create_text_patch, plan_ready_batch, schedule_preview,
)


SHA = "a" * 40
BENEFICIARY = "rooted-psyche"


def resource(resource_id, quota, *, capabilities=None, concurrency=1, billing="local", qualified=True):
    return {"id":resource_id,"execution_agent":"opencode","inference_provider":"ollama",
            "model":"local-model","execution_location":"dell-windows","auth_profile":"default",
            "quota_domain":quota,"max_concurrency":concurrency,"billing":billing,
            "eligible_beneficiaries":[BENEFICIARY],"capabilities":capabilities or ["text","shell","scoped-edit","validation"],
            "qualified":qualified}


def assignment(aid, resource_id, write, *, read=None, deps=None, requests=1, tokens=100,
               unknown=False, capabilities=None):
    return {"id":aid,"prompt":f"Implement synthetic assignment {aid}","resource_id":resource_id,
            "beneficiary":BENEFICIARY,"depends_on":deps or [],"read_scopes":read or [],"write_scopes":write,
            "acceptance_criteria":[f"{aid} is complete"],"deliverables":[f"{aid} patch"],"validation":[],
            "capabilities":capabilities or ["scoped-edit"],"request_budget":requests,"token_budget":tokens,
            "allow_unknown_allowance":unknown}


def plan(repository, assignments=None, resources=None, quotas=None, *, order=None):
    assignments = assignments or [assignment("docs", "dell-ollama", ["docs/guide.md"]),
                                 assignment("tests", "codex-rooted", ["tests/test_feature.py"])]
    resources = resources or [resource("dell-ollama", "dell-local", concurrency=1),
                              resource("codex-rooted", "rooted-chatgpt", billing="included-subscription")]
    quotas = quotas or [{"id":"dell-local","allowance_state":"not-applicable","request_limit":None,"token_limit":None},
                        {"id":"rooted-chatgpt","allowance_state":"verified","request_limit":10,"token_limit":1000,"observed_at":"2026-12-05T00:00:00Z"}]
    return DevelopmentObjective.from_dict({
        "objective_id":"orgworks-synthetic","repository":str(repository),"baseline_revision":SHA,
        "handoff":"Implement a synthetic OrgWorks change.","beneficiary":BENEFICIARY,
        "disclosure_authorized":True,"acceptance_criteria":["all assignments validate"],
        "deadline_seconds":1800,"request_budget":10,"token_budget":1000,"max_concurrency":3,
        "resources":resources,"quota_domains":quotas,"assignments":assignments,
        "integration_order":order or [item["id"] for item in assignments],
    })


class ObjectiveSchedulingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        subprocess.run(["git","-C",str(self.repo),"init","-q"],check=True)
        (self.repo / "docs").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "docs/guide.md").write_text("original guide\n")
        (self.repo / "tests/test_feature.py").write_text("assert True\n")
        (self.repo / "secret.txt").write_text("do not export\n")
        subprocess.run(["git","-C",str(self.repo),"add","."],check=True)
        subprocess.run(["git","-C",str(self.repo),"-c","user.name=Test","-c","user.email=test@example.invalid","commit","-qm","baseline"],check=True)
        global SHA
        SHA = subprocess.check_output(["git","-C",str(self.repo),"rev-parse","HEAD"],text=True).strip()

    def test_independent_assignments_schedule_together_but_dell_is_serial(self):
        assignments = [assignment("dell-one","dell-ollama",["docs/guide.md"]),
                       assignment("dell-two","dell-ollama",["docs/second.md"]),
                       assignment("codex-one","codex-rooted",["tests/test_feature.py"])]
        obj = plan(self.repo, assignments=assignments, order=["dell-one","dell-two","codex-one"])
        self.assertEqual(schedule_preview(obj), [["dell-one","codex-one"],["dell-two"]])

    def test_dependencies_wait_for_validated_prerequisite(self):
        assignments = [assignment("base","dell-ollama",["docs/base.md"]),
                       assignment("followup","codex-rooted",["tests/followup.py"],deps=["base"])]
        obj = plan(self.repo, assignments=assignments, order=["base","followup"])
        batch = plan_ready_batch(obj)
        self.assertEqual(batch["ready"],["base"])
        self.assertEqual(batch["waiting"],{"followup":"dependency-pending"})
        next_batch = plan_ready_batch(obj,{"base":"succeeded","followup":"pending"})
        self.assertEqual(next_batch["ready"],["followup"])

    def test_shared_quota_domain_reservations_are_aggregate(self):
        resources = [resource("worker-a","same-domain",billing="included-subscription"),
                     resource("worker-b","same-domain",billing="included-subscription")]
        quotas = [{"id":"same-domain","allowance_state":"verified","request_limit":3,"token_limit":250}]
        assignments = [assignment("a","worker-a",["docs/a.md"],requests=2,tokens=100),
                       assignment("b","worker-b",["tests/b.py"],requests=2,tokens=100)]
        obj = plan(self.repo,assignments=assignments,resources=resources,quotas=quotas)
        batch = plan_ready_batch(obj)
        self.assertEqual(batch["ready"],["a"])
        self.assertEqual(batch["waiting"]["b"],"shared-quota-request-limit")
        resumed = plan_ready_batch(obj,{"a":"succeeded","b":"pending"},reserved_requests=2,
                                   reserved_tokens=100,quota_reserved={"same-domain":{"requests":2,"tokens":100}})
        self.assertEqual(resumed["ready"],[])
        self.assertEqual(resumed["waiting"]["b"],"shared-quota-request-limit")

    def test_unknown_allowance_stays_blocked_without_explicit_approval(self):
        resources = [resource("chatgpt","unknown-domain",billing="included-subscription")]
        quotas = [{"id":"unknown-domain","allowance_state":"unknown","request_limit":None,"token_limit":None}]
        obj = plan(self.repo,assignments=[assignment("work","chatgpt",["docs/work.md"])],resources=resources,quotas=quotas)
        batch = plan_ready_batch(obj)
        self.assertEqual(batch["ready"],[])
        self.assertEqual(batch["waiting"]["work"],"allowance-unknown-needs-explicit-approval")

    def test_overlapping_write_scopes_need_dependency_order(self):
        assignments = [assignment("parent","dell-ollama",["docs"]),
                       assignment("child","codex-rooted",["docs/guide.md"])]
        with self.assertRaisesRegex(ObjectiveError,"overlapping write scopes"):
            plan(self.repo,assignments=assignments)
        assignments[1]["depends_on"]=["parent"]
        obj = plan(self.repo,assignments=assignments,order=["parent","child"])
        self.assertEqual(schedule_preview(obj),[["parent"],["child"]])

    def test_dell_concurrency_above_one_requires_measurement(self):
        with self.assertRaisesRegex(ObjectiveError,"measured capacity evidence"):
            plan(self.repo,resources=[resource("dell-ollama","local",concurrency=2)])


class ScopedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        subprocess.run(["git","-C",str(self.repo),"init","-q"],check=True)
        (self.repo / "src").mkdir()
        (self.repo / "docs").mkdir()
        (self.repo / "src/module.py").write_text("value = 1\n")
        (self.repo / "docs/readme.md").write_text("docs\n")
        (self.repo / "private.txt").write_text("private\n")
        subprocess.run(["git","-C",str(self.repo),"add","."],check=True)
        subprocess.run(["git","-C",str(self.repo),"-c","user.name=Test","-c","user.email=test@example.invalid","commit","-qm","baseline"],check=True)
        self.sha = subprocess.check_output(["git","-C",str(self.repo),"rev-parse","HEAD"],text=True).strip()

    def test_workspace_exports_only_scoped_source_without_git_metadata(self):
        parent = self.root / "private-workspaces"
        parent.mkdir(mode=0o700)
        before = (self.repo / "src/module.py").read_text()
        first = create_scoped_workspace(self.repo,self.sha,["src/module.py"],["src/module.py"],parent / "worker-one")
        second = create_scoped_workspace(self.repo,self.sha,["docs"],["docs/new.md"],parent / "worker-two")
        self.assertEqual(set(p.relative_to(first.path).as_posix() for p in first.path.rglob("*" ) if p.is_file()),{"src/module.py"})
        self.assertFalse((first.path / ".git").exists())
        self.assertFalse((first.path / "private.txt").exists())
        self.assertFalse((first.path / "docs").exists())
        self.assertNotEqual(first.path,second.path)
        (first.path / "src/module.py").write_text("value = 2\n")
        (first.path / "src/new.py").write_text("new = True\n")
        changes = changed_files(first,["src"])
        self.assertEqual(set(changes),{"src/module.py","src/new.py"})
        patch = create_text_patch(first,changes)
        self.assertIn("+value = 2",patch)
        self.assertIn("new.py",patch)
        self.assertEqual((self.repo / "src/module.py").read_text(),before)

    def test_out_of_scope_edits_and_symlinks_are_rejected(self):
        parent = self.root / "private-workspaces"
        parent.mkdir(mode=0o700)
        workspace = create_scoped_workspace(self.repo,self.sha,["src/module.py"],["src/module.py"],parent / "worker")
        (workspace.path / "docs").mkdir()
        (workspace.path / "docs/outside.md").write_text("outside\n")
        with self.assertRaisesRegex(ObjectiveError,"outside approved write scopes"):
            changed_files(workspace,["src/module.py"])
        (workspace.path / "docs/outside.md").unlink()
        (workspace.path / "bad-link").symlink_to(self.repo / "private.txt")
        with self.assertRaisesRegex(ObjectiveError,"symlink"):
            changed_files(workspace,["src/module.py"])


if __name__ == "__main__":
    unittest.main()

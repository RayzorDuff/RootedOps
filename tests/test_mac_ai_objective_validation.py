"""Parent-run bounded validation and iteration regressions."""
import sys
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
from mac_ai.objectives import prepare_objective, progress_report
from mac_ai.objective_validation import MAX_ITERATIONS, MAX_RESULT_BYTES, run_approved_command, run_iterative_objective, validate_command_registry
from test_mac_ai_objectives import assignment, plan, resource


class ObjectiveValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "module.txt").write_text("baseline\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline"], check=True)
        import test_mac_ai_objectives
        test_mac_ai_objectives.SHA = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        self.resource = resource("worker", "local")
        self.command = ["/usr/bin/python3", "-c", "import pathlib,sys; p=pathlib.Path(sys.argv[1])/'module.txt'; sys.exit(0 if p.read_text().strip() == 'ready' else 1)", "{workspace}"]

    def test_registry_rejects_unresolved_or_unsafe_argv(self):
        with self.assertRaisesRegex(Exception, "Unsupported placeholder"):
            validate_command_registry({"check": ["python", "{unknown}"]})
        with self.assertRaisesRegex(Exception, "Invalid argv"):
            validate_command_registry({"check": ["python", ""]})

    def test_approved_command_uses_exact_registry_and_redacts_output(self):
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        workspace = self.root / "workspace"
        workspace.mkdir(mode=0o700)
        result = run_approved_command("check", {"check": ["/usr/bin/python3", "-c", "print('token=secret-value')"]},
                                      workspace=workspace, evidence=evidence, deadline=10**12)
        self.assertEqual(result["status"], "passed")
        self.assertNotIn("secret-value", result["output"])

    def test_validation_timeout_and_output_are_bounded(self):
        evidence = self.root / "evidence"
        evidence.mkdir(mode=0o700)
        workspace = self.root / "workspace"
        workspace.mkdir(mode=0o700)
        timed = run_approved_command("slow", {"slow": ["/usr/bin/python3", "-c", "import time; time.sleep(5)"]},
                                     workspace=workspace, evidence=evidence, deadline=10**12, timeout_seconds=1)
        self.assertEqual(timed["status"], "timeout")
        noisy = run_approved_command("noisy", {"noisy": ["/usr/bin/python3", "-c", "print('x'*2000000)"]},
                                     workspace=workspace, evidence=evidence, deadline=10**12)
        self.assertEqual(noisy["status"], "output-limit")
        self.assertLessEqual(len(noisy["output"].encode()), MAX_RESULT_BYTES + 32)

    def test_failed_validation_is_fed_back_and_retried_with_checkpoints(self):
        item = assignment("feature", "worker", ["module.txt"], read=["module.txt"])
        item["validation"] = ["check"]
        obj = plan(self.repo, assignments=[item], resources=[self.resource],
                   quotas=[{"id":"local","allowance_state":"not-applicable","request_limit":None,"token_limit":None}])
        root = self.root / "objective"
        root.mkdir(mode=0o700)
        manifest = prepare_objective(obj, root)
        prompts = []
        calls = 0

        def worker(_resource, assignment_value, workspace, _evidence, _cancel, _deadline):
            nonlocal calls
            calls += 1
            prompts.append(assignment_value.prompt)
            if calls == 2:
                (Path(workspace) / "module.txt").write_text("ready\n")
            return {"status": "completed", "receipt_ref": f"worker-attempt-{calls}"}

        result = run_iterative_objective(obj, manifest, {"worker": worker}, {"check": self.command}, max_iterations=3)
        self.assertEqual(calls, 2)
        self.assertIn("Parent validation findings", prompts[1])
        self.assertEqual(result["validated"], ["feature"])
        self.assertEqual(progress_report(manifest)["assignments"]["feature"], "validated")
        checkpoints = list((root / ".parent-validation/feature/checkpoints").glob("iteration-*/snapshot.json"))
        self.assertEqual(len(checkpoints), 2)

    def test_iteration_limit_is_hard_bounded(self):
        item = assignment("feature", "worker", ["module.txt"], read=["module.txt"])
        item["validation"] = ["check"]
        obj = plan(self.repo, assignments=[item], resources=[self.resource],
                   quotas=[{"id":"local","allowance_state":"not-applicable","request_limit":None,"token_limit":None}])
        root = self.root / "objective"
        root.mkdir(mode=0o700)
        manifest = prepare_objective(obj, root)
        with self.assertRaisesRegex(Exception, "max_iterations"):
            run_iterative_objective(obj, manifest, {"worker": lambda *_: {"status":"completed"}},
                                    {"check":self.command}, max_iterations=MAX_ITERATIONS + 1)


if __name__ == "__main__":
    unittest.main()

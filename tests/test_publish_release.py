"""Release publication against a synthetic repository and an in-memory GitHub. Nothing leaves the machine."""
import contextlib
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("publish_release", ROOT / "scripts/publish_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
REPO = "RayzorDuff/MushroomProcess"
NOW = datetime.now(timezone.utc)


class FakeGitHub:
    def __init__(self, commit):
        self.commit, self.writes, self.fail_on = commit, [], ""
        self.refs, self.tags, self.releases, self.other = {}, {}, [], {}
        self.compare = "identical"
        config = json.loads((ROOT / release.CONFIG).read_text())
        self.runs = [self.run(i, name) for i, name in enumerate(config["repositories"][REPO]["qualification"])]
        self.jobs = {}

    def run(self, number, workflow, **changes):
        return {"id": number, "path": f".github/workflows/{workflow}", "head_sha": self.commit, "run_attempt": 1,
                "event": "push", "head_branch": "main", "status": "completed", "conclusion": "success",
                "created_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "head_repository": {"full_name": REPO}} | changes

    def get(self, path):
        if "/compare/" in path:
            return {"status": self.compare}
        if path.endswith("/pulls"):
            return [{"merged_at": "2027-01-01T00:00:00Z", "base": {"ref": "main"}, "merge_commit_sha": self.commit}]
        if "/jobs" in path:
            number = int(path.split("/runs/")[1].split("/")[0])
            jobs = self.jobs.get(number, ["success"])
            return {"total_count": len(jobs), "jobs": [{"conclusion": c} for c in jobs]}
        if "/actions/runs?" in path:
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        if "/git/ref/tags/" in path:
            name = path.rsplit("/", 1)[1]
            if name not in self.refs:
                raise LookupError(path)
            return {"object": self.refs[name]}
        if "/git/tags/" in path:
            return {"object": {"sha": self.tags[path.rsplit("/", 1)[1]]}}
        if path.endswith("releases?per_page=100"):
            return json.loads(json.dumps(self.releases))
        if path in self.other:
            return self.other[path]
        raise LookupError(path)

    def write(self, what):
        if what == self.fail_on:
            self.fail_on = ""
            raise release.Refused("synthetic interruption")
        self.writes.append(what)

    def post(self, path, body):
        if path.endswith("git/tags"):
            self.write("tag object")
            self.tags["t1"] = body["object"]
            return {"sha": "t1"}
        if path.endswith("git/refs"):
            self.write("tag ref")
            self.refs[body["ref"].rsplit("/", 1)[1]] = {"type": "tag", "sha": body["sha"]}
            return {}
        self.write("release")
        self.releases.append({"id": 7, "assets": [], "html_url": "https://example.invalid/r", **body})
        return self.releases[-1]

    def patch(self, path, body):
        self.write("publish")
        self.releases[0].update(body)
        return self.releases[0]

    def upload(self, repo, tag, path):
        self.write("asset")
        self.releases[0]["assets"].append(
            {"name": path.name, "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()})


NOTES = """# MushroomProcess v1.6.0 — Synthetic

## Summary

Synthetic notes. See the [changelog](../../CHANGELOG.md).
"""
STATUS = "- Deployment: not deployed.\n- Outstanding acceptance: synthetic check.\n"


class PublishTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.checkout = self.root / "repo"
        self.checkout.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", f"https://github.com/{REPO}.git")
        self.commit = self.save({"VERSION": "v1.6.0\n", "CHANGELOG.md": "## [1.6.0] - 2027-01-02\n",
                                 "releases/v1.6.0/RELEASE_NOTES.md": NOTES})
        self.status = self.root / "status.md"
        self.status.write_text(STATUS)
        self.asset = self.root / "evidence.tgz"
        self.asset.write_bytes(b"synthetic")
        self.api = FakeGitHub(self.commit)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), "-c", "user.name=t", "-c",
                               "user.email=t@example.invalid", *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def save(self, files):
        for name, text in files.items():
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            (self.checkout / name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "synthetic")
        return self.git("rev-parse", "HEAD")

    def run_tool(self, *extra):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = release.main(["--checkout", str(self.checkout), "--status", str(self.status), "--asset",
                                 str(self.asset), "--receipt", str(self.root / "receipt.json"), *extra], self.api)
        return code, output.getvalue()

    def approved(self):
        code, output = self.run_tool()
        self.assertEqual(code, 0, output)
        return output.split("Plan SHA-256: ")[1].split()[0]

    def apply(self, plan):
        return self.run_tool("--apply", "--plan", plan)

    def refused(self, text):
        code, output = self.run_tool()
        self.assertEqual(code, 1, output)
        self.assertIn(text, output)
        self.assertEqual(self.api.writes, [])

    def test_preview_writes_nothing(self):
        self.approved()
        self.assertEqual(self.api.writes, [])
        self.assertFalse((self.root / "receipt.json").exists())

    def test_apply_publishes_once_and_repeating_is_a_no_op(self):
        plan = self.approved()
        code, output = self.apply(plan)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.api.writes, ["tag object", "tag ref", "release", "asset", "publish"])
        published = self.api.releases[0]
        self.assertFalse(published["draft"])
        self.assertIn(f"https://github.com/{REPO}/blob/v1.6.0/CHANGELOG.md", published["body"])
        self.assertIn("Deployment: not deployed.", published["body"])
        self.assertTrue(json.loads((self.root / "receipt.json").read_text())["complete"])
        code, output = self.apply(plan)
        self.assertEqual(code, 0, output)
        self.assertIn("Already published", output)
        self.assertEqual(len(self.api.writes), 5)

    def test_an_interruption_at_any_step_resumes(self):
        for step in ("tag ref", "release", "asset", "publish"):
            with self.subTest(step):
                self.api = FakeGitHub(self.commit)
                plan = self.approved()
                self.api.fail_on = step
                self.assertEqual(self.apply(plan)[0], 1)
                self.assertFalse(json.loads((self.root / "receipt.json").read_text())["complete"])
                code, output = self.apply(plan)
                self.assertEqual(code, 0, output)
                self.assertEqual(len(self.api.releases), 1)
                self.assertFalse(self.api.releases[0]["draft"])

    def test_apply_needs_the_approved_plan(self):
        plan = self.approved()
        for args in (["--apply"], ["--apply", "--plan", "0" * 64]):
            self.assertEqual(self.run_tool(*args)[0], 1)
        self.status.write_text(STATUS.replace("not deployed", "deployed"))
        code, output = self.apply(plan)
        self.assertEqual(code, 1)
        self.assertIn("differs from the approved one", output)
        self.assertEqual(self.api.writes, [])

    def test_conflicting_tags_and_releases_are_never_replaced(self):
        self.api.refs["v1.6.0"] = {"type": "tag", "sha": "t9"}
        self.api.tags["t9"] = "f" * 40
        self.refused("tags are never moved")
        self.api.refs["v1.6.0"] = {"type": "commit", "sha": self.commit}
        self.refused("not an annotated tag")
        self.api.refs["v1.6.0"] = {"type": "tag", "sha": "t1"}
        self.api.tags["t1"] = self.commit
        self.api.releases = [{"tag_name": "v1.6.0", "name": "other", "body": "", "prerelease": False,
                              "draft": False, "assets": []}]
        self.refused("it is not replaced")

    def test_qualification_evidence(self):
        good = list(self.api.runs)
        cases = {"no qualifying run": good[1:],
                 "newest run is failure": good + [self.api.run(99, "shipping.yml", conclusion="failure",
                                                               created_at="2099-01-01T00:00:00Z")],
                 "newest run is cancelled": [good[0] | {"conclusion": "cancelled"}] + good[1:],
                 "older than": [good[0] | {"created_at": "2020-01-01T00:00:00Z"}] + good[1:],
                 "qualifying run": [good[0] | {"head_repository": {"full_name": "fork/x"}}] + good[1:],
                 "no qualifying": [good[0] | {"head_sha": "e" * 40}] + good[1:]}
        for text, runs in cases.items():
            with self.subTest(text):
                self.api.runs = runs
                self.refused(text)
        self.api.runs = good
        self.api.jobs = {0: ["success", "skipped"]}
        self.refused("did not succeed")

    def test_a_reduced_run_does_not_qualify_where_pull_requests_are_narrowed(self):
        settings = {"full_runs_only": True, "qualification": ["x.yml"]}
        api = FakeGitHub(self.commit)
        for changes, ok in (({"event": "pull_request", "head_branch": "topic"}, False), ({}, False),
                            ({"event": "pull_request", "head_branch": "release/1"}, True),
                            ({"event": "workflow_dispatch"}, True), ({"event": "schedule"}, True)):
            api.runs = [api.run(1, "x.yml", **changes)]
            with self.subTest(changes):
                if ok:
                    self.assertTrue(release.evidence(api, REPO, settings, [self.commit], NOW))
                else:
                    self.assertRaises(release.Refused, release.evidence, api, REPO, settings, [self.commit], NOW)

    def test_unreviewed_source_and_candidate_wording(self):
        self.api.compare = "ahead"
        self.refused("is not on main")
        self.api.compare = "identical"
        self.status.write_text("- Deployment: none.\n")
        self.refused("status file needs")
        self.status.write_text(STATUS)
        self.api.commit = self.save({"releases/v1.6.0/RELEASE_NOTES.md": NOTES.replace("Synthetic\n", "x (candidate)\n", 1)})
        self.refused("read as a candidate")

    def test_missing_metadata_and_dependencies(self):
        self.api.commit = self.save({"releases/v1.6.0/publication.json":
                                     '{"requires": {"RayzorDuff/RootedOps": "v1.9.0"}}'})
        self.refused("requires RayzorDuff/RootedOps v1.9.0")
        self.api.commit = self.save({"CHANGELOG.md": "## [Unreleased]\n"})
        self.refused("no dated heading")
        self.api.commit = self.save({"VERSION": "1.7.0\n", "CHANGELOG.md": "## [1.7.0] - 2027-01-02\n"})
        self.refused("releases/v1.7.0/RELEASE_NOTES.md is not in commit")


if __name__ == "__main__":
    unittest.main()

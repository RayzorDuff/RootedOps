import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "docker" / "omnigent" / "workspace_policy"
sys.path.insert(0, str(SHIM))
import rootedops_workspace_policy as wp  # noqa: E402

INSTALLED_PYTHON = Path.home() / ".local" / "opt" / "omnigent-v0.24.0" / "bin" / "python"


def fs_stat(path):
    path = os.path.expanduser(path)
    exists = os.path.exists(path)
    return {"exists": exists, "type": ("directory" if os.path.isdir(path) else "file") if exists else None,
            "canonical_path": os.path.realpath(path) if exists else None}


class Registry:
    def get(self, host_id):
        return object() if host_id == "online" else None


def fake_module():
    """Stand-in with the four names the shim needs; mirrors upstream's contract."""
    class WorkspaceValidationError(Exception):
        def __init__(self, message):
            super().__init__(message)
            self.message = message

    async def ask(*, host_registry, host_conn, path):
        return fs_stat(path)

    def is_subpath(workspace, boundary):
        return workspace == boundary or workspace.startswith(boundary.rstrip("/") + "/")

    async def validate_workspace(*, host_registry, host_id, workspace, spec_cwd, host_name_for_errors=None):
        info = fs_stat(workspace)
        if not info["exists"]:
            raise WorkspaceValidationError("workspace path does not exist")
        return info["canonical_path"]

    return types.SimpleNamespace(validate_workspace=validate_workspace, _ask_host_stat=ask,
                                 _is_subpath_of=is_subpath, WorkspaceValidationError=WorkspaceValidationError)


class ConfigurationTests(unittest.TestCase):
    def test_defaults_modes_and_root_validation(self):
        self.assertEqual(wp.configuration({}), ("off", wp.DEFAULT_ROOTS))
        self.assertEqual(wp.configuration({"ROOTEDOPS_WORKSPACE_POLICY": "Enforce"})[0], "enforce")
        self.assertEqual(wp.configuration({"ROOTEDOPS_WORKSPACE_ROOTS": "~/a/s:/srv/w/s"})[1], ("~/a/s", "/srv/w/s"))
        for bad in ({"ROOTEDOPS_WORKSPACE_POLICY": "maybe"}, {"ROOTEDOPS_WORKSPACE_ROOTS": "relative/x"},
                    {"ROOTEDOPS_WORKSPACE_ROOTS": "~/../x"}, {"ROOTEDOPS_WORKSPACE_ROOTS": "~"},
                    {"ROOTEDOPS_WORKSPACE_ROOTS": "/"}):
            with self.assertRaises(ValueError, msg=bad):
                wp.configuration(bad)

    def test_off_patches_nothing_and_unsupported_upstream_fails_closed(self):
        module = fake_module()
        original = module.validate_workspace
        self.assertIs(wp._apply(module, {"ROOTEDOPS_WORKSPACE_POLICY": "off"}).validate_workspace, original)
        del module._is_subpath_of
        with self.assertRaises(RuntimeError):
            wp._apply(module, {"ROOTEDOPS_WORKSPACE_POLICY": "enforce"})


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "omnigent-workspaces" / "sessions"
        self.session = self.root / "s1" / "repositories" / "Alpha"
        self.session.mkdir(parents=True)
        (self.root / "s1" / "workspace.json").write_text("{}")
        self.bare_session = self.root / "s-unrecorded"
        self.bare_session.mkdir()
        self.shared = base / "shared-project-checkout"
        self.shared.mkdir()
        self.cache = base / "omnigent-workspaces" / "repositories" / "Alpha.git"
        self.cache.mkdir(parents=True)
        self.link = base / "link-to-shared"
        self.link.symlink_to(self.shared)
        self.escape = self.root / "s1" / "escape"
        self.escape.symlink_to(self.shared)

    def run_policy(self, workspace, mode="enforce", host="online"):
        module = wp.wrap(fake_module(), mode, (str(self.root),))
        return asyncio.run(module.validate_workspace(host_registry=Registry(), host_id=host, workspace=str(workspace),
                                                     spec_cwd=None))

    def refused(self, workspace):
        with self.assertRaises(Exception) as ctx:
            self.run_policy(workspace)
        self.assertIn("ai_session_workspace.py", str(ctx.exception))
        return str(ctx.exception)

    def test_provisioned_session_workspaces_are_allowed(self):
        self.assertEqual(self.run_policy(self.session), os.path.realpath(self.session))
        self.assertEqual(self.run_policy(self.root / "s1"), os.path.realpath(self.root / "s1"))

    def test_shared_checkouts_caches_and_arbitrary_directories_are_refused(self):
        for target in (self.shared, self.cache, self.root, self.root.parent, Path(self.tmp.name), self.bare_session):
            with self.subTest(target=str(target)):
                self.refused(target)

    def test_symlinks_cannot_smuggle_a_shared_checkout_into_a_session(self):
        for target in (self.link, self.escape):
            with self.subTest(target=str(target)):
                self.refused(target)

    def test_audit_allows_but_logs_and_missing_roots_are_refused_in_enforce(self):
        with self.assertLogs("rootedops.workspace_policy", "WARNING") as logs:
            self.assertEqual(self.run_policy(self.shared, mode="audit"), os.path.realpath(self.shared))
        self.assertIn("audit:", logs.output[0])
        module = wp.wrap(fake_module(), "enforce", (str(Path(self.tmp.name) / "no-such-root"),))
        with self.assertRaises(Exception):
            asyncio.run(module.validate_workspace(host_registry=Registry(), host_id="online",
                                                  workspace=str(self.session), spec_cwd=None))

    def test_upstream_errors_still_come_first_and_offline_hosts_are_upstreams_to_refuse(self):
        with self.assertRaises(Exception) as ctx:
            self.run_policy(Path(self.tmp.name) / "missing")
        self.assertIn("does not exist", str(ctx.exception))
        self.assertEqual(self.run_policy(self.shared, host="offline"), os.path.realpath(self.shared))


@unittest.skipUnless(INSTALLED_PYTHON.exists(), "pinned Omnigent 0.24.0 is not installed here")
class PinnedPackageTests(unittest.TestCase):
    """Run the shim against the real v0.24.0 module in a subprocess (nothing in the package is modified)."""

    PROBE = r'''
import asyncio, json, os, sys
import omnigent.server.routes._workspace_validation as wv
def fs_stat(path):
    path = os.path.expanduser(path); ex = os.path.exists(path)
    return {"exists": ex, "type": ("directory" if os.path.isdir(path) else "file") if ex else None,
            "canonical_path": os.path.realpath(path) if ex else None}
async def ask(*, host_registry, host_conn, path): return fs_stat(path)
wv._ask_host_stat = ask
class Reg:
    def get(self, h): return object()
out = {"wrapped": hasattr(wv.validate_workspace, "rootedops_policy")}
for name, path in json.loads(os.environ["PROBE_PATHS"]).items():
    try:
        out[name] = asyncio.run(wv.validate_workspace(host_registry=Reg(), host_id="h", workspace=path, spec_cwd=None))
    except wv.WorkspaceValidationError as exc:
        out[name] = "REFUSED: " + exc.message
print(json.dumps(out))
'''

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "sessions"
        (self.root / "s1" / "repositories" / "Alpha").mkdir(parents=True)
        (self.root / "s1" / "workspace.json").write_text("{}")
        self.shared = base / "shared"
        self.shared.mkdir()

    def probe(self, **env):
        paths = {"session": str(self.root / "s1" / "repositories" / "Alpha"), "shared": str(self.shared)}
        proc = subprocess.run([str(INSTALLED_PYTHON), "-c", self.PROBE], capture_output=True, text=True, env={
            "PATH": os.environ["PATH"], "HOME": self.tmp.name, "PYTHONPATH": str(SHIM),
            "PROBE_PATHS": json.dumps(paths), "ROOTEDOPS_WORKSPACE_ROOTS": str(self.root), **env})
        return proc

    def test_enforce_audit_and_off_against_the_real_module(self):
        out = json.loads(self.probe(ROOTEDOPS_WORKSPACE_POLICY="enforce").stdout)
        self.assertTrue(out["wrapped"])
        self.assertEqual(out["session"], os.path.realpath(self.root / "s1" / "repositories" / "Alpha"))
        self.assertTrue(out["shared"].startswith("REFUSED:"), out)
        audit = json.loads(self.probe(ROOTEDOPS_WORKSPACE_POLICY="audit").stdout)
        self.assertEqual(audit["shared"], os.path.realpath(self.shared))
        off = json.loads(self.probe(ROOTEDOPS_WORKSPACE_POLICY="off").stdout)
        self.assertFalse(off["wrapped"])
        self.assertEqual(off["shared"], os.path.realpath(self.shared))

    def test_a_bad_configuration_stops_the_interpreter_instead_of_running_unprotected(self):
        proc = self.probe(ROOTEDOPS_WORKSPACE_POLICY="enfrce")
        self.assertNotEqual(proc.returncode, 0)      # Python aborts start-up ("Failed to import the site module")
        self.assertEqual(proc.stdout, "")            # the application code never ran
        self.assertIn("ROOTEDOPS_WORKSPACE_POLICY", proc.stderr)


if __name__ == "__main__":
    unittest.main()

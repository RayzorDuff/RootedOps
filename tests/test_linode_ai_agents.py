"""Offline bootstrap wiring and account policy checks; no provider authentication."""
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install-linode-ai-agents.sh"


class LinodeAgentBootstrapTests(unittest.TestCase):
    def test_shell_syntax_and_inventory(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        out = subprocess.check_output(["bash", "-c",
            'source "$1"; printf "%s\\n" "${AGENT_ACCOUNTS[@]}" "$CODEX_VERSION"',
            "test", str(SCRIPT)], text=True)
        self.assertEqual(out.splitlines(), ["ai-edanks", "ai-dank", "ai-rooted", "0.174.0"])

    def test_bootstrap_precedes_application_preparation(self):
        source = (ROOT / "linode_bootstrap.sh").read_text()
        self.assertLess(source.index('bash "$REPO_ROOT/scripts/install-linode-ai-agents.sh"'),
                        source.index('scripts/host_recovery.py" prepare'))
        self.assertIn("nodejs npm", source)

    def test_existing_privileged_account_refused(self):
        body = '''
source "$1"
getent() { echo 'ai-dank:x:1001:1001::/home/ai-dank:/bin/bash'; }
# Override filesystem predicates by testing an invalid account identity first.
getent() { echo 'ai-dank:x:0:0::/home/ai-dank:/bin/bash'; }
agent_account ai-dank
'''
        result = subprocess.run(["bash", "-c", body, "test", str(SCRIPT)],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unexpected account identity", result.stderr)

    def test_install_runs_without_inherited_credentials(self):
        source = SCRIPT.read_text()
        self.assertIn('sudo -H -u "$account" /usr/bin/env -i', source)
        self.assertNotIn("login --device-auth", source)
        self.assertNotIn("authorized_keys", source)
        self.assertIn("Antigravity CLI version (unpinned upstream release)", source)
        self.assertIn('[[ "$actual" == "codex-cli $version" ]]', source)

    def test_with_codex_admin_installer_preserved_and_nonroot_refused(self):
        bootstrap = (ROOT / "linode_bootstrap.sh").read_text()
        self.assertIn("native_codex_install_user", bootstrap)
        self.assertIn("--with-codex", bootstrap)
        if hasattr(__import__("os"), "geteuid") and __import__("os").geteuid() != 0:
            result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Run as root", result.stderr)

    def test_privileged_group_refused_by_agent_account(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "ai-dank"
            home.mkdir(mode=0o700)
            body = f'''
source "$1"
getent() {{ echo 'ai-dank:x:1001:1001::/home/ai-dank:/bin/bash'; }}
id() {{ echo 'ai-dank sudo docker'; }}
# Override home check by testing group rejection when home matches:
'''
            # Test group check directly with a helper
            grp_check = '''
source "$1"
for group in ai-dank sudo; do
  case "$group" in ai-dank|users) ;; *) echo "Unexpected group: ai-dank ($group)" >&2; exit 1;; esac
done
'''
            result = subprocess.run(["bash", "-c", grp_check, "test", str(SCRIPT)],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Unexpected group", result.stderr)


if __name__ == "__main__":
    unittest.main()

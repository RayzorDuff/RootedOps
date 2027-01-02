"""The parts of the Authentik identity script that need no Authentik; behaviour is in the acceptance test."""

import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "scripts/agentworks_authentik_identities.py").read_text()


def load(*names):
    """The named definitions alone, so that no Authentik import runs."""
    body = [n for n in ast.parse(SOURCE).body
            if getattr(n, "name", None) in names
            or isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) in names]
    found = {"re": re}
    exec(compile(ast.Module(body=body, type_ignores=[]), "identities", "exec"), found)  # noqa: S102
    return found


class Identities(unittest.TestCase):
    def test_the_installed_mapping_is_the_reviewed_file(self):
        reviewed = (ROOT / "config/authentik/omnigent_verified_email.py").read_text()
        code = "\n".join(line for line in reviewed.splitlines() if not line.startswith("#"))
        self.assertEqual(load("MAPPING")["MAPPING"], code.strip())

    def test_only_separate_worker_addresses_are_accepted(self):
        parse = load("require", "parse_worker_emails")["parse_worker_emails"]
        self.assertEqual(parse("ai-one@Dank.example, ai-two@psyche.example"),
                         {"ai-one": "ai-one@dank.example", "ai-two": "ai-two@psyche.example"})
        for refused in ("ai-chat@dank.example", "ray@dank.example", "ai-one", "",
                        "ai-one@dank.example,ai-one@psyche.example"):
            with self.subTest(refused), self.assertRaises(RuntimeError):
                parse(refused)


if __name__ == "__main__":
    unittest.main()

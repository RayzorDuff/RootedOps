import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from commerce_catalog_endpoint import read_projection


class CatalogProjectionAuthorizationTest(unittest.TestCase):
    def test_quoted_and_unquoted_authorizations(self):
        for quote in ("", "'", '"'):
            with self.subTest(quote=quote), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                keys = ("ERP_AUTHORIZATION", "WOO_AUTHORIZATION",
                        "COMMERCE_CATALOG_ERP_READ_AUTHORIZATION")
                raw = "".join(f"{key}={quote}token synthetic:key{quote}\n"
                              for key in keys).encode()
                (path / "catalog.env").write_bytes(raw)
                (path / "authorized").write_text(
                    "catalog-metadata:" + hashlib.sha256(raw).hexdigest())
                settings, problem = read_projection(path, "catalog-metadata")
                self.assertIsNone(problem)
                for key in keys:
                    self.assertEqual(settings[key], "token synthetic:key")

    def test_catalog_units_expose_required_application(self):
        for component in ("metadata", "requests"):
            unit = ROOT / "config/systemd" / f"rootedops-catalog-{component}@.service"
            self.assertIn("BindReadOnlyPaths=/home/dankmushrooms/RootedOps/erpnext/apps/rootedops_commerce", unit.read_text())
            self.assertIn("ProtectHome=tmpfs", unit.read_text())

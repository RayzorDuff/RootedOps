import importlib.util
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dank_production", ROOT/"scripts/dank-wordpress-production.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class ProductionTests(unittest.TestCase):
    def fixture(self):
        env = dict(DANK_WP_CUSTOMER_WEBHOOK_ENABLED="1", DANK_MP_WOO_ENABLED="1",
                   DANK_MP_CASH_ENABLED="0", DANK_MP_WOO_CUTOFF="1234",
                   WORDPRESS_DB_PASSWORD="synthetic-only")
        desired = {"environment": env}
        actual = {"Image": "expected", "State": {"Health": {"Status": "healthy"}},
                  "Config": {"Env": [k+"="+v for k,v in env.items()]}}
        runtime = {"flags": mod.expected_flags(env), "home": "https://dankmushrooms.net",
                   "siteurl": "https://dankmushrooms.net", "routes": {k:[v] for k,v in mod.ROUTES.items()}}
        return desired, actual, runtime

    def test_matching_runtime(self):
        d,a,r = self.fixture()
        self.assertEqual(mod.compare(d,a,"expected",r), [])

    def test_mismatch_does_not_print_values(self):
        d,a,r = self.fixture()
        a["Config"]["Env"] = []
        a["State"]["Health"]["Status"] = "unhealthy"
        r["flags"]["ROOTEDOPS_MP_WOO_ENABLED"] = False
        r["siteurl"] = "https://wrong.invalid"
        r["routes"] = {}
        result = mod.compare(d,a,"different",r)
        self.assertIn("image identity", result)
        self.assertIn("container health", result)
        self.assertIn("environment key WORDPRESS_DB_PASSWORD", result)
        self.assertNotIn("synthetic-only", str(result))
        self.assertIn("effective constant ROOTEDOPS_MP_WOO_ENABLED", result)
        self.assertIn("canonical siteurl", result)
        self.assertEqual(sum(x.startswith("REST route ") for x in result), 4)

    def test_enabled_requires_cutoff(self):
        d,_,_ = self.fixture()
        for value in ("", "0", "bad"):
            d["environment"]["DANK_MP_WOO_CUTOFF"] = value
            with self.assertRaises(ValueError):
                mod.expected_flags(d["environment"])

    def test_cli_and_web_use_same_plugins_and_config(self):
        cfg = yaml.safe_load((ROOT/"docker/docker-compose.dank-wordpress.yml").read_text())
        web = cfg["services"]["dank-wordpress"]
        cli = cfg["services"]["dank-wordpress-cli"]
        self.assertEqual(web["volumes"], cli["volumes"])
        self.assertEqual(web["environment"], cli["environment"])
        self.assertIn("DANK_WP_IMAGE", web["image"])
        self.assertEqual(cfg["name"], "dank-store-test")
        for mount in web["volumes"][1:]:
            self.assertTrue(mount["read_only"])
            self.assertFalse(mount["bind"]["create_host_path"])

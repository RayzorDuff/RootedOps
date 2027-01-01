import importlib.util
from pathlib import Path
import unittest
import json
import tempfile
import sys
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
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

    def test_compose_php_dollar_escaping_does_not_hide_config_or_password_drift(self):
        d,a,r=self.fixture()
        d['environment']['WORDPRESS_CONFIG_EXTRA']="if (isset($$_SERVER['HTTPS'])) {}"
        a['Config']['Env'].append("WORDPRESS_CONFIG_EXTRA=if (isset($_SERVER['HTTPS'])) {}")
        self.assertEqual(mod.compare(d,a,'expected',r),[])
        a['Config']['Env'][-1]="WORDPRESS_CONFIG_EXTRA=if (isset($_SERVER['OTHER'])) {}"
        self.assertIn('environment key WORDPRESS_CONFIG_EXTRA',mod.compare(d,a,'expected',r))
        d['environment']['WORDPRESS_DB_PASSWORD']='synthetic$$value'
        a['Config']['Env']=[v if not v.startswith('WORDPRESS_DB_PASSWORD=') else 'WORDPRESS_DB_PASSWORD=synthetic$value' for v in a['Config']['Env']]
        self.assertIn('environment key WORDPRESS_DB_PASSWORD',mod.compare(d,a,'expected',r))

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

    def test_completion_settings_are_compared_without_their_values(self):
        d, a, r = self.fixture()
        d['environment'].update(DANK_MP_ZERO_BALANCE_POLICY='zero-balance-2026', DANK_MP_ZERO_BALANCE_KEY='ab' * 32)
        a['Config']['Env'] = [k + '=' + v for k, v in d['environment'].items()]
        failures = mod.compare(d, a, 'expected', r)
        self.assertEqual(failures, ['effective setting zero_balance_completion'])
        self.assertNotIn('abab', str(failures))
        r['signing'] = mod.expected_signing(d['environment'])
        self.assertNotIn('ab' * 32, json.dumps(r))
        self.assertEqual(mod.compare(d, a, 'expected', r), [])
        for change in (dict(DANK_MP_ZERO_BALANCE_POLICY=''), dict(DANK_MP_ZERO_BALANCE_KEY='short'),
                       dict(DANK_MP_CLOVER_MERCHANT='M', DANK_MP_COMPLETION_KEY='ab' * 32)):
            with self.subTest(change=sorted(change)), self.assertRaises(ValueError):
                mod.expected_signing(dict(d['environment'], **change))

    def test_test_mode_cannot_relax_default_production_hostname(self):
        d,a,r=self.fixture()
        r.update(home='https://shop-test3.dankmushrooms.net',siteurl='https://shop-test3.dankmushrooms.net')
        self.assertIn('canonical home',mod.compare(d,a,'expected',r))
        self.assertEqual(mod.compare(d,a,'expected',r,'https://shop-test3.dankmushrooms.net'),[])

    def test_isolated_target_requires_receipt_match_and_every_network_internal(self):
        from host_recovery import hosts_for_suffix
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)
            hosts=hosts_for_suffix('-test2')
            (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test')
            (output/'receipt.json').write_text(json.dumps({'hostname_suffix':'-test2','hosts':hosts}))
            (output/'.env').write_text('ERPNEXT_SITE_NAME='+hosts['erpnext']+'\n')
            config={'name':'dank-store-test','networks':{'default':{'internal':True}},'services':{'dank-wordpress':{'ports':['127.0.0.1:8097:80']}}}
            path=output/'dank.yml';path.write_text(yaml.safe_dump(config))
            self.assertEqual(mod.isolated_target(output),'https://'+hosts['dank-wordpress'])
            config['networks']['escape']={'external':True};path.write_text(yaml.safe_dump(config))
            with self.assertRaisesRegex(ValueError,'network'):mod.isolated_target(output)
            config['networks'].pop('escape');path.write_text(yaml.safe_dump(config))
            (output/'.env').write_text('ERPNEXT_SITE_NAME=erp.danks.store\n')
            with self.assertRaisesRegex(ValueError,'hostname'):mod.isolated_target(output)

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

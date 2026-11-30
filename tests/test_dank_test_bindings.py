import importlib.util
from pathlib import Path
import tempfile
import unittest
import yaml

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('bindings',ROOT/'scripts/dank_wordpress_test_bindings.py')
bindings=importlib.util.module_from_spec(spec);spec.loader.exec_module(bindings)


class ManagedTestBindings(unittest.TestCase):
    def fixture(self,root):
        output=root/'test';output.mkdir();repo=root/'repo';code=repo/'wordpress/dank-mu-plugins';code.mkdir(parents=True)
        (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test')
        mounts=[]
        for name in bindings.PLUGINS:
            original=output/name;original.write_text('<?php // synthetic public code');original.chmod(0o600)
            (code/name).write_bytes(original.read_bytes())
            mounts.append({'type':'bind','source':str(original),'target':bindings.DEST+name,'read_only':True})
        config={'name':'dank-store-test','networks':{'default':{'internal':True}},'services':{
            s:{'volumes':mounts.copy()} for s in ('dank-wordpress','dank-wordpress-cli')}}
        (output/'dank.yml').write_text(yaml.safe_dump(config));return output,repo

    def test_plan_and_apply_keep_original_payloads_and_private_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            output,repo=self.fixture(Path(d));before=(output/'dank.yml').read_bytes()
            self.assertTrue(bindings.prepare(output,repo));self.assertEqual((output/'dank.yml').read_bytes(),before)
            self.assertTrue(bindings.prepare(output,repo,True))
            self.assertEqual((output/'dank.yml.before-managed-plugins').read_bytes(),before)
            self.assertEqual((output/'dank.yml.before-managed-plugins').stat().st_mode&0o777,0o600)
            self.assertFalse(bindings.prepare(output,repo,True))
            for name in bindings.PLUGINS:
                self.assertEqual((output/name).stat().st_mode&0o777,0o600)
            config=yaml.safe_load((output/'dank.yml').read_text())
            for service in config['services'].values():
                for mount in service['volumes']:
                    self.assertTrue(mount['read_only']);self.assertFalse(mount['bind']['create_host_path'])
                    self.assertTrue(Path(mount['source']).is_relative_to(repo))

    def test_different_code_or_network_drift_refuses_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            output,repo=self.fixture(Path(d));before=(output/'dank.yml').read_bytes()
            source=repo/'wordpress/dank-mu-plugins'/bindings.PLUGINS[0];source.write_text('different')
            with self.assertRaisesRegex(ValueError,'differs'):bindings.prepare(output,repo,True)
            self.assertEqual((output/'dank.yml').read_bytes(),before)
            source.write_bytes((output/bindings.PLUGINS[0]).read_bytes())
            config=yaml.safe_load(before);config['networks']['default']['internal']=False
            (output/'dank.yml').write_text(yaml.safe_dump(config))
            with self.assertRaisesRegex(ValueError,'internal'):bindings.prepare(output,repo,True)


if __name__=='__main__':unittest.main()

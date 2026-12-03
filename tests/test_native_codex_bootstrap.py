"""Synthetic installer/lock tests; actual non-root downloads run only in Linux CI."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import install_native_codex as installer
ROOT=Path(__file__).resolve().parents[1]


class InstallerTests(unittest.TestCase):
    def fixture(self,root):
        source=root/'source';tools=source/'tools/native-codex';tools.mkdir(parents=True)
        config=json.loads((ROOT/'tools/native-codex/runtime.json').read_text())
        prefix='node-v'+config['node']+'-linux-x64';data=io.BytesIO()
        with tarfile.open(fileobj=data,mode='w:xz') as archive:
            for path in ('bin/node','lib/node_modules/npm/bin/npm-cli.js'):
                content=b'synthetic fixture; never executed'
                info=tarfile.TarInfo(prefix+'/'+path);info.size=len(content);info.mode=0o755
                archive.addfile(info,io.BytesIO(content))
        payload=data.getvalue();config['platforms']['x86_64']['sha256']=__import__('hashlib').sha256(payload).hexdigest()
        (tools/'runtime.json').write_text(json.dumps(config))
        for name in ('package.json','package-lock.json'):(tools/name).write_bytes((ROOT/'tools/native-codex'/name).read_bytes())
        home=root/'home';home.mkdir()
        def command(argv,env,log):
            if 'ci' in argv:return ''
            if 'npm-cli.js' in argv[1]:return config['npm']
            if 'codex.js' in argv[1]:return 'codex-cli '+config['codex']
            return 'v'+config['node']
        return source,home,payload,command

    def test_install_and_repeat_preserve_profiles_auth_and_do_not_download_again(self):
        with tempfile.TemporaryDirectory() as d:
            source,home,payload,command=self.fixture(Path(d))
            (home/'.profile').write_text('# existing shell settings\n')
            (home/'.profile').chmod(0o600)  # Synthetic fixture, independent of caller umask.
            (home/'.codex').mkdir();(home/'.codex/config.toml').write_text('# existing approvals\n')
            with patch.object(installer,'ROOT',source),patch.object(installer.os,'geteuid',return_value=1000), \
                 patch.object(installer.platform,'machine',return_value='x86_64'), \
                 patch.object(installer.urllib.request,'urlopen',return_value=io.BytesIO(payload)) as download, \
                 patch.object(installer,'command',side_effect=command):
                self.assertEqual(installer.install(home)['status'],'installed')
                self.assertEqual(installer.install(home)['status'],'already-installed')
                self.assertEqual(download.call_count,1)
            self.assertEqual((home/'.profile').read_text().count('# >>> RootedOps'),1)
            self.assertTrue((home/'.profile').read_text().startswith('# existing shell'))
            self.assertEqual((home/'.codex/config.toml').read_text(),'# existing approvals\n')
            for name in ('node','npm','codex'):
                self.assertTrue((home/'.local/bin'/name).read_text().startswith('#!/bin/sh\n'+installer.MARKER))
            self.assertEqual((home/'.local/share/rootedops-native-tools/latest-result.json').stat().st_mode&0o777,0o600)

    def test_root_is_refused_before_any_network_or_home_mutation(self):
        with patch.object(installer.os,'geteuid',return_value=0),patch.object(installer.urllib.request,'urlopen') as download:
            with self.assertRaisesRegex(RuntimeError,'non-root'):installer.install()
            download.assert_not_called()

    def test_npm_configs_are_distinct_empty_private_files_not_duplicate_dev_null(self):
        with tempfile.TemporaryDirectory() as d:
            source,home,payload,command=self.fixture(Path(d))
            def checked(argv,env,log):
                user=Path(env['NPM_CONFIG_USERCONFIG']);system=Path(env['NPM_CONFIG_GLOBALCONFIG'])
                self.assertNotEqual(user,system)
                self.assertEqual(user.read_text(),'');self.assertEqual(system.read_text(),'')
                self.assertEqual(user.stat().st_mode&0o777,0o600)
                return command(argv,env,log)
            with patch.object(installer,'ROOT',source),patch.object(installer.os,'geteuid',return_value=1000), \
                 patch.object(installer.platform,'machine',return_value='x86_64'), \
                 patch.object(installer.urllib.request,'urlopen',return_value=io.BytesIO(payload)), \
                 patch.object(installer,'command',side_effect=checked):installer.install(home)

    def test_checksum_failure_preserves_stage_and_never_runs_package_code(self):
        with tempfile.TemporaryDirectory() as d:
            source,home,payload,command=self.fixture(Path(d))
            with patch.object(installer,'ROOT',source),patch.object(installer.os,'geteuid',return_value=1000), \
                 patch.object(installer.platform,'machine',return_value='x86_64'), \
                 patch.object(installer.urllib.request,'urlopen',return_value=io.BytesIO(b'bad archive')), \
                 patch.object(installer,'command') as run:
                with self.assertRaisesRegex(RuntimeError,'checksum'):installer.install(home)
                run.assert_not_called()
            failure=json.loads((home/'.local/share/rootedops-native-tools/last-failure.json').read_text())
            self.assertTrue(Path(failure['stage']).exists());self.assertTrue(failure['prior_installation_preserved'])
            self.assertFalse((home/'.local/bin/codex').exists())

    def test_existing_unmanaged_tool_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            source,home,payload,command=self.fixture(Path(d));(home/'.local/bin').mkdir(parents=True)
            (home/'.local').chmod(0o700);(home/'.local/bin').chmod(0o700)
            path=home/'.local/bin/codex';path.write_text('existing operator tool')
            with patch.object(installer,'ROOT',source),patch.object(installer.os,'geteuid',return_value=1000), \
                 patch.object(installer.platform,'machine',return_value='x86_64'),patch.object(installer.urllib.request,'urlopen') as download:
                with self.assertRaisesRegex(RuntimeError,'unmanaged'):installer.install(home)
                download.assert_not_called()
            self.assertEqual(path.read_text(),'existing operator tool')

    def test_bad_tool_version_never_publishes_current_installation(self):
        with tempfile.TemporaryDirectory() as d:
            source,home,payload,command=self.fixture(Path(d))
            with patch.object(installer,'ROOT',source),patch.object(installer.os,'geteuid',return_value=1000), \
                 patch.object(installer.platform,'machine',return_value='x86_64'), \
                 patch.object(installer.urllib.request,'urlopen',return_value=io.BytesIO(payload)), \
                 patch.object(installer,'command',return_value='wrong version'):
                with self.assertRaisesRegex(RuntimeError,'version mismatch'):installer.install(home)
            self.assertFalse((home/'.local/share/rootedops-native-tools/current').exists())

    def test_profile_symlink_is_refused_without_modifying_referent(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);target=root/'target';target.write_text('preserve')
            link=root/'profile';link.symlink_to(target)
            with self.assertRaises(RuntimeError):installer.profile(link)
            self.assertEqual(target.read_text(),'preserve')

    def test_group_writable_operator_paths_are_still_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);directory=root/'unsafe';directory.mkdir();directory.chmod(0o770)
            with self.assertRaisesRegex(RuntimeError,'unsafe operator directory'):installer.directory(directory)
            profile=root/'profile';profile.write_text('preserve');profile.chmod(0o660)
            with self.assertRaisesRegex(RuntimeError,'unsafe shell profile'):installer.profile(profile)
            self.assertEqual(profile.read_text(),'preserve')

    def test_path_block_precedes_legacy_node_even_if_local_bin_was_late(self):
        script=('HOME="$1"\nPATH="/usr/bin:/bin:$HOME/.local/bin"\n'
                +installer.PATH_BLOCK+'first="$PATH"\n'+installer.PATH_BLOCK
                +'[[ "$PATH" == "$first" && "$PATH" == "$HOME/.local/bin:"* ]]')
        result=subprocess.run(['bash','-c',script,'test','/synthetic-home'],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_lockfile_pins_only_reviewed_codex_version_and_integrities(self):
        lock=json.loads((ROOT/'tools/native-codex/package-lock.json').read_text())
        packages=lock['packages'];self.assertEqual(packages['']['dependencies']['@openai/codex'],'0.172.0')
        self.assertEqual(packages['node_modules/@openai/codex']['engines']['node'],'>=16')
        for name,value in packages.items():
            if name:
                self.assertTrue(value['resolved'].startswith('https://registry.npmjs.org/@openai/codex/'))
                self.assertTrue(value['integrity'].startswith('sha512-'))


class ShellLockTests(unittest.TestCase):
    def run_shell(self,body,env=None):
        return subprocess.run(['bash','-c','source "$1"\n'+body,'test',str(ROOT/'scripts/install-native-codex.sh')],
                              env=env,capture_output=True,text=True)

    def test_index_lock_is_waited_on_without_deleting_it(self):
        with tempfile.TemporaryDirectory() as d:
            lock=Path(d)/'real-lock';lock.write_text('owned by another process')
            body='''count=0
apt-get() { count=$((count+1)); if ((count==1)); then echo 'E: Could not get lock /var/lib/apt/lists/lock. It is held' >&2; return 100; fi; }
sleep() { :; }
native_codex_apt_update
[[ "$count" == 2 ]]
'''
            result=self.run_shell(body);self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(lock.read_text(),'owned by another process')

    def test_lock_timeout_and_non_lock_failure_are_not_silently_ignored(self):
        for diagnostic in ('E: Could not get lock /var/lib/apt/lists/lock','E: repository failed'):
            body="ROOTEDOPS_APT_LOCK_TIMEOUT=0\napt-get() { echo '"+diagnostic+"' >&2; return 100; }\nnative_codex_apt_update"
            self.assertEqual(self.run_shell(body).returncode,100)

    def test_install_uses_native_dpkg_lock_timeout(self):
        body='''apt-get() { printf '%s\\n' "$@"; }
native_codex_apt_install tmux
'''
        result=self.run_shell(body);self.assertEqual(result.returncode,0)
        self.assertIn('DPkg::Lock::Timeout=120',result.stdout)
        self.assertIn('tmux',result.stdout)

    def test_default_bootstrap_branch_never_sources_or_installs_optional_tools(self):
        text=(ROOT/'linode_bootstrap.sh').read_text();start=text.index('if [[ ${2:-} == --with-codex ]]; then\n  source')
        block=text[start:text.index('# Use Ubuntu',start)]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'scripts').mkdir()
            (root/'scripts/install-native-codex.sh').write_text('''native_codex_apt_update() { echo OPTIONAL; }
native_codex_apt_install() { echo OPTIONAL; }
native_codex_install_user() { echo OPTIONAL; }
''')
            for option,expected in (('',False),('--with-codex',True)):
                script='set -- /fixture '+option+'\nREPO_ROOT="$1"\nSUDO_UID=1000\napt-get() { echo BASE; }\n'+block
                # REPO_ROOT is separate from the deployment's first argument.
                script=script.replace('REPO_ROOT="$1"','REPO_ROOT='+str(root))
                result=subprocess.run(['bash','-c',script],capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual('OPTIONAL' in result.stdout,expected)


if __name__=='__main__':unittest.main()

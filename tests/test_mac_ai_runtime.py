"""Bounded real subprocess evidence, safe categories and exact interpreter chains."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import ollama_handoff
from mac_ai.runtime import category,private_diagnostics
from mac_ai.safety import python_executables
from mac_ai.schema import ContractError

class RuntimeTests(unittest.TestCase):
    def test_both_real_process_streams_are_bounded_and_drained(self):
        result=ollama_handoff.execute([sys.executable,'-c',"import os;os.write(1,b'A'*2100000);os.write(2,b'B'*300000)"],
                    cwd=Path.cwd(),env=os.environ.copy(),prompt=b'',timeout=5)
        self.assertEqual(result.returncode,0)
        self.assertEqual(len(result.stdout),2000000)
        self.assertEqual(len(result.stderr),256000)
        self.assertTrue(result.stdout_truncated and result.stderr_truncated)
    def test_deadline_keeps_bounded_private_stderr(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            ollama_handoff.execute([sys.executable,'-c',"import os,time;os.write(2,b'SYNTHETIC_FAILURE');time.sleep(60)"],
                    cwd=Path.cwd(),env=os.environ.copy(),prompt=b'',timeout=.5)
        self.assertIn(b'SYNTHETIC_FAILURE',caught.exception.stderr)
    def test_untrusted_errors_are_never_used_as_public_diagnostics(self):
        raw=b'{"type":"error","error":{"message":"401 Bearer synthetic-credential private source"}}'
        self.assertEqual(category(raw),'provider-authentication')
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp).resolve()
            name=private_diagnostics(run,'client',subprocess.CompletedProcess([],1,raw,b'PROMPT'),
                                     sensitive=('synthetic-credential','PROMPT'))
            text=Path(name).read_text()
            self.assertNotIn('synthetic-credential',text)
            self.assertNotIn('PROMPT',text)
            self.assertEqual(Path(name).stat().st_mode&0o777,0o600)
    def test_python_launcher_chain_is_exact_and_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp).resolve();launcher=root/'bin/python3.14'
            framework=root/'Resources/Python.app/Contents/MacOS/Python'
            launcher.parent.mkdir();framework.parent.mkdir(parents=True)
            for path in (launcher,framework):path.write_bytes(b'synthetic');path.chmod(0o700)
            with patch.object(sys,'platform','darwin'),patch.object(sys,'base_prefix',str(root)),patch.object(sys,'executable',str(launcher)):
                self.assertEqual(python_executables(),(launcher,framework))
                framework.unlink();framework.symlink_to('/bin/sh')
                with self.assertRaises(ContractError):python_executables()

if __name__=='__main__':unittest.main()

"""Full real-client macOS integration. Fake inference only; no provider credential."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
from mac_ai import hosted, runtime, safety
from mac_ai.providers import builtin_capabilities
from mac_ai.schema import TaskSpec,ModelSpec,OperationalAuthorization
from mac_ai.eligibility import evaluate_eligibility


def main():
    assert sys.platform=='darwin','Native macOS is required'
    binary=shutil.which('opencode')
    phase={'name':'','calls':0}
    def fake_provider(host,path,*,body=None,**kw):
        if body is None:
            return {'data':[{'id':'synthetic-free','type':'chat',
                'limit':{'context':32768},'cost':{'text':{'input':{'price':0},'output':{'price':0}}},
                'capabilities':{'tools':{'supported':True}}}]}
        assert host=='opencode.ai' and path=='/inference/openai/v1/chat/completions'
        assert body['model']=='synthetic-free'
        message={'role':'assistant','content':'SYNTHETIC_OK'};finish='stop'
        if phase['name']!='text' and phase['calls']==0:
            names=[t['function']['name'] for t in body.get('tools',[])]
            assert 'shell' in names, 'Actual client did not offer the shell tool: '+repr(names)
            command='pwd; printf SHELL_OBSERVED' if phase['name']=='shell' else "printf 'def add(a, b):\\n    return a + b\\n' > fixture.py"
            message={'role':'assistant','content':None,'tool_calls':[{'id':'call_synthetic', 'type':'function',
                       'function':{'name':'shell','arguments':json.dumps({'command':command})}}]}
            finish='tool_calls'
        phase['calls']+=1
        return {'id':'chatcmpl-synthetic','object':'chat.completion','created':1,'model':'synthetic-free',
                'choices':[{'index':0,'message':message,'finish_reason':finish}],
                'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}
    with tempfile.TemporaryDirectory(prefix='mac-ai-real-client-') as temp:
        root=Path(temp).resolve();repo=root/'source';repo.mkdir()
        (repo/'fixture.py').write_text('def add(a,b):\n    return a-b\n')
        (repo/'test_fixture.py').write_text('import unittest\nfrom fixture import add\nclass TestAdd(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2,3),5)\n')
        def git(*args):subprocess.run(['git','-C',str(repo),*args],check=True,capture_output=True)
        git('init','-q');git('add','.')
        git('-c','user.name=Synthetic','-c','user.email=synthetic@example.invalid','commit','-qm','Synthetic source')
        cap=next(c for c in builtin_capabilities() if c.provider_id=='opencode-hosted-free')
        adapter=hosted.HostedOpenCodeAdapter(cap)
        eligible=evaluate_eligibility(organization_restricted=False,policy_scope='free-tier-only',beneficiary='rootedops-shared-rooted-psyche')
        with patch.dict(os.environ,{'HOME':str(root)}),patch.object(hosted,'request_json',side_effect=fake_provider):
            for name in ('text','shell','edit'):
                if name != 'text':
                    assert binary, 'OpenCode is required for sandboxed tool qualification'
                phase.update(name=name,calls=0)
                auth=OperationalAuthorization(mode='workspace-write' if name=='edit' else 'read-only',allow_tools=name!='text')
                task=TaskSpec(task_id='native-'+name,provider_id=cap.provider_id,model=ModelSpec('synthetic-free',context_budget=16384),
                       beneficiary=eligible.beneficiary,repository=str(repo),prompt='SYNTHETIC_PUBLIC_TASK',timeout_seconds=60,
                       authorization=auth,approve_disclosure=True,allow_unknown_allowance=True,max_requests=6,
                       scopes=('fixture.py','test_fixture.py') if name=='edit' else (),
                       validation_commands=('python3 -m unittest test_fixture.py',) if name=='edit' else ())
                outcome=adapter.execute(task,auth,eligible)
                evidence=outcome.receipt.workspace_evidence or {}
                print(json.dumps({'stage':name,'exit_code':outcome.exit_code,'diagnostic':outcome.diagnostic,
                        'requests':evidence.get('inference_requests'),'tools':outcome.receipt.tool_status,
                        'validation':evidence.get('validations'),'ready':evidence.get('server_ready'),
                        'python':str(safety.python_executables()[-1])}),flush=True)
                if outcome.exit_code:
                    # CI-only artificial data. Production reports never include raw logs.
                    for path in Path(evidence.get('retained_workspace',root)).parent.glob('*.private.txt'):
                        print(path.name+': '+path.read_text()[-12000:].replace('SYNTHETIC_PUBLIC_TASK','[synthetic prompt]'),flush=True)
                assert outcome.exit_code==0,'Actual native client lifecycle failed'
                assert evidence['inference_requests']>=1
                assert outcome.messages and 'SYNTHETIC_OK' in outcome.messages[-1]
                if name=='text':
                    assert evidence['execution_mode']=='direct-text-only'
                    assert not evidence.get('server_ready')
                    assert 'private_server_port' not in evidence
                else:
                    assert evidence['server_ready']
                    port=evidence['private_server_port']
                    with socket.socket() as sock:
                        assert sock.connect_ex(('127.0.0.1',port))!=0,'Private server was left running'
                    assert outcome.receipt.tool_status['succeeded']>=1 and not outcome.receipt.tool_status['failed']
                if name=='edit':
                    assert 'fixture.py' in evidence['changed_files']
                    assert evidence['validations'][0]['exit_code']==0
                    assert (repo/'fixture.py').read_text()=='def add(a,b):\n    return a-b\n'
            print('NATIVE_FULL_LIFECYCLE_OK',flush=True)

if __name__=='__main__':main()

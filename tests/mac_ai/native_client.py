"""Real pinned OpenCode client against a synthetic, non-networked inference response."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import ollama_handoff
from mac_ai.hosted import opencode_config
from mac_ai.safety import LoopbackHTTPServer, sandbox_command
from http.server import BaseHTTPRequestHandler


def main():
    binary = str(Path(shutil.which('opencode')).resolve())
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(self.path)
            payload = json.dumps({'id':'chatcmpl-synthetic','object':'chat.completion','created':1,
                'model':'synthetic-free','choices':[{'index':0,'message':{'role':'assistant','content':'SYNTHETIC_OK'},'finish_reason':'stop'}],
                'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
    server = LoopbackHTTPServer(('127.0.0.1',0), Handler)
    thread = threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix='mac-ai-native-') as temp:
            run=Path(temp).resolve();work=run/'workspace';state=run/'state'
            work.mkdir();state.mkdir()
            identity, config=opencode_config('opencode-hosted-free','synthetic-free',server.server_port,'synthetic-only',16384,True,True)
            env=ollama_handoff.isolated_env(str(state),'synthetic-free',16384)
            env.update(OPENCODE_CONFIG_CONTENT=json.dumps(config),OPENCODE_CONFIG_DIR=str(state/'config'),OPENCODE_PRINT_LOGS='1')
            base=sandbox_command(binary,run,work,write=True,port=server.server_port,tools=True)
            for label, extra in [('baseline',''), ('host-info','(allow mach-host*)'),
                                 ('shared-memory','(allow ipc-posix-shm)'),
                                 ('map-code','(allow file-map-executable (subpath (param "RUN")))')]:
                cmd=list(base)
                index=cmd.index('-p')+1
                cmd[index]=cmd[index].replace('(deny default)','(deny default (with report))')+'\n'+extra
                try:
                    p=subprocess.run([*cmd,'serve','--stdio','--hostname','127.0.0.1','--port','0'],
                           cwd=work,env=env,input=b'',capture_output=True,timeout=15)
                    out=(p.stdout+b'\n'+p.stderr).decode(errors='replace')[-10000:]
                    out=out.replace('synthetic-only','[redacted]')
                    out=re.sub(r'(?i)(Bearer|Basic)\s+[\w+/=._-]+',r'\1 [redacted]',out)
                    print(json.dumps({'variant':label,'exit':p.returncode,'diagnostic':out}),flush=True)
                except subprocess.TimeoutExpired:
                    print(json.dumps({'variant':label,'timeout':True}),flush=True)
            if sys.platform=='darwin':
                probe=subprocess.run(['sudo','-n','/usr/bin/log','show','--last','2m','--style','compact',
                    '--predicate','(process == "kernel" OR process == "sandboxd") AND eventMessage CONTAINS "opencode"'],
                    capture_output=True,timeout=15)
                print(probe.stdout.decode(errors='replace')[-16000:],flush=True)
            raise AssertionError('Diagnostic qualification only; full lifecycle remains required')

    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)

if __name__=='__main__':main()

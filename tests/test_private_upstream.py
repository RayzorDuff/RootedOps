import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import private_upstream as relay
import host_recovery as host


class PrivateUpstreamTests(unittest.TestCase):
    def test_vhosts_probe_loopback_override_and_refuse_failure_before_writes(self):
        from types import SimpleNamespace
        import http.client
        with patch.object(http.client,'HTTPConnection') as http:
            http.return_value.getresponse.return_value=SimpleNamespace(status=302)
            result=host.rendered_vhosts({'appsmith':'appsmith-test3.dankmushrooms.net'},{'appsmith':'127.0.0.1:18081'})
            self.assertIn('127.0.0.1:18081',result['appsmith.conf'])
            self.assertIn('appsmith-test3.dankmushrooms.net',result['appsmith.conf'])
            http.return_value.request.side_effect=OSError('private diagnostic must not leak')
            with self.assertRaisesRegex(ValueError,'preflight failed') as caught:host.rendered_vhosts({'appsmith':'appsmith-test3.dankmushrooms.net'})
            self.assertNotIn('private diagnostic',str(caught.exception))
        with self.assertRaisesRegex(ValueError,'loopback'):host.rendered_vhosts({'appsmith':'appsmith-test3.dankmushrooms.net'},{'appsmith':'0.0.0.0:8081'})

    def test_config_rejects_egress_unmarked_or_undeclared_port(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);p=root/'compose.yml'
            c={'name':'signaturegate-e2e','networks':{'isolated':{'internal':True}},'services':{'app':{'ports':['127.0.0.1:8088:80']}}}
            p.write_text(yaml.safe_dump(c));(root/'TEST_ENVIRONMENT').write_text('rootedops-synthetic-e2e')
            self.assertEqual(relay.config_target(p,'app',80),'signaturegate-e2e')
            with self.assertRaises(ValueError):relay.config_target(p,'app',81)
            c['networks']['escape']={'external':True};p.write_text(yaml.safe_dump(c))
            with self.assertRaisesRegex(ValueError,'internal'):relay.config_target(p,'app',80)
            c['networks'].pop('escape');p.write_text(yaml.safe_dump(c))
            (root/'TEST_ENVIRONMENT').write_text('production')
            with self.assertRaisesRegex(ValueError,'Marked'):relay.config_target(p,'app',80)

    def test_fresh_ids_follow_recreation_and_public_network_fails_closed(self):
        state={'id':'first','ip':'172.30.0.2','internal':True}
        def docker(*args):
            if args[0]=='ps':return state['id']
            if args[0]=='network':return json.dumps([{'Internal':state['internal'],'Labels':{'com.docker.compose.project':'fixture-test'}}])
            return json.dumps([{'Config':{'Labels':{'com.docker.compose.project':'fixture-test','com.docker.compose.service':'app'}},'State':{'Running':True},'HostConfig':{},'NetworkSettings':{'Networks':{'isolated':{'IPAddress':state['ip']}},'Ports':{}}}])
        with patch.object(relay,'docker',side_effect=docker):
            self.assertEqual(relay.resolve('fixture-test','app'),'172.30.0.2')
            state.update(id='recreated',ip='172.30.0.5')
            self.assertEqual(relay.resolve('fixture-test','app'),'172.30.0.5')
            state['internal']=False
            with self.assertRaisesRegex(ValueError,'external'):relay.resolve('fixture-test','app')

    def test_bidirectional_stream_preserves_bytes_and_half_close(self):
        left,client=socket.socketpair();target,right=socket.socketpair()
        try:
            worker=threading.Thread(target=relay.forward,args=(client,target,2));worker.start()
            left.sendall(b'synthetic request');self.assertEqual(right.recv(100),b'synthetic request')
            left.shutdown(socket.SHUT_WR);self.assertEqual(right.recv(100),b'')
            right.sendall(b'synthetic response');self.assertEqual(left.recv(100),b'synthetic response')
            right.shutdown(socket.SHUT_WR);self.assertEqual(left.recv(100),b'')
            worker.join(3);self.assertFalse(worker.is_alive())
        finally:
            for connection in (left,client,target,right):connection.close()


if __name__=='__main__':unittest.main()

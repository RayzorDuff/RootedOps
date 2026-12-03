from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from authentik_test_admin import guard


class IsolatedAdministratorGuard(unittest.TestCase):
    def fixture(self):
        config={'name':'rootedops-full-test','networks':{'default':{'internal':True}}}
        labels={'com.docker.compose.project':'rootedops-full-test','com.docker.compose.service':'authentik-server'}
        container={'Config':{'Labels':labels},'State':{'Running':True},'HostConfig':{'NetworkMode':'bridge'},
                   'NetworkSettings':{'Networks':{'test':{}},'Ports':{'9000/tcp':[{'HostIp':'127.0.0.1'}]}}}
        networks={'test':{'Internal':True,'Labels':{'com.docker.compose.project':'rootedops-full-test'}}}
        return config,container,networks

    def test_only_actual_private_test_server_is_accepted(self):
        config,container,networks=self.fixture();guard(config,container,networks)
        for mutate in (
            lambda c,x,n:c.update(name='production'),
            lambda c,x,n:c['networks']['default'].update(internal=False),
            lambda c,x,n:x['Config']['Labels'].update({'com.docker.compose.project':'production'}),
            lambda c,x,n:x['HostConfig'].update(NetworkMode='host'),
            lambda c,x,n:n['test'].update(Internal=False),
            lambda c,x,n:n['test']['Labels'].update({'com.docker.compose.project':'other'}),
            lambda c,x,n:x['NetworkSettings']['Ports']['9000/tcp'][0].update(HostIp='0.0.0.0'),
            lambda c,x,n:n.clear(),
        ):
            fixture=self.fixture();mutate(*fixture)
            with self.assertRaises(ValueError):guard(*fixture)


if __name__=='__main__':unittest.main()

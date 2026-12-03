"""Generated project capture must remain scoped and fail closed before pauses."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import yaml
from test_recovery_bundle import bundle, containers
import test_recovery_bundle as fixtures


def deployment(root):
    root.mkdir()
    (root/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
    (root/'receipt.json').write_text(json.dumps({'mode':'isolated-full-test','hostname_suffix':'-test3'}))
    for project,name in bundle.TEST_PROJECTS.items():
        p=root/('rallly/compose.yml' if project=='rallly' else project+'.yml')
        p.parent.mkdir(exist_ok=True)
        p.write_text(yaml.safe_dump({'name':name,'services':{'fixture':{'ports':['127.0.0.1:1234:80']}},'networks':{'default':{'internal':True}}}))
    return root


def generated():
    rows=containers()
    keys=[(p,s) for specs in bundle.GROUPS.values() for p,s,_ in specs]
    for row,(project,service) in zip(rows,keys):
        actual=bundle.TEST_PROJECTS[project]
        row['Name']='/'+actual+'-'+service+'-1'
        row['Config']['Labels']['com.docker.compose.project']=actual
        row['NetworkSettings']={'Networks':{actual+'_default':{}}}
        row['HostConfig']={'PortBindings':{}}
    return rows


class GeneratedCaptureTests(unittest.TestCase):
    def test_generated_names_select_only_exact_project_service_pairs(self):
        rows=generated()
        other=containers()+copy.deepcopy(rows)
        for row in other:
            row['Config']['Labels']['com.docker.compose.project']='unrelated-e2e'
        m=bundle.make_inventory(rows+other,[],bundle.TEST_PROJECTS)
        self.assertEqual(len(m['services']),len(rows))
        self.assertEqual({r['container'] for r in m['services']},{r['Name'][1:] for r in rows})
        self.assertTrue(all(r['container'].startswith(tuple(bundle.TEST_PROJECTS.values())) for r in m['services']))
        with self.assertRaisesRegex(ValueError,'Partially installed'):
            bundle.make_inventory(rows[1:],[],bundle.TEST_PROJECTS)
        with self.assertRaisesRegex(ValueError,'Ambiguous'):
            bundle.make_inventory(rows+[copy.deepcopy(rows[0])],[],bundle.TEST_PROJECTS)

    def test_marker_receipt_project_and_public_network_changes_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            d=deployment(Path(directory)/'deployment')
            self.assertEqual(bundle.test_projects(d),bundle.TEST_PROJECTS)
            p=d/'core.yml'; original=p.read_text()
            for change in [lambda c:c.update(name='production'),
                           lambda c:c['networks']['default'].update(internal=False),
                           lambda c:c['services']['fixture'].update(ports=['0.0.0.0:1234:80']),
                           lambda c:c['services']['fixture'].update(container_name='erpnext-backend')]:
                c=yaml.safe_load(original);change(c);p.write_text(yaml.safe_dump(c))
                with self.assertRaises(ValueError):bundle.test_projects(d)
            p.write_text(original)
            (d/'TEST_ENVIRONMENT').write_text('production')
            with self.assertRaisesRegex(ValueError,'Marked'):bundle.test_projects(d)

    def test_actual_attachments_are_checked_beyond_yaml(self):
        rows=generated()
        def network(command):
            owner=command[-1].removesuffix('_default')
            return json.dumps([{'Internal':True,'Labels':{'com.docker.compose.project':owner}}])
        with patch.object(bundle,'checked_output',side_effect=network):
            bundle.test_runtime(rows,['docker'],bundle.TEST_PROJECTS)
        for result in [{'Internal':False,'Labels':{}},{'Internal':True,'Labels':{'com.docker.compose.project':'production'}}]:
            with patch.object(bundle,'checked_output',return_value=json.dumps([result])):
                with self.assertRaisesRegex(ValueError,'unowned or noninternal'):
                    bundle.test_runtime(rows,['docker'],bundle.TEST_PROJECTS)
        rows[0]['NetworkSettings']['Networks']={}
        with self.assertRaisesRegex(ValueError,'no isolated'):
            bundle.test_runtime(rows,['docker'],bundle.TEST_PROJECTS)

    def test_missing_restored_bind_rejected_before_network_or_image_work(self):
        rows=generated()
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'board documents'
            rows[0]['Mounts'].append({'Type':'bind','Source':str(source),
                                     'Destination':'/srv/board','RW':False})
            with patch.object(bundle,'checked_output') as docker:
                with self.assertRaisesRegex(ValueError,'missing bind source'):
                    bundle.test_runtime(rows,['docker'],bundle.TEST_PROJECTS)
                docker.assert_not_called()
            source.mkdir()
            def network(command):
                owner=command[-1].removesuffix('_default')
                return json.dumps([{'Internal':True,'Labels':{'com.docker.compose.project':owner}}])
            with patch.object(bundle,'checked_output',side_effect=network):
                bundle.test_runtime(rows,['docker'],bundle.TEST_PROJECTS)

    def test_test_destination_refuses_remote_or_pruning_before_docker(self):
        for remote,prune in [('fixture:production','true'),(':local:/tmp/test3-backups','false'),(':local:/tmp/backups','true')]:
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory);checkout,env=fixtures.NightlyScriptTests().fixture(root)
                d=deployment(root/'deployment');(d/'.env').write_text((checkout/'.env').read_text())
                env.update(BACKUP_TEST_DEPLOYMENT=str(d),BACKUP_REMOTE_ROOT_OVERRIDE=remote,
                           BACKUP_PREFIX_OVERRIDE='test3-grouped',SKIP_BACKUP_PRUNE=prune)
                r=subprocess.run(['bash',str(checkout/'backup/backup-stack.sh')],env=env,capture_output=True,text=True)
                self.assertNotEqual(r.returncode,0)
                self.assertFalse((root/'events').exists(),r.stdout+r.stderr)

    def test_generated_grouped_producer_uses_native_names_and_preserves_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);checkout,env=fixtures.NightlyScriptTests().fixture(root)
            d=deployment(root/'deployment');(d/'.env').write_text((checkout/'.env').read_text())
            (d/'rallly/.env').write_text('RALLLY_SECRET=fixture\n')
            rows=generated();rows[0]['State']['Running']=True
            stopped=next(r for r in rows if r['Config']['Labels']['com.docker.compose.service']=='librechat-kids')
            stopped['State']['Running']=False
            # Native Test3 keeps whole writer groups stopped. An empty cold
            # record stream must not become a Docker stop/start with name ''.
            for row in rows:
                labels=row['Config']['Labels']
                project=next(p for p,n in bundle.TEST_PROJECTS.items() if n==labels['com.docker.compose.project'])
                if bundle.snapshot_group(project,labels['com.docker.compose.service']) in ('documents','communications','chat','scheduling'):
                    row['State']['Running']=False
            (root/'state.json').write_text(json.dumps(rows))
            docker=root/'bin/docker';s=docker.read_text()
            s=s.replace("elif args[:2]==['volume','ls']:","elif args[:2]==['network','inspect']:print(json.dumps([{'Internal':True,'Labels':{'com.docker.compose.project':args[-1].removesuffix('_default')}}]))\nelif args[:2]==['volume','ls']:")
            docker.write_text(s)
            env.update(BACKUP_TEST_DEPLOYMENT=str(d),BACKUP_REMOTE_ROOT_OVERRIDE=':local:'+str(root/'test3-backups'),
                       BACKUP_PREFIX_OVERRIDE='test3-grouped',SKIP_BACKUP_PRUNE='true',BACKUP_QUIESCE_MODE='grouped')
            r=subprocess.run(['bash',str(checkout/'backup/backup-stack.sh')],env=env,capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stdout+r.stderr)
            backup=next(p for p in (root/'remote').iterdir() if p.is_dir() and not p.is_symlink())
            m=bundle.validate_bundle(backup)
            self.assertEqual(m['test_source']['projects'],bundle.TEST_PROJECTS)
            events=[json.loads(x) for x in (root/'events').read_text().splitlines()]
            self.assertNotIn(['start',stopped['Name'][1:]],events)
            self.assertNotIn(['stop',''],events)
            self.assertNotIn(['start',''],events)
            self.assertNotIn(['stop','rootedops-full-test-documenso-1'],events)
            self.assertNotIn(['start','rootedops-full-test-documenso-1'],events)
            dumps=[e for e in events if e[0]=='exec' and 'pg_dump' in e]
            self.assertTrue(dumps)
            self.assertTrue(all(any('rootedops-full-test-' in arg for arg in e) for e in dumps))
            self.assertEqual((backup/'meta/backup-mode.txt').read_text().strip(),'grouped')
            self.assertIn('stop_begin',(backup/'meta/quiescence.tsv').read_text())

if __name__=='__main__':unittest.main()

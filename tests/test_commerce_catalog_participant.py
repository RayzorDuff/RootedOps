import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_commerce_catalog_reconcile import Fixture, DAY, Blocked, prepare, policy_digest
import commerce_catalog_participant as peer


class ParticipantTests(unittest.TestCase):
    def test_four_private_runtime_files(self):
        fixture = Fixture()
        fixture.rows[0]['lifecycle_state'] = 'active'
        fixture.woo['17']['tax_status'] = 'taxable'
        packet, *_ = prepare(fixture.base, fixture.snapshot(), DAY)
        previous = policy_digest(fixture.base)
        job = policy_digest(packet)
        packet.update(previous=previous, job=job)
        for party in peer.PARTIES:
            with self.subTest(party=party), tempfile.TemporaryDirectory() as directory, \
                    patch.object(peer, 'collect', side_effect=lambda *_: fixture.snapshot()), \
                    patch.object(peer.subprocess, 'run') as probe, \
                    patch.object(peer, 'datetime') as clock:
                probe.return_value.stdout = json.dumps(dict(catalog_job=job, catalog_active=packet['active'],
                                                           policy_sha256=packet['digest']))
                clock.now.return_value.date.return_value.isoformat.return_value = DAY
                path = Path(directory) / 'runtime'
                token = 'Bearer ' + 'x' * 45
                key = 'commerce_channel_tax_policy' if party == 'erp' else 'channel_tax_policy'
                peer.publish(path, {key: fixture.base, 'site_key': fixture.base['site_key'],
                                    'policy_sha256': previous, 'other': 'preserve'})
                app = peer.application(dict(party=party, runtime=path, state=directory, probe=['/test/probe'],
                    source=dict(site_key=fixture.base['site_key']), authorization=token))

                def call(action, payload=None, auth=token, code='200'):
                    raw = json.dumps(payload).encode()
                    env = dict(HTTP_AUTHORIZATION=auth, PATH_INFO='/catalog/v1/' + action,
                               REQUEST_METHOD='POST' if payload else 'GET', CONTENT_LENGTH=str(len(raw)))
                    env['wsgi.input'] = io.BytesIO(raw)
                    return json.loads(app(env, lambda status, _: self.assertEqual(status[:3], code))[0])

                observed = 'observed/' + job
                call('stage', packet, auth='wrong', code='404')
                call('stage', dict(packet, active={}), code='409')
                call('stage', packet)
                call(observed, code='409')
                self.assertEqual(peer.private_json(path)[key], fixture.base)
                for _ in range(2):
                    call('stage', packet)
                    call('activate', dict(job=job, previous=previous))
                    self.assertEqual(call(observed), dict(job=job, party=party, digest=packet['digest'],
                                                          active_sha256=policy_digest(packet['active'])))
                probe.return_value.stdout = '{}'
                call(observed, code='409')
                live = peer.private_json(path)
                self.assertEqual(live[key + '_history'][previous], fixture.base)
                self.assertEqual(live['other'], 'preserve')
                live[key]['enabled'] = False
                peer.publish(path, live)
                call(observed, code='409')

    def test_only_reviewed_unsellable_draft_projection(self):
        fixture = Fixture()
        packet, _, changes, _ = prepare(fixture.base, fixture.snapshot(), DAY)
        packet.update(job=policy_digest(packet), previous=policy_digest(fixture.base))
        change = changes['81']
        with tempfile.TemporaryDirectory() as directory, patch.object(peer, 'datetime') as clock, \
                patch.object(peer, 'collect', side_effect=lambda *_: fixture.snapshot()), \
                patch.object(peer, 'read_woo') as woo:
            clock.now.return_value.date.return_value.isoformat.return_value = DAY
            path = Path(directory) / 'runtime'
            peer.publish(path, dict(channel_tax_policy=fixture.base))
            adapter = peer.Participant(dict(party='woo', runtime=path, state=directory,
                probe=['/test/probe'], source=dict(site_key=fixture.base['site_key'])))
            adapter.execute('stage', packet)
            request = dict(job=packet['job'], change=change)
            with self.assertRaises(Blocked):
                adapter.execute('project', dict(request, change=dict(change, sku='other')))
            woo.return_value = dict(fixture.woo['17'], status='publish')
            with self.assertRaises(Blocked):
                adapter.execute('project', request)
            self.assertEqual(woo.call_count, 1)
            woo.side_effect = [dict(fixture.woo['17'], status='draft'), {},
                               dict(fixture.woo['17'], status='draft', **change['after'])]
            self.assertEqual(adapter.execute('project', request), dict(verified=packet['job']))
            self.assertEqual(woo.call_args_list[-2].kwargs, dict(body=change['after']))

    def test_interrupted_rollout_recovery_and_historical_replay_rejection(self):
        fixture = Fixture()
        fixture.rows[0]['lifecycle_state'] = 'active'
        fixture.woo['17']['tax_status'] = 'taxable'
        packet, *_ = prepare(fixture.base, fixture.snapshot(), DAY)
        previous = policy_digest(fixture.base)
        job = policy_digest(packet)
        packet.update(previous=previous, job=job)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(peer, 'collect', side_effect=lambda *_: fixture.snapshot()), \
                patch.object(peer.subprocess, 'run') as probe, \
                patch.object(peer, 'datetime') as clock:
            probe.return_value.stdout = json.dumps(dict(catalog_job=job, catalog_active=packet['active'],
                                                       policy_sha256=packet['digest']))
            clock.now.return_value.date.return_value.isoformat.return_value = DAY
            path = Path(directory) / 'runtime'
            peer.publish(path, dict(channel_tax_policy=fixture.base, site_key=fixture.base['site_key'],
                                    policy_sha256=previous))
            adapter = peer.Participant(dict(party='worker', runtime=path, state=directory,
                                            probe=['/test/probe'], source=dict(site_key=fixture.base['site_key'])))
            # Stage then recover before activation (interrupted rollout).
            adapter.execute('stage', packet)
            self.assertTrue((Path(directory) / 'pending.json').exists())
            rec = adapter.execute('recover', dict(job=job, previous=previous, rollback=False))
            self.assertEqual(rec, dict(recovered=job, active_digest=previous, rolled_back=False))
            self.assertFalse((Path(directory) / 'pending.json').exists())
            # Stage + activate, then reject stale/historical replay and verify authorized rollback.
            adapter.execute('stage', packet)
            adapter.execute('activate', dict(job=job, previous=previous))
            # Stale previous digest must be rejected on stage.
            stale_packet = dict(packet, previous='0' * 64)
            with self.assertRaises(Blocked):
                adapter.execute('stage', stale_packet)
            # Authorized rollback restores previous policy digest.
            rb = adapter.execute('recover', dict(job=job, previous=previous, rollback=True))
            self.assertEqual(rb, dict(recovered=job, active_digest=previous, rolled_back=True))
            self.assertEqual(policy_digest(peer.private_json(path)['channel_tax_policy']), previous)

    def test_non_loopback_binding_requires_tls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'runtime'
            peer.publish(path, dict(channel_tax_policy={}))
            with self.assertRaises(Blocked):
                peer.build_server(dict(party='worker', runtime=path, state=directory, port=0,
                                       bind='0.0.0.0', probe=['/test/probe'],
                                       source=dict(site_key='danks.store'),
                                       authorization='Bearer ' + 'x' * 45))

    def test_rollback_restores_catalog_active_mappings_and_allows_subsequent_cycle(self):
        fixture = Fixture()
        fixture.rows[0]['lifecycle_state'] = 'active'
        fixture.woo['17']['tax_status'] = 'taxable'
        packet, *_ = prepare(fixture.base, fixture.snapshot(), DAY)
        previous = policy_digest(fixture.base)
        job = policy_digest(packet)
        packet.update(previous=previous, job=job)
        prior_active = {'999': {'sku': 'PRIOR-SKU', 'erp_item_code': 'ERP-PRIOR', 'ecommerce_id': 62}}
        prior_job = 'a' * 64
        for party in peer.PARTIES:
            with self.subTest(party=party), tempfile.TemporaryDirectory() as directory, \
                    patch.object(peer, 'collect', side_effect=lambda *_: fixture.snapshot()), \
                    patch.object(peer.subprocess, 'run') as probe, \
                    patch.object(peer, 'datetime') as clock:
                probe.return_value.stdout = json.dumps(dict(catalog_job=job, catalog_active=packet['active'],
                                                           policy_sha256=packet['digest']))
                clock.now.return_value.date.return_value.isoformat.return_value = DAY
                path = Path(directory) / 'runtime'
                key = 'commerce_channel_tax_policy' if party == 'erp' else 'channel_tax_policy'
                initial = {
                    key: fixture.base,
                    'site_key': fixture.base['site_key'],
                    'policy_sha256': previous,
                    'catalog_job': prior_job,
                    'catalog_active': prior_active,
                }
                if party == 'checkout':
                    initial['mappings'] = prior_active
                peer.publish(path, initial)
                adapter = peer.Participant(dict(party=party, runtime=path, state=directory,
                                                probe=['/test/probe'],
                                                source=dict(site_key=fixture.base['site_key'])))
                adapter.execute('stage', packet)
                adapter.execute('activate', dict(job=job, previous=previous))
                live_after_activate = peer.private_json(path)
                self.assertEqual(live_after_activate['catalog_active'], packet['active'])
                if party == 'checkout':
                    self.assertEqual(live_after_activate['mappings'], packet['active'])

                rb = adapter.execute('recover', dict(job=job, previous=previous, rollback=True))
                self.assertEqual(rb, dict(recovered=job, active_digest=previous, rolled_back=True))
                restored = peer.private_json(path)
                self.assertEqual(policy_digest(restored[key]), previous)
                self.assertEqual(restored['catalog_job'], prior_job)
                self.assertEqual(restored['catalog_active'], prior_active)
                if party == 'checkout':
                    self.assertEqual(restored['mappings'], prior_active)
                if party == 'woo':
                    self.assertEqual(restored['policy_sha256'], previous)
                self.assertFalse((Path(directory) / 'pending.json').exists())
                self.assertFalse((Path(directory) / (job + '.json')).exists())

                # Subsequent clean cycle after rollback succeeds without wedging.
                self.assertEqual(adapter.execute('stage', packet),
                                 dict(staged=job, compatible=True, retained=previous))
                self.assertEqual(adapter.execute('activate', dict(job=job, previous=previous)),
                                 dict(active=job))
                self.assertEqual(adapter.execute('observed', dict(job=job)),
                                 dict(job=job, party=party, digest=packet['digest'],
                                      active_sha256=policy_digest(packet['active'])))

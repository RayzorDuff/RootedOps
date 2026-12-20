from copy import deepcopy
from pathlib import Path
import sqlite3
import sys
import unittest

from test_commerce_catalog_tax import fixtures, DAY
from test_commerce_checkout_tax import NOW

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from commerce_catalog_reconcile import cycle, initialize, policy_digest, Blocked, prepare, recover


class Fixture:
    def __init__(self):
        row, self.links, self.woo, self.base = fixtures()
        self.rows = [row]
        row['lifecycle_state'] = 'draft'
        self.woo['17']['tax_status'] = 'none'
        self.base.update(enabled=True, prepayment_required=True, valid_from=DAY, valid_through=DAY)
        self.calls = []
        self.writes = []
        self.commits = {}
        self.revocations = []
        self.fail = None

    def snapshot(self):
        return deepcopy((self.rows, self.links, self.woo))

    def mp(self, p):
        if p['action'] == 'commit':
            self.commits.setdefault(p['job'], p)
            if self.fail == 'ack':
                raise TimeoutError('sensitive')
            return dict(committed=p['digest'])
        if p['action'] == 'revoke':
            self.revocations.append(p)
            return dict(revoked=p['digest'])

    def project(self, job, change):
        self.writes.append(change)
        self.woo[change['id']].update(change['after'])

    def peer(self, party, action, packet):
        self.calls.append((party, action))
        if action == 'stage':
            self.packet = packet
            return dict(staged=packet['job'], retained=packet['previous'], compatible=True)
        if action == 'activate':
            return dict(active=packet['job'])
        if action == 'recover':
            return dict(recovered=packet['job'], active_digest=packet['previous'], rolled_back=packet.get('rollback', False))
        if self.fail == party:
            raise ValueError('sensitive')
        return dict(party=party, digest=self.packet['digest'], job=packet['job'],
                    active_sha256=policy_digest(self.packet['active']))


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        self.api = Fixture()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        initialize(self.db, self.api.base)

    def test_no_checkout_before_activation_and_replay(self):
        api = self.api
        self.assertEqual(cycle(api, self.db, NOW), 'ready')
        self.assertEqual(api.packet['active'], {})
        self.assertEqual(api.woo['17']['tax_status'], 'taxable')
        self.assertEqual(len(api.calls), 12)
        self.assertEqual(cycle(api, self.db, NOW + 1), 'ready')
        self.assertEqual(len(api.calls), 16)
        api.fail = 'woo'
        self.assertEqual(cycle(api, self.db, NOW + 1), 'policy_pending')
        api.fail = None
        self.assertEqual(self.db.execute('SELECT count(*) FROM policies').fetchone()[0], 2)
        api.rows[0].update(lifecycle_state='active', revision=2)
        self.assertEqual(cycle(api, self.db, NOW + 2), 'ready')
        self.assertEqual(set(api.packet['active']), {'17'})

    def test_interruption_and_bounded_failure(self):
        api = self.api
        api.fail = 'woo'
        for offset in (0, 60, 180, 420, 1000):
            cycle(api, self.db, NOW + offset)
        self.assertFalse(api.commits)
        self.assertEqual(len(api.writes), 1)
        self.assertEqual(self.db.execute('SELECT attempts,state FROM jobs').fetchone(), (4, 'sync_failed'))
        self.assertNotIn('sensitive', str(list(self.db.iterdump())))

    def test_lost_commit_ack(self):
        self.api.fail = 'ack'
        self.assertEqual(cycle(self.api, self.db, NOW), 'policy_pending')
        self.api.fail = None
        self.assertEqual(cycle(self.api, self.db, NOW + 60), 'ready')
        self.assertEqual(len(self.api.commits), 1)
        self.assertEqual(len(self.api.writes), 1)

    def test_business_terms_are_pinned(self):
        changed = deepcopy(self.api.base)
        changed['freight_policies'] = {}
        with self.assertRaises(Blocked):
            initialize(self.db, changed)
        self.api.base['item_classes']['ERP-F'] = 'shipping'
        with self.assertRaises(Blocked):
            prepare(self.api.base, self.api.snapshot(), DAY)

    def test_pending_review_does_not_replace_active_products(self):
        api = self.api
        api.rows.append(dict(api.rows[0], ecommerce_id=82, product_id=19))
        api.links['82'] = dict(api.links['81'], ecommerce_id=82, product_id=19, review=None)
        api.woo['19'] = dict(api.woo['17'], id=19)
        api.rows[0]['lifecycle_state'] = 'active'
        api.woo['17']['tax_status'] = 'taxable'
        self.assertEqual(cycle(api, self.db, NOW), 'ready')
        self.assertEqual(set(api.packet['active']), {'17'})
        self.assertEqual(api.woo['19']['tax_status'], 'none')

    def test_failed_observation_revokes_prior_readiness(self):
        api = self.api
        self.assertEqual(cycle(api, self.db, NOW), 'ready')
        self.assertEqual(api.revocations, [])
        api.fail = 'checkout'
        self.assertEqual(cycle(api, self.db, NOW + 10), 'policy_pending')
        self.assertEqual(len(api.revocations), 1)
        self.assertEqual(api.revocations[0]['reason'], 'observation_failed')
        self.assertEqual(api.revocations[0]['digest'], api.packet['digest'])

    def test_authorized_recovery_of_interrupted_rollout(self):
        api = self.api
        api.fail = 'woo'
        self.assertEqual(cycle(api, self.db, NOW), 'policy_pending')
        job = self.db.execute('SELECT job FROM jobs').fetchone()[0]
        api.fail = None
        result = recover(api, self.db, job, NOW + 30, rollback=True)
        self.assertEqual(result['recovered'], job)
        self.assertEqual(set(result['parties']), {'erp', 'worker', 'woo', 'checkout'})
        self.assertEqual(len(api.revocations), 1)
        self.assertEqual(api.revocations[0]['reason'], 'interrupted_rollout')
        self.assertEqual(self.db.execute('SELECT state,attempts FROM jobs WHERE job=?', (job,)).fetchone(),
                         ('recovered', 0))

    def test_rollback_of_committed_job_reconciles_channel_current_and_allows_clean_next_cycle(self):
        api = self.api
        seed = policy_digest(api.base)
        self.assertEqual(cycle(api, self.db, NOW), 'ready')
        job = self.db.execute('SELECT job FROM jobs').fetchone()[0]
        committed_digest = self.db.execute('SELECT current FROM channel WHERE id=1').fetchone()[0]
        self.assertEqual(committed_digest, api.packet['digest'])
        self.assertNotEqual(committed_digest, seed)

        # Without rollback=True, recovering the already-committed channel policy is blocked.
        with self.assertRaises(Blocked):
            recover(api, self.db, job, NOW + 10, rollback=False)

        # With rollback=True, channel.current is restored to seed and a subsequent cycle succeeds.
        result = recover(api, self.db, job, NOW + 20, rollback=True)
        self.assertEqual(result['current_digest'], seed)
        self.assertEqual(self.db.execute('SELECT current FROM channel WHERE id=1').fetchone()[0], seed)
        self.assertEqual(self.db.execute('SELECT state,attempts,due FROM jobs WHERE job=?', (job,)).fetchone(),
                         ('recovered', 0, 0))
        self.assertEqual(len(api.revocations), 1)
        self.assertEqual(api.revocations[0]['reason'], 'interrupted_rollout')

        # Subsequent cycle uses seed as previous and commits cleanly without wedging.
        self.assertEqual(cycle(api, self.db, NOW + 30), 'ready')
        self.assertEqual(api.packet['previous'], seed)
        self.assertEqual(self.db.execute('SELECT current FROM channel WHERE id=1').fetchone()[0],
                         api.packet['digest'])

    def test_rollback_clears_uncertain_commit_state(self):
        api = self.api
        api.fail = 'ack'
        self.assertEqual(cycle(api, self.db, NOW), 'policy_pending')
        job = self.db.execute('SELECT job FROM jobs').fetchone()[0]
        api.fail = None
        recover(api, self.db, job, NOW + 10, rollback=True)
        # Re-running cycle after recovery completes cleanly.
        self.assertEqual(cycle(api, self.db, NOW + 20), 'ready')
        self.assertEqual(self.db.execute('SELECT state FROM jobs WHERE job=?', (job,)).fetchone()[0], 'ready')

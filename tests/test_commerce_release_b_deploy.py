import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'integrations' / 'commerce'))
import deploy_commerce_release_b as deploy  # noqa: E402
import commerce_gift_policy as gift_policy  # noqa: E402
import commerce_gift_batch_stage as gift_stage  # noqa: E402
import private_config  # noqa: E402


SAMPLE_ENV = dict(
    COMMERCE_LIVE_INBOX_DSN='postgresql://inbox:synthetic@127.0.0.1/inbox',
    COMMERCE_LIVE_MP_DSN='postgresql://mp:synthetic@127.0.0.1/mp',
    COMMERCE_LIVE_WEBHOOK_SECRET='w' * 40,
    COMMERCE_ORDER_OPERATOR_TOKEN='o' * 50,
    COMMERCE_OPERATOR_INBOX_DSN='postgresql://read_inbox@127.0.0.1/inbox',
    COMMERCE_OPERATOR_MP_DSN='postgresql://read_mp@127.0.0.1/mp',
    ERP_AUTHORIZATION='token synthetic:synthetic',
    WOO_AUTHORIZATION='Basic c3ludGhldGljOnN5bnRoZXRpYw==',
    COMMERCE_WOO_FULFILLMENT_AUTHORIZATION='Basic d3BfYXBwX3VzZXI6d3BfYXBwX3Bhc3M=',
    COMMERCE_CAPTURE_EVIDENCE_KEY='c' * 40,
    COMMERCE_CHANNEL_TAX_EVIDENCE_KEY='t' * 40,
    COMMERCE_CHECKOUT_TAX_TOKEN='x' * 48,
    COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY='e' * 40,
    CLOVER_LIVE_MERCHANT_ID='SYNTHETICMERCHANT',
    CLOVER_LIVE_PRIVATE_KEY='k' * 40,
    COMMERCE_CATALOG_MP_DSN='postgresql://catalog:synthetic@127.0.0.1/mp',
    COMMERCE_CATALOG_PARTICIPANT_ERP_TOKEN='1' * 48,
    COMMERCE_CATALOG_PARTICIPANT_WORKER_TOKEN='2' * 48,
    COMMERCE_CATALOG_PARTICIPANT_WOO_TOKEN='3' * 48,
    COMMERCE_CATALOG_PARTICIPANT_CHECKOUT_TOKEN='4' * 48,
    COMMERCE_CATALOG_PARTICIPANT_TOKEN='5' * 48,
    COMMERCE_CATALOG_ERP_ORIGIN='https://erp.example.test',
    COMMERCE_CATALOG_WOO_ORIGIN='https://shop.example.test',
    COMMERCE_CATALOG_ERP_READ_AUTHORIZATION='token reader:synthetic',
    COMMERCE_CATALOG_REQUESTS_TOKEN='6' * 48,
    COMMERCE_CATALOG_METADATA_TOKEN='7' * 48,
)


class ReleaseBDeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.systemd = self.root / 'systemd'
        self.run_dir = self.root / 'run'
        self.etc_dir = self.root / 'etc'
        self.etc_dir.mkdir()
        self.dotenv = self.root / '.env'
        self.dotenv.write_text(''.join(f'{k}={v}\n' for k, v in SAMPLE_ENV.items()))
        os.chmod(self.dotenv, 0o600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_install_stages_units_and_env_without_activating_writers(self):
        units = deploy.install_units(ROOT, self.systemd)
        self.assertEqual(len(units), len(deploy.SYSTEMD_UNITS) + len(deploy.standing.BOOT_UNITS))
        roles = deploy.project_roles(self.dotenv, self.run_dir,
                                     ['operator', 'receiver', 'checkout-tax', 'catalog-tax', 'worker'])
        self.assertEqual(len(roles), 5)
        report = deploy.build_readiness_report(ROOT, self.systemd, self.run_dir,
                                               etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertTrue(report['all_units_match'])
        self.assertTrue(report['writers_fenced'])
        self.assertEqual(report['active_authorization_markers'], [])
        # Ensure zero secret leakage in readiness report.
        rendered = json.dumps(report)
        for secret in (SAMPLE_ENV['COMMERCE_ORDER_OPERATOR_TOKEN'], SAMPLE_ENV['CLOVER_LIVE_PRIVATE_KEY'],
                       SAMPLE_ENV['ERP_AUTHORIZATION'], 'postgresql://'):
            self.assertNotIn(secret, rendered)

    def test_preserve_operator_unit_and_block_unsafe_host_plan(self):
        self.systemd.mkdir()
        operator = self.systemd / 'rootedops-order-operator.service'
        operator.write_text('existing standalone unit\n')
        deploy.install_units(ROOT, self.systemd, preserve_operator=True)
        self.assertEqual(operator.read_text(), 'existing standalone unit\n')
        self.run_dir.mkdir()
        (self.run_dir / 'usps-production-authorized').write_text('synthetic')
        plan = deploy.host_install_plan(
            ROOT, self.systemd, self.run_dir, self.etc_dir,
            self.root / 'no-standalone', self.dotenv, ['worker'],
            runtime_root=self.root / 'missing-runtime')
        self.assertFalse(plan['ok'])
        self.assertIn('active_authorization_markers', plan['blockers'])
        self.assertIn('runtime_venv_not_ready', plan['blockers'])
        self.assertTrue((self.run_dir / 'usps-production-authorized').exists())
        self.assertNotIn('postgresql://', json.dumps(plan))

    def test_legacy_config_migration_preserves_identities_and_fences_writers(self):
        legacy = self.etc_dir / 'legacy.json'
        legacy.write_text(json.dumps(dict(
            enabled=True, mode='review', site_key='danks.store',
            automation_enabled=True, automatic_capture=True, publication_enabled=True,
            draft_policy=dict(company='Dank Mushrooms', selling_price_list='Standard Selling',
                              guest_customer='Guest', shipping_item='SHIP-1'),
            cutoff='2026-12-10T00:00:00Z',
        )))
        os.chmod(legacy, 0o600)
        migrated = self.etc_dir / 'commerce-order.json'
        summary = deploy.migrate_legacy_config(legacy, migrated)
        self.assertTrue(summary['migrated'])
        self.assertFalse(summary['automation_enabled'])
        self.assertFalse(summary['automatic_capture'])
        self.assertFalse(summary['publication_enabled'])
        self.assertEqual(stat.S_IMODE(migrated.stat().st_mode), 0o600)
        data = json.loads(migrated.read_text())
        self.assertEqual(data['cutoff'], '2026-12-10T00:00:00Z')
        self.assertEqual(data['site_key'], 'danks.store')
        self.assertEqual(data['release_b_schema_version'], 1)

    def test_gated_activation_and_rollback_fencing(self):
        cfg = self.etc_dir / 'commerce-order.json'
        cfg.write_text(json.dumps(dict(enabled=True, mode='review', site_key='danks.store')))
        os.chmod(cfg, 0o600)
        actual_sha = hashlib.sha256(cfg.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            deploy.activate_component('admission', self.run_dir, cfg, '0' * 64)
        res = deploy.activate_component('catalog-participants', self.run_dir, cfg, actual_sha)
        self.assertEqual(len(res['markers']), 4)
        report = deploy.build_readiness_report(ROOT, self.systemd, self.run_dir, config_path=cfg,
                                               etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertFalse(report['writers_fenced'])
        rb = deploy.rollback_component('all', self.run_dir)
        self.assertTrue(rb['writers_fenced'])
        self.assertEqual(rb['remaining_markers'], [])
        report_after = deploy.build_readiness_report(ROOT, self.systemd, self.run_dir, config_path=cfg,
                                                     etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertTrue(report_after['writers_fenced'])

    def test_admission_gate_requires_the_staged_ordinary_policy(self):
        self.run_dir.mkdir()
        credential = self.run_dir / 'commerce-order.json'
        config = dict(automation_enabled=True, automatic_capture=True,
                      channel_tax_policy=dict(enabled=True, policy_id='tax', prepayment_required=False),
                      routine_order_policy=dict(enabled=True, policy_id='ordinary', tax_policy_id='tax'))
        credential.write_text(json.dumps(config))
        credential.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'matching enabled ordinary'):
            deploy.activate_component('admission', self.run_dir, credential, deploy.sha256_file(credential))
        config['channel_tax_policy']['prepayment_required'] = True
        credential.write_text(json.dumps(config))
        other = self.etc_dir / credential.name
        other.write_bytes(credential.read_bytes())
        other.chmod(0o600)
        with self.assertRaisesRegex(ValueError, 'exact staged service credential'):
            deploy.activate_component('admission', self.run_dir, other, deploy.sha256_file(other))
        deploy.activate_component('admission', self.run_dir, credential, deploy.sha256_file(credential))
        self.assertTrue((self.run_dir / 'commerce-order-worker-authorized').is_file())

    def test_christmas_gift_batch_policy_renders_distinct_owner_distribution(self):
        base = dict(
            enabled=True, mode='review', site_key='danks.store',
            draft_policy=dict(company='Dank Mushrooms LLC', selling_price_list='Standard Selling',
                              guest_customer='Web Guest', shipping_item='SHIP-CO'),
        )
        batch = dict(
            policy_id='xmas-2026-gifts',
            erp_site='erp.dankmushrooms.net',
            valid_from='2026-12-14',
            valid_through='2026-12-31',
            coupon_code='xmasgift2026',
            review_reference='ACCT-2026-OWNER-DIST-01',
            shipping_method='free_shipping:3',
            max_discount='150.00',
            item_classes={'ITEM-LION': 'grocery_food', 'ITEM-KIT': 'cultivation_supply'},
            destinations=[
                dict(
                    address=dict(address_1='100 Main St', city='Greeley', state='CO', postcode='80631', country='US'),
                    evidence_id='EV-GIFT-01',
                    source_reference='CO-GIS-2026-12',
                    freight_review_reference='FREIGHT-FREE-01',
                    fee_review_reference='CO-RDF-ZERO-01',
                ),
                dict(
                    address=dict(address_1='200 Oak Ave', city='Fort Collins', state='CO', postcode='80521', country='US'),
                    evidence_id='EV-GIFT-02',
                    source_reference='CO-GIS-2026-12',
                    freight_review_reference='FREIGHT-FREE-01',
                    fee_review_reference='CO-RDF-ZERO-01',
                ),
            ],
        )
        worker, erp = gift_policy.render(base, batch)
        # Eligible gift batch enables unattended gift-only admission while keeping capture/publication off.
        self.assertTrue(worker['automation_enabled'])
        self.assertFalse(worker['automatic_capture'])
        self.assertFalse(worker['publication_enabled'])
        self.assertTrue(worker['routine_order_policy']['gift_only'])
        self.assertEqual(worker['routine_order_policy']['gift_coupon_code'], 'xmasgift2026')
        # ERP policy explicitly records owner_distribution (distinct from promotional_expense) and 2 destinations.
        owner_dist = erp['commerce_routine_order']['owner_distribution']
        self.assertEqual(owner_dist['review_reference'], 'ACCT-2026-OWNER-DIST-01')
        self.assertEqual(len(owner_dist['destinations']), 2)
        self.assertEqual(owner_dist['items'], ['ITEM-KIT', 'ITEM-LION'])

    def test_preflight_accept_and_private_bind_checks(self):
        cfg = self.etc_dir / 'commerce-order.json'
        cfg.write_text(json.dumps(dict(enabled=False, mode='review', site_key='danks.store')))
        os.chmod(cfg, 0o600)
        self.assertTrue(deploy.validate_private_bind('127.0.0.1'))
        self.assertTrue(deploy.validate_private_bind('172.18.0.1'))
        self.assertFalse(deploy.validate_private_bind('0.0.0.0'))
        self.assertFalse(deploy.validate_private_bind('8.8.8.8'))
        pre = deploy.preflight_checks(ROOT, self.systemd, self.run_dir,
                                      dotenv=self.dotenv, config_path=cfg, operator_bind='127.0.0.1',
                                      etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertTrue(pre['ok'])
        bad_pre = deploy.preflight_checks(ROOT, self.systemd, self.run_dir,
                                          dotenv=self.dotenv, config_path=cfg, operator_bind='0.0.0.0',
                                          etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertFalse(bad_pre['ok'])
        deploy.install_units(ROOT, self.systemd)
        acc = deploy.operational_acceptance(ROOT, self.systemd, self.run_dir, config_path=cfg,
                                            etc_dir=self.etc_dir, standalone_root=self.root / 'no-standalone')
        self.assertTrue(acc['ok'])
        self.assertTrue(acc['backup_timer_fence_valid'])

    def test_private_config_rejects_non_credential_group_readable_and_symlinks(self):
        cfg = self.etc_dir / 'commerce-order.json'
        cfg.write_text('{"site_key": "danks.store"}')
        os.chmod(cfg, 0o600)
        self.assertEqual(private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'}),
                         {'site_key': 'danks.store'})
        os.chmod(cfg, 0o640)
        with self.assertRaises(ValueError):
            private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'})
        os.chmod(cfg, 0o440)
        # Outside /run/credentials/<unit>.service, 0440 MUST still be rejected.
        with self.assertRaises(ValueError):
            private_config.read_private_json(cfg, expected_credential_names={'commerce-order.json'})
        link = self.etc_dir / 'link.json'
        link.symlink_to(cfg)
        with self.assertRaises(OSError):
            private_config.read_private_json(link)

    def test_partial_standalone_operator_preserved_and_failure_injection_detected(self):
        # Simulate existing production standalone operator layout.
        standalone = self.root / 'opt-standalone'
        (standalone / '.venv' / 'bin').mkdir(parents=True)
        op_cfg = self.etc_dir / 'commerce-order-operator.json'
        op_env = self.etc_dir / 'commerce-order-operator.env'
        op_cfg.write_text('{"mode":"operator"}')
        op_env.write_text('COMMERCE_ORDER_OPERATOR_TOKEN=' + 'x' * 50 + '\n')
        os.chmod(op_cfg, 0o600)
        os.chmod(op_env, 0o600)
        dropin_dir = self.systemd / 'rootedops-order-operator.service.d'
        dropin_dir.mkdir(parents=True)
        (dropin_dir / 'standalone.conf').write_text('[Service]\nEnvironmentFile=/etc/rootedops/commerce-order-operator.env\n')

        # Preflight detects standalone operator and fails on missing venv psycopg or missing dotenv vars.
        bad_venv = deploy.preflight_checks(ROOT, self.systemd, self.run_dir,
                                           dotenv=self.dotenv, venv_dir=standalone / '.venv',
                                           etc_dir=self.etc_dir, standalone_root=standalone)
        self.assertFalse(bad_venv['ok'])
        bad_dotenv = self.root / 'bad.env'
        bad_dotenv.write_text('COMMERCE_LIVE_INBOX_DSN=postgresql://x/y\n')
        os.chmod(bad_dotenv, 0o600)
        missing_vars = deploy.preflight_checks(ROOT, self.systemd, self.run_dir,
                                               dotenv=bad_dotenv, roles=['worker'],
                                               etc_dir=self.etc_dir, standalone_root=standalone)
        self.assertFalse(missing_vars['ok'])

        # Install units; standalone drop-in and operator files remain untouched.
        deploy.install_units(ROOT, self.systemd)
        self.assertTrue((dropin_dir / 'standalone.conf').is_file())
        self.assertEqual(op_cfg.read_text(), '{"mode":"operator"}')

        # Failure injection: interrupted activation (only 2 of 4 catalog-participant markers).
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / 'catalog-participant-erp-authorized').write_text('partial\n')
        (self.run_dir / 'catalog-participant-woo-authorized').write_text('partial\n')
        report = deploy.build_readiness_report(ROOT, self.systemd, self.run_dir,
                                               etc_dir=self.etc_dir, standalone_root=standalone)
        self.assertTrue(report['interrupted_activation'])
        self.assertIn('catalog-participants', report['interruption_detail']['partial_components'])
        self.assertTrue(report['standalone_operator']['present'])
        acc_fail = deploy.operational_acceptance(ROOT, self.systemd, self.run_dir,
                                                 etc_dir=self.etc_dir, standalone_root=standalone)
        self.assertFalse(acc_fail['ok'])

        # Rollback clears interrupted markers and preserves standalone operator files.
        rb = deploy.rollback_component('all', self.run_dir)
        self.assertTrue(rb['writers_fenced'])
        self.assertEqual(op_cfg.read_text(), '{"mode":"operator"}')
        acc_ok = deploy.operational_acceptance(ROOT, self.systemd, self.run_dir,
                                               etc_dir=self.etc_dir, standalone_root=standalone)
        self.assertTrue(acc_ok['ok'])

    def test_christmas_gift_batch_staging_tool_consolidates_reviews_and_renders_idempotently(self):
        worker_cfg = dict(
            enabled=True, mode='review', site_key='danks.store',
            draft_policy=dict(company='Dank Mushrooms LLC', selling_price_list='Standard Selling',
                              guest_customer='Web Guest', shipping_item='SHIP-CO'),
        )
        orders = [
            dict(
                id=101, total='0.00', discount_total='45.00',
                coupon_lines=[dict(code='XmasGift2026')],
                shipping_lines=[dict(method_id='free_shipping', instance_id='3')],
                shipping=dict(address_1='100 Main St', city='Greeley', state='CO', postcode='80631', country='US'),
                line_items=[dict(sku='ITEM-LION', quantity=1)],
            ),
            dict(
                id=102, total='25.00', discount_total='10.00',
                coupon_lines=[dict(code='XmasGift2026')],
                shipping_lines=[dict(method_id='free_shipping', instance_id='3')],
                shipping=dict(address_1='100 Main St', city='Greeley', state='CO', postcode='80631', country='US'),
                line_items=[dict(sku='ITEM-LION', quantity=1)],
            ),
        ]
        classifications = {'ITEM-LION': 'grocery_food'}
        # First pass without destination/accounting approvals: refuses to invent approvals.
        first = gift_stage.stage_gift_batch(
            orders, classifications, worker_cfg,
            policy_id='xmas-2026', erp_site='erp.dankmushrooms.net',
            valid_from='2026-12-14', valid_through='2026-12-31',
            coupon_code='xmasgift2026', max_discount='150.00',
        )
        self.assertFalse(first['review_packet']['ready_to_render'])
        self.assertIsNone(first['rendered'])
        self.assertEqual(first['review_packet']['included_order_ids'], ['101'])
        self.assertEqual(first['review_packet']['ineligible_orders'][0]['order_id'], '102')
        dest_id = first['review_packet']['destination_identities'][0]
        # Second pass with reviewed approvals: renders worker + ERP gift configs cleanly.
        approvals = dict(destinations={
            dest_id: dict(
                evidence_id='EV-CO-01', source_reference='CO-GIS-2026-12',
                freight_review_reference='FREIGHT-FREE-01', fee_review_reference='RDF-ZERO-01',
            )
        })
        second = gift_stage.stage_gift_batch(
            orders, classifications, worker_cfg,
            policy_id='xmas-2026', erp_site='erp.dankmushrooms.net',
            valid_from='2026-12-14', valid_through='2026-12-31',
            coupon_code='xmasgift2026', max_discount='150.00',
            review_reference='ACCT-2026-GIFT-01', approvals=approvals,
        )
        self.assertTrue(second['review_packet']['ready_to_render'])
        self.assertIsNotNone(second['rendered'])
        self.assertTrue(second['rendered']['worker']['routine_order_policy']['gift_only'])
        self.assertEqual(second['rendered']['erp']['commerce_routine_order']['owner_distribution']['review_reference'],
                         'ACCT-2026-GIFT-01')

    def test_in_place_upgrade_allows_existing_usps_and_operator_markers_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            systemd = t / 'systemd'
            run = t / 'run'
            etc = t / 'etc'
            systemd.mkdir(); run.mkdir(); etc.mkdir()
            dotenv = t / '.env'
            dotenv.write_text('\n'.join([
                'COMMERCE_OPERATOR_INBOX_DSN=postgresql://reader:pw@127.0.0.1:5432/commerce_test',
                'COMMERCE_OPERATOR_MP_DSN=postgresql://reader:pw@127.0.0.1:5432/mushroomprocess_bridge',
                'COMMERCE_ORDER_OPERATOR_TOKEN=' + 'a' * 64,
            ]) + '\n')
            dotenv.chmod(0o600)
            op_cfg = etc / 'commerce-order-operator.json'
            op_cfg.write_text('{"enabled":true,"mode":"review"}\n')
            op_cfg.chmod(0o600)
            (systemd / 'rootedops-order-operator.service').write_text('[Unit]\n')
            (run / 'usps-production-authorized').write_text('')
            (run / 'commerce-order-operator-authorized').write_text('')
            for name in ('mp-shipping.env', 'commerce-order-operator.env',
                         'commerce-order-operator-authorized', 'usps-production-authorized'):
                (run / name).touch(mode=0o600)
                (run / name).chmod(0o600)
            runtime = t / 'runtime'
            (runtime / 'integrations/commerce').mkdir(parents=True)
            (runtime / 'scripts').mkdir(parents=True)
            (runtime / 'integrations/commerce/production_order.py').write_text('# stub\n')
            (runtime / 'scripts/commerce_catalog_participant.py').write_text('# stub\n')
            (runtime / 'scripts/commerce_catalog_endpoint.py').write_text('# stub\n')
            (runtime / 'integrations/commerce/catalog_automation.py').write_text('# stub\n')
            (runtime / 'scripts/commerce_tax_metadata_endpoint.py').write_text('# stub\n')
            (runtime / 'integrations/commerce/co_admin_metadata.py').write_text('# stub\n')
            fake_venv = runtime / '.commerce-venv/bin'
            fake_venv.mkdir(parents=True)
            (fake_venv / 'python').write_text('#!/bin/sh\nexit 0\n')
            (fake_venv / 'python').chmod(0o755)

            # Default fresh-cutover plan blocks on usps-production-authorized
            fresh = deploy.host_install_plan(ROOT, systemd, run, etc, None, dotenv, ['operator'],
                                             runtime_root=runtime, in_place_upgrade=False)
            self.assertIn('active_authorization_markers', fresh['blockers'])

            # In-place upgrade allows existing authorized USPS & operator markers
            upgrade = deploy.host_install_plan(ROOT, systemd, run, etc, None, dotenv, ['operator'],
                                               runtime_root=runtime, in_place_upgrade=True)
            self.assertTrue(upgrade['ok'], upgrade)

            # Unapproved writer marker MUST still block even during in-place upgrade
            (run / 'commerce-order-worker-authorized').touch(mode=0o600)
            blocked = deploy.host_install_plan(ROOT, systemd, run, etc, None, dotenv, ['operator'],
                                               runtime_root=runtime, in_place_upgrade=True)
            self.assertIn('active_authorization_markers', blocked['blockers'])

    def test_in_place_upgrade_accepts_the_stock_marker_only_for_the_installed_policy_and_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, etc = Path(tmp) / 'run', Path(tmp) / 'etc'
            run.mkdir(); etc.mkdir()
            def write(path, text):
                path.write_text(text); path.chmod(0o600)
            write(etc / 'commerce-stock.json', '{}'); write(run / 'commerce-stock.env', 'X=1\n')
            marker = run / 'commerce-stock-authorized'
            write(marker, f"stock:{deploy.sha256_file(etc / 'commerce-stock.json')}\n"
                          f"projection:{deploy.sha256_file(run / 'commerce-stock.env')}\ntarget:{'a' * 64}\n")
            blockers = []
            self.assertEqual(deploy.upgrade_authorizations(run, etc, [marker.name], blockers), {'stock'})
            self.assertEqual(blockers, [])
            for path in (etc / 'commerce-stock.json', run / 'commerce-stock.env'):
                keep = path.read_text(); write(path, keep + ' '); blockers = []
                deploy.upgrade_authorizations(run, etc, [marker.name], blockers)
                self.assertEqual(blockers, ['active_authorization_markers']); write(path, keep)
            marker.unlink(); write(run / 'commerce-order.json', '{}'); write(run / 'commerce-order-receiver-authorized', 'receiver:x\n')
            write(run / 'commerce-order-receiver.env', ''); write(run / 'commerce-order-worker.env', '')
            digest = deploy.sha256_file(run / 'commerce-order.json')
            for component, role in (('admission', 'worker'), ('gift-admission', 'gift-worker')):
                write(run / 'commerce-order-worker-authorized', f'{component}:{digest}\n'); blockers = []
                roles = deploy.upgrade_authorizations(run, etc, ['commerce-order-worker-authorized', 'commerce-order-receiver-authorized'], blockers)
                self.assertEqual((roles, blockers), ({role, 'receiver'}, []))
            write(run / 'commerce-order-worker-authorized', f'gift-admission:{"0" * 64}\n'); blockers = []
            deploy.upgrade_authorizations(run, etc, ['commerce-order-worker-authorized'], blockers)
            self.assertEqual(blockers, ['active_authorization_markers'])
        self.assertLessEqual({'rootedops-stock-publisher', 'rootedops-commerce-notifications', 'rootedops-woo-scheduler'}, set(deploy.SCHEDULED))

    def test_only_the_preflight_of_a_draining_caller_accepts_running_workers(self):
        plan = dict(ok=True, blockers=[], active_services=['rootedops-order-admission.timer'], preserve_operator=False)
        for extra, code in ((['--dry-run', '--caller-drains-workers'], 0), (['--dry-run'], 1), (['--caller-drains-workers'], 1)):
            with self.subTest(extra), patch.object(deploy, 'host_install_plan', lambda *a, **k: json.loads(json.dumps(plan))), \
                    patch.object(deploy, 'install_units') as units, patch('builtins.print') as shown, \
                    patch.object(sys, 'argv', ['x', 'install', '--in-place-upgrade', *extra]), self.assertRaises(SystemExit) as stopped:
                deploy.main()
            self.assertEqual(stopped.exception.code, code)
            self.assertEqual('drain_scheduled_workers_before_install' in shown.call_args[0][0], code == 1)
            self.assertTrue(units.call_args.kwargs['dry_run'])

    def test_catalog_endpoints_project_minimal_roles_and_activate_only_the_exact_projection(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('endpoint', ROOT / 'scripts/commerce_catalog_endpoint.py')
        endpoint = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(endpoint)
        roles = deploy.project_roles(self.dotenv, self.run_dir, ['catalog-requests', 'catalog-metadata'])
        self.assertEqual(2, len(roles))
        requests_env = self.run_dir / 'commerce-catalog-requests.env'
        metadata_env = self.run_dir / 'commerce-catalog-metadata.env'
        self.assertEqual(0o600, stat.S_IMODE(metadata_env.stat().st_mode))
        metadata = metadata_env.read_text()
        for absent in ('WOO_AUTHORIZATION', 'ERP_AUTHORIZATION=', 'COMMERCE_CATALOG_REQUESTS_TOKEN', 'CLOVER'):
            self.assertNotIn(absent, metadata)
        self.assertNotIn('COMMERCE_CATALOG_METADATA_TOKEN', requests_env.read_text())
        # A copy of the projection elsewhere is not the reviewed projection.
        copy = self.etc_dir / 'catalog.env'
        copy.write_bytes(requests_env.read_bytes())
        copy.chmod(0o600)
        sha = hashlib.sha256(requests_env.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'projected catalog endpoint environment'):
            deploy.activate_component('catalog-requests', self.run_dir, copy, sha)
        result = deploy.activate_component('catalog-requests', self.run_dir, requests_env, sha)
        self.assertEqual(['catalog-requests-authorized'], result['markers'])
        self.assertEqual(['sudo systemctl start rootedops-catalog-requests.socket'], result['systemd_start_commands'])
        # The endpoint accepts exactly this marker as systemd passes it (LoadCredential).
        creds = self.root / 'creds'
        creds.mkdir()
        (creds / 'catalog.env').write_bytes(requests_env.read_bytes())
        (creds / 'authorized').write_bytes((self.run_dir / 'catalog-requests-authorized').read_bytes())
        self.assertIsNone(endpoint.Endpoint('requests', creds, self.root).authorization_problem)
        self.assertIsNotNone(endpoint.Endpoint('metadata', creds, self.root).authorization_problem)
        rb = deploy.rollback_component('catalog-requests', self.run_dir)
        self.assertEqual([], rb['remaining_markers'])

    def test_catalog_endpoint_bind_dropins_are_private_only(self):
        for bad in ('0.0.0.0', '8.8.8.8', 'localhost', '::'):
            with self.assertRaises(ValueError):
                deploy.install_catalog_bind(self.systemd, bad)
        binds = deploy.install_catalog_bind(self.systemd, '172.18.0.1')
        self.assertEqual(['172.18.0.1:8104', '172.18.0.1:8105', '172.18.0.1:8106'], [b['listen'] for b in binds])
        dropin = self.systemd / 'rootedops-catalog-metadata.socket.d' / 'bind.conf'
        self.assertEqual('[Socket]\nListenStream=\nListenStream=172.18.0.1:8105\n', dropin.read_text())
        before = dropin.stat().st_mtime_ns
        deploy.install_catalog_bind(self.systemd, '172.18.0.1')
        self.assertEqual(before, dropin.stat().st_mtime_ns)

    def test_in_place_upgrade_keeps_catalog_authorization_only_for_the_same_projection(self):
        deploy.project_roles(self.dotenv, self.run_dir, ['catalog-metadata'])
        env = self.run_dir / 'commerce-catalog-metadata.env'
        deploy.activate_component('catalog-metadata', self.run_dir, env, hashlib.sha256(env.read_bytes()).hexdigest())
        runtime = self.root / 'runtime'
        for name in ('integrations/commerce/production_order.py', 'scripts/commerce_catalog_participant.py',
                     'scripts/commerce_catalog_endpoint.py', 'integrations/commerce/catalog_automation.py',
                     'scripts/commerce_tax_metadata_endpoint.py', 'integrations/commerce/co_admin_metadata.py'):
            (runtime / name).parent.mkdir(parents=True, exist_ok=True)
            (runtime / name).write_text('# stub\n')
        plan = deploy.host_install_plan(ROOT, self.systemd, self.run_dir, self.etc_dir, None, self.dotenv, [],
                                        runtime_root=runtime, in_place_upgrade=True)
        self.assertNotIn('active_authorization_markers', plan['blockers'])
        self.assertIn('catalog-metadata', plan['role_requirements'].get('roles', ['catalog-metadata']))
        fresh = deploy.host_install_plan(ROOT, self.systemd, self.run_dir, self.etc_dir, None, self.dotenv, [],
                                         runtime_root=runtime, in_place_upgrade=False)
        self.assertIn('active_authorization_markers', fresh['blockers'])
        env.write_text(env.read_text().replace('token reader:synthetic', 'token rotated:synthetic'))
        changed = deploy.host_install_plan(ROOT, self.systemd, self.run_dir, self.etc_dir, None, self.dotenv, [],
                                           runtime_root=runtime, in_place_upgrade=True)
        self.assertIn('active_authorization_markers', changed['blockers'])


if __name__ == '__main__':
    unittest.main()

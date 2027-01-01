"""Isolated lifecycle tests for automatic Colorado tax administration metadata refresh (#342).

Covers:
  1. Clean deployment, sandbox self-test, automatic initial bootstrap (no manual refresh command),
     permissions/readability verification, repeated deployment idempotency, and fail-closed rollback
     when initial bootstrap fails.
  2. Reboot recovery (`commerce_standing.Standing`): enroll, wipe `/run`, `boot-resume` reconstructs
     `commerce-tax-metadata.env` + `tax-metadata-authorized` + starts `rootedops-tax-metadata.socket`;
     `fence()` stops/drains `tax-metadata` on restore.
  3. Scheduled refresh, idle skip within `max_age_hours`, expiry warning (`status: attention` -> n8n alert),
     effective-date transitions without policy digest changes (`policy_sha256`) or service restarts.
  4. Upstream failures and corrupted/incomplete upstream payloads preserve last-known-good cache untouched,
     apply bounded exponential backoff, and automatically recover when upstream returns.
  5. Overlap prevention (`409 busy` via exclusive `flock`).
  6. Concurrent checkout `/calculate` requests during repeated atomic cache replacement (zero partial reads,
     zero errors, zero restarts).
  7. Automatic bounded unmatched-municipality reconciliation (cooldown-protected, single-flight trigger
     from `checkout_tax.py` -> `tax-metadata` endpoint -> next checkout resolves automatically).
  8. Committed n8n workflow (`RoTaxMeta0000001`) + `RoCatOutcomes001` contract & JS classification checks.
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / 'integrations/commerce'),
    str(ROOT / 'erpnext/apps/rootedops_commerce'),
    str(ROOT / 'scripts'),
    str(ROOT / 'tests'),
]

import checkout_tax  # noqa: E402
import co_admin_metadata as meta_mod  # noqa: E402
import commerce_component_deploy as scoped  # noqa: E402
import commerce_credentials as creds  # noqa: E402
import commerce_order_worker_env as env_proj  # noqa: E402
import commerce_standing as standing  # noqa: E402
import commerce_tax_metadata_endpoint as tax_ep  # noqa: E402
import deploy_commerce_release_b as deploy  # noqa: E402
import install_n8n_workflows as n8n_inst  # noqa: E402
from destination_jurisdiction import policy_digest  # noqa: E402
from test_commerce_checkout_tax import SECRET, TOKEN  # noqa: E402
from test_commerce_co_upstream_tax import (  # noqa: E402
    DAY_2026,
    NOW_2026,
    build_decoupled_business_config,
    build_synthetic_statewide_cache,
    wsgi_call,
)
from test_commerce_dynamic_jurisdictions import make_gis_response  # noqa: E402

TAX_META_TOKEN = 'T' * 48


def _stage_credentials(base: Path, *, authorized: bool = True, cache_path: Path | None = None,
                       token: str = TAX_META_TOKEN) -> Path:
    creds_dir = base / 'creds'
    creds_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        f'COMMERCE_TAX_METADATA_TOKEN={token}',
        'COMMERCE_TAX_METADATA_URL=http://127.0.0.1:8106',
    ]
    if cache_path is not None:
        lines.append(f'COMMERCE_CO_ADMIN_METADATA_CACHE={cache_path}')
    raw = ('\n'.join(lines) + '\n').encode()
    (creds_dir / 'tax-metadata.env').write_bytes(raw)
    if authorized:
        digest = hashlib.sha256(raw).hexdigest()
        (creds_dir / 'authorized').write_text(f'tax-metadata:{digest}\n', encoding='utf-8')
    return creds_dir


class TaxMetadataLifecycleTests(unittest.TestCase):
    def test_endpoint_auth_refresh_idle_backoff_recovery_expiry_alert_and_overlap(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            state_dir = base / 'state'
            state_dir.mkdir(mode=0o750)
            cache_path = state_dir / 'co-admin-metadata.json'
            creds_dir = _stage_credentials(base, authorized=True, cache_path=cache_path)
            headers = {'Authorization': f'Bearer {TAX_META_TOKEN}', 'X-Correlation-Id': 'n8n-100'}

            now = [datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)]
            refreshes = []
            mode = ['ok']

            def fake_refresher(output_path: Path):
                refreshes.append(now[0].isoformat())
                if mode[0] == 'network_error':
                    raise RuntimeError('Simulated CDOR timeout')
                if mode[0] == 'corrupt_data':
                    return {'schema_version': 2, 'cache_sha256': '0' * 64}  # invalid seal -> must fail closed
                cache = build_synthetic_statewide_cache(
                    generated_at=now[0].strftime('%Y-%m-%dT%H:%M:%SZ'),
                    include_memo=(mode[0] != 'expiring_soon'),
                )
                return cache

            ep = tax_ep.TaxMetadataEndpoint(creds_dir, state_dir, refresher=fake_refresher, clock=lambda: now[0])

            # 1. Unauthorized token fails closed with 401; missing authorization marker fails closed with 503
            st, _ = ep.handle('GET', '/v1/health', {'Authorization': 'Bearer wrong'}, b'')
            self.assertEqual(st, 401)
            unauth_creds = _stage_credentials(base / 'unauth', authorized=False, cache_path=cache_path)
            unauth_ep = tax_ep.TaxMetadataEndpoint(unauth_creds, state_dir, refresher=fake_refresher, clock=lambda: now[0])
            st, body = unauth_ep.handle('POST', '/v1/run', headers, b'{}')
            self.assertEqual((st, body['status']), (503, 'disabled'))

            # 2. Initial health before bootstrap reports missing + error alert
            st, health0 = ep.handle('GET', '/v1/health', headers, b'')
            self.assertEqual(st, 200)
            self.assertTrue(health0['authorized'])
            self.assertEqual(health0['cache']['status'], 'missing')
            self.assertEqual(health0['cache']['alert']['level'], 'error')

            # 3. Automatic bootstrap run populates cache atomically (0640) and clears alert
            st, boot = ep.handle('POST', '/v1/run', headers,
                                 json.dumps({'reason': 'bootstrap', 'interval_seconds': 21600, 'max_age_hours': 20}).encode())
            self.assertEqual(st, 200)
            self.assertEqual(boot['status'], 'ok')
            self.assertTrue(boot['refreshed'])
            self.assertTrue(boot['changed'])
            self.assertEqual(stat.S_IMODE(cache_path.stat().st_mode), 0o640)
            good_bytes = cache_path.read_bytes()
            good_sha = boot['cache_sha256']

            # 4. Subsequent run within max_age_hours returns 200 idle (no unnecessary upstream fetch)
            now[0] += timedelta(hours=6)
            st, idle = ep.handle('POST', '/v1/run', headers,
                                 json.dumps({'interval_seconds': 21600, 'max_age_hours': 20}).encode())
            self.assertEqual((st, idle['status'], idle['refreshed']), (200, 'idle', False))
            self.assertEqual(len(refreshes), 1)

            # 5. Upstream failure & corrupted data preserve last-known-good cache byte-for-byte untouched and enter backoff
            now[0] += timedelta(hours=18)  # age=24h >= max_age_hours(20)
            mode[0] = 'corrupt_data'
            st, err1 = ep.handle('POST', '/v1/run', headers,
                                 json.dumps({'interval_seconds': 21600, 'max_age_hours': 20}).encode())
            self.assertEqual(st, 502)
            self.assertEqual(err1['status'], 'error')
            self.assertTrue(err1['last_known_good_preserved'])
            self.assertEqual(err1['consecutive_failures'], 1)
            self.assertEqual(cache_path.read_bytes(), good_bytes)

            # Health exposes warning + retry timestamp while last-known-good remains fresh
            st, h_warn = ep.handle('GET', '/v1/health', headers, b'')
            self.assertEqual(h_warn['cache']['status'], 'fresh')
            self.assertEqual(h_warn['cache']['alert']['level'], 'warning')
            self.assertIn('refresh_retry_pending', h_warn['cache']['alert']['codes'])
            self.assertIsNotNone(h_warn['cache']['next_retry_after'])

            # Within backoff window (10m < 30m), scheduled call returns 200 backoff without calling upstream
            now[0] += timedelta(minutes=10)
            count_before = len(refreshes)
            st, bk = ep.handle('POST', '/v1/run', headers,
                               json.dumps({'interval_seconds': 21600, 'max_age_hours': 20}).encode())
            self.assertEqual((st, bk['status']), (200, 'backoff'))
            self.assertEqual(len(refreshes), count_before)

            # After backoff expires (31m) and upstream recovers -> automatic refresh succeeds and clears failures!
            now[0] += timedelta(minutes=25)
            mode[0] = 'ok'
            st, rec = ep.handle('POST', '/v1/run', headers,
                                json.dumps({'interval_seconds': 21600, 'max_age_hours': 20}).encode())
            self.assertEqual((st, rec['status'], rec['refreshed']), (200, 'ok', True))
            self.assertEqual(rec['cache']['consecutive_failures'], 0)
            self.assertEqual(rec['cache']['alert']['level'], 'ok')
            self.assertNotEqual(rec['cache_sha256'], good_sha)  # updated generated_at seal

            # 6. Approaching expiry (valid_through=2026-12-31, 3 days away <= warn_expiry_days=14) returns attention!
            mode[0] = 'expiring_soon'
            st, exp = ep.handle('POST', '/v1/run', headers,
                                json.dumps({'interval_seconds': 21600, 'max_age_hours': 20, 'warn_expiry_days': 14, 'force': True}).encode())
            self.assertEqual((st, exp['status']), (200, 'attention'))
            self.assertIn('cache_expiring_soon', exp['cache']['alert']['codes'])

            # 7. Overlap prevention: active exclusive lock returns 409 busy
            lock_file = open(state_dir / meta_mod.DEFAULT_LOCK_NAME, 'a', encoding='utf-8')
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                st, busy = ep.handle('POST', '/v1/run', headers, b'{"force": true}')
                self.assertEqual((st, busy['status']), (409, 'busy'))
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                lock_file.close()

            # 8. Self-test verifies imports, projection, and state directory writability without network calls
            report = tax_ep.self_test(creds_dir, state_dir)
            self.assertTrue(report['ok'], report)
            self.assertTrue(report['state_dir_writable'])

            # 9. Socket-activation one-request handler works end-to-end over a real loopback TCP socket
            import socket
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            cli = socket.create_connection(('127.0.0.1', port), timeout=5)
            srv, _ = listener.accept()
            listener.close()
            try:
                def _serve():
                    try:
                        tax_ep.serve_one_socket(ep, srv.fileno())
                    finally:
                        srv.close()

                t = threading.Thread(target=_serve)
                t.start()
                cli.sendall(
                    b'GET /v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\n'
                    + f'Authorization: Bearer {TAX_META_TOKEN}\r\nConnection: close\r\n\r\n'.encode()
                )
                cli.settimeout(5)
                raw_resp = b''
                while True:
                    chunk = cli.recv(65536)
                    if not chunk:
                        break
                    raw_resp += chunk
                t.join(timeout=5)
                head, _, body_bytes = raw_resp.partition(b'\r\n\r\n')
                self.assertIn(b'200 OK', head)
                parsed = json.loads(body_bytes.decode())
                self.assertEqual(parsed['service'], 'tax-metadata')
                self.assertTrue(parsed['authorized'])
            finally:
                cli.close()

    def test_concurrent_checkout_during_atomic_cache_replacement_and_auto_reconciliation(self):
        base_order, cfg, _ = build_decoupled_business_config(enable_home_rule_suts=False)
        initial_policy_sha = policy_digest(cfg['channel_tax_policy'])

        with TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / 'state'
            state_dir.mkdir(mode=0o750)
            cache_path = state_dir / 'co-admin-metadata.json'
            meta_mod.atomic_write_json(cache_path, build_synthetic_statewide_cache(generated_at='2026-12-27T12:00:00Z'))
            loader = meta_mod.AdminMetadataCache(cache_path)

            milliken_addr = dict(country='US', state='CO', postcode='80543', city='Milliken',
                                 address_1='1101 Broad St', address_2='')
            new_town_addr = dict(country='US', state='CO', postcode='80720', city='Akron New',
                                 address_1='10 Main St', address_2='')

            def provider(address, day, kind):
                city = address['city'].title()
                if city == 'Akron New':
                    return make_gis_response(address, day, kind, '27-0001', [
                        ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                        ('municipal', 'Akron New', 'Sales', 'taxable', '0.02'),
                    ])
                if city == 'Phantomville':
                    return make_gis_response(address, day, kind, '99-0001', [
                        ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                        ('municipal', 'Phantomville', 'Sales', 'taxable', '0.02'),
                    ])
                return make_gis_response(address, day, kind, '03-0097', [
                    ('state', 'Colorado', 'Sales', 'taxable', '0.029'),
                    ('county', 'Weld', 'Sales', 'taxable', '0'),
                    ('municipal', 'Milliken', 'Sales', 'taxable', '0.025'),
                ])

            # 1. Concurrent checkout requests while atomic cache refreshes overwrite cache_path 25 times
            app = checkout_tax.application(
                cfg, TOKEN, SECRET, calculator=provider, admin_metadata=loader, clock=lambda: NOW_2026,
            )
            errors = []
            stop = threading.Event()

            def writer():
                for i in range(25):
                    try:
                        c = build_synthetic_statewide_cache(
                            generated_at=f'2026-12-27T12:00:{i:02d}Z',
                        )
                        meta_mod.atomic_write_json(cache_path, c)
                    except Exception as exc:
                        errors.append(f'writer:{exc}')
                stop.set()

            # The second part of this test writes the same cache, so no thread may outlive the first part.
            def reader():
                while not stop.is_set():
                    try:
                        st, body = wsgi_call(app, 'POST', '/calculate',
                                             {'address': milliken_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
                        if st != 200 or body.get('policy_sha256') != initial_policy_sha:
                            errors.append(f'reader_bad:{st}:{body}')
                    except Exception as exc:
                        errors.append(f'reader_exc:{exc}')
                    stop.wait(0.005)  # do not starve the writer on a slow runner

            threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(4)]
            for t in threads:
                t.start()
            try:
                threads[0].join(timeout=60)
            finally:
                stop.set()
                for t in threads:
                    t.join(timeout=60)
            self.assertFalse([t.name for t in threads if t.is_alive()], 'a concurrency thread did not finish')
            self.assertEqual(errors, [])

            # 2. Automatic bounded unmatched-municipality reconciliation (cooldown-protected!)
            creds_dir = _stage_credentials(Path(tmp), authorized=True, cache_path=cache_path)
            ep_calls = []

            def reconciling_refresher(output_path: Path):
                ep_calls.append('refresh')
                updated = build_synthetic_statewide_cache(generated_at='2026-12-27T13:00:00Z')
                updated['municipalities']['AKRON NEW'] = {
                    'name': 'Akron New',
                    'periods': [{'valid_from': '2026-07-01', 'valid_through': '2027-06-30', 'route': 'state_administered'}],
                }
                updated['cache_sha256'] = meta_mod.cache_seal(updated)
                return updated

            ep = tax_ep.TaxMetadataEndpoint(
                creds_dir, state_dir, refresher=reconciling_refresher,
                clock=lambda: datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc),
            )
            fake_clock = [100.0]

            class _LocalEndpointOpener:
                def open(self, req, timeout=10):
                    hdrs = {k: v for k, v in req.header_items()}
                    st, payload = ep.handle(req.get_method(), '/v1/run', hdrs, req.data or b'')
                    assert st == 200, payload
                    from io import BytesIO
                    return BytesIO(json.dumps(payload).encode())

            trigger = checkout_tax.MetadataReconcileTrigger(
                'http://127.0.0.1:8106', TAX_META_TOKEN,
                cooldown_seconds=900, opener=_LocalEndpointOpener(),
                clock=lambda: fake_clock[0], background=False,
            )
            app_rec = checkout_tax.application(
                cfg, TOKEN, SECRET, calculator=provider, admin_metadata=loader,
                reconcile_trigger=trigger, clock=lambda: NOW_2026,
            )

            # First lookup of Akron New fails closed AND automatically triggers authoritative reconciliation
            st, body1 = wsgi_call(app_rec, 'POST', '/calculate',
                                  {'address': new_town_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual((st, body1['error'], body1['reason']),
                             (422, 'tax_collection_scope_review', 'municipality_administration_unmatched'))
            self.assertTrue(body1.get('reconciliation_triggered'))
            self.assertEqual(len(ep_calls), 1)

            # Next checkout immediately succeeds with ZERO restart and ZERO policy_sha256 change!
            st, body2 = wsgi_call(app_rec, 'POST', '/calculate',
                                  {'address': new_town_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual(st, 200)
            self.assertEqual(body2['policy_sha256'], initial_policy_sha)

            # Truly unknown town triggers zero redundant refreshes inside the 900s cooldown window
            phantom_addr = dict(country='US', state='CO', postcode='80999', city='Phantomville',
                                address_1='1 Ghost St', address_2='')
            st, body3 = wsgi_call(app_rec, 'POST', '/calculate',
                                  {'address': phantom_addr, 'method': 'szbd-shipping-method:5', 'products': [5]})
            self.assertEqual((st, body3['error'], body3['reason']),
                             (422, 'tax_collection_scope_review', 'municipality_administration_unmatched'))
            self.assertNotIn('reconciliation_triggered', body3)
            self.assertEqual(len(ep_calls), 1)

            # /health on checkout-tax exposes full lifecycle status + alert telemetry from sibling state file
            st, h = wsgi_call(app_rec, 'GET', '/health')
            self.assertEqual(st, 200)
            meta_h = h['colorado_admin_metadata']
            self.assertEqual(meta_h['status'], 'fresh')
            self.assertEqual(meta_h['last_outcome'], 'ok')
            self.assertEqual(meta_h['consecutive_failures'], 0)
            self.assertIsNotNone(meta_h['next_scheduled_run_at'])
            self.assertEqual(meta_h['alert']['level'], 'ok')

    def test_deployment_bootstrap_idempotency_fail_closed_and_reboot_recovery(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            systemd_dir = base / 'systemd'
            run_dir = base / 'run'
            etc_dir = base / 'etc'
            state_dir = base / 'standing'
            for d in (systemd_dir, run_dir, etc_dir, state_dir):
                d.mkdir(mode=0o700)
            dotenv = base / '.env'
            backups_dir = base / 'backups'
            backups_dir.mkdir(mode=0o700)
            dotenv.write_text(
                f'COMMERCE_TAX_METADATA_URL=http://172.18.0.1:8106\n'
                f'LOCAL_STAGING_PARENT={backups_dir}\n',
                encoding='utf-8',
            )
            dotenv.chmod(0o600)

            # 1. commerce_credentials generates COMMERCE_TAX_METADATA_TOKEN automatically
            generated = creds.store(dotenv, ['COMMERCE_TAX_METADATA_TOKEN'])
            self.assertEqual(generated, ['COMMERCE_TAX_METADATA_TOKEN'])
            check_rep = creds.check(dotenv.read_text(), ['tax-metadata'])
            self.assertTrue(check_rep['tax-metadata']['ready'])

            # 2. Scoped plan + install writes units, projection, and private bind drop-in; repeat is a no-op
            runtime_root = base / 'runtime'
            for rel in ('integrations/commerce', '.commerce-venv', 'erpnext/apps/rootedops_commerce', 'scripts'):
                (runtime_root / rel).mkdir(parents=True, exist_ok=True)
            render = lambda p: deploy.render_unit(p, runtime_root, 'dankmushrooms')  # noqa: E731
            with patch.object(scoped, 'local_addresses', return_value={'172.18.0.1'}), \
                 patch.object(scoped, 'listeners', return_value=[]), \
                 patch.object(scoped, 'component_active', return_value=[]), \
                 patch.object(scoped, 'unrelated_active_services', return_value=[]), \
                 patch.object(scoped, 'ufw_status', return_value=None), \
                 patch.object(scoped, 'firewall_check', return_value={'ok': True, 'missing': [], 'exposure': [], 'undetermined': [], 'state': 'ufw_active', 'commands': []}):
                plan1 = scoped.scoped_plan(
                    repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir, dotenv=dotenv,
                    components=['tax-metadata'], render=render, project=env_proj.project,
                    validate_roles=deploy.validate_dotenv_for_roles, runtime_root=runtime_root,
                    check_runtime=lambda _: {'ok': True, 'version': '3'},
                    catalog_bind='172.18.0.1', n8n_source='172.18.0.0/16',
                )
                self.assertTrue(plan1['ok'], plan1)
                applied1 = scoped.scoped_install(
                    plan1, repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir, dotenv=dotenv,
                    project=env_proj.project, atomic_write=deploy.atomic_write_private,
                    render=render, catalog_bind='172.18.0.1', systemd_reload=False,
                )
                self.assertFalse(applied1['no_changes'])
                self.assertTrue((systemd_dir / 'rootedops-tax-metadata.socket').is_file())
                self.assertTrue((run_dir / 'commerce-tax-metadata.env').is_file())

                # Repeat install changes nothing
                plan2 = scoped.scoped_plan(
                    repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir, dotenv=dotenv,
                    components=['tax-metadata'], render=render, project=env_proj.project,
                    validate_roles=deploy.validate_dotenv_for_roles, runtime_root=runtime_root,
                    check_runtime=lambda _: {'ok': True, 'version': '3'},
                    catalog_bind='172.18.0.1', n8n_source='172.18.0.0/16',
                )
                self.assertTrue(plan2['ok'], plan2)
                applied2 = scoped.scoped_install(
                    plan2, repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir, dotenv=dotenv,
                    project=env_proj.project, atomic_write=deploy.atomic_write_private,
                    render=render, catalog_bind='172.18.0.1', systemd_reload=False,
                )
                self.assertTrue(applied2['no_changes'])

            # 3. enable_catalog automatically bootstraps initial cache; fails closed if bootstrap fails
            proj_sha = scoped.projection_sha256(run_dir, 'tax-metadata')
            started_units = []
            stopped_units = []

            def fake_run(cmd, **_):
                from types import SimpleNamespace
                if cmd[:2] == ['systemctl', 'start']:
                    started_units.append(cmd[2])
                elif cmd[:2] == ['systemctl', 'stop']:
                    stopped_units.append(cmd[2])
                return SimpleNamespace(returncode=0, stdout='{"ok": true}\n', stderr='')

            with patch.object(scoped, 'sandbox_self_test', return_value={'ok': True, 'exit_status': 0}), \
                 patch.object(scoped, 'endpoint_health', return_value=(200, {
                     'authorized': True, 'configured': True, 'cache': {'status': 'missing'},
                 })):
                # Failed bootstrap MUST stop socket and remove authorization!
                failed = scoped.enable_catalog(
                    'tax-metadata', repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir,
                    confirm_sha256=proj_sha, render=render,
                    activate=deploy.activate_component, rollback=deploy.rollback_component,
                    dotenv=dotenv, project=env_proj.project, run=fake_run,
                    bootstrap_run=lambda *_: (502, {'status': 'error', 'error': 'CDOR down', 'cache': {'status': 'missing'}}),
                )
                self.assertFalse(failed['enabled'])
                self.assertIn('rootedops-tax-metadata.socket', stopped_units)
                self.assertFalse((run_dir / 'tax-metadata-authorized').exists())

                # Successful bootstrap authorizes, verifies health, populates cache, and leaves socket running!
                enabled = scoped.enable_catalog(
                    'tax-metadata', repo=ROOT, systemd_dir=systemd_dir, run_dir=run_dir,
                    confirm_sha256=proj_sha, render=render,
                    activate=deploy.activate_component, rollback=deploy.rollback_component,
                    dotenv=dotenv, project=env_proj.project, run=fake_run,
                    bootstrap_run=lambda *_: (200, {
                        'status': 'ok', 'cache_sha256': 'a' * 64, 'valid_through': '2027-06-30',
                        'cache': {'status': 'fresh', 'cache_sha256': 'a' * 64, 'valid_through': '2027-06-30'},
                    }),
                )
                self.assertTrue(enabled['enabled'], enabled)
                self.assertIn('metadata_cache_bootstrapped', enabled['steps'])
                self.assertTrue((run_dir / 'tax-metadata-authorized').is_file())
                self.assertIn('RoTaxMeta0000001', enabled['next_step'])

            # 4. Reboot recovery & restore fencing via commerce_standing.Standing
            active_units = {'rootedops-tax-metadata.socket'}

            def fake_systemctl(cmd, **_):
                from types import SimpleNamespace
                if any('commerce_standing.py' in str(a) for a in cmd):
                    return SimpleNamespace(returncode=0, stdout='{}', stderr='')
                if cmd[0] == 'nft':
                    return SimpleNamespace(returncode=0, stdout='', stderr='')
                if cmd[0] == 'systemctl':
                    if cmd[1] == 'show':
                        unit = cmd[-1]
                        ufile = systemd_dir / unit.replace('@enroll.service', '@.service')
                        st = 'active' if unit in active_units else 'inactive'
                        props = {
                            'LoadState': 'loaded' if ufile.is_file() else 'not-found',
                            'ActiveState': st,
                            'SubState': 'listening' if st == 'active' else 'dead',
                            'FragmentPath': str(ufile) if ufile.is_file() else '',
                            'DropInPaths': '',
                        }
                        req = [a.split('=', 1)[1] for a in cmd if a.startswith('--property=')]
                        if not req:
                            req = [cmd[i + 1] for i, a in enumerate(cmd) if a == '-p' and i + 1 < len(cmd)]
                        if '--value' in cmd:
                            out = '\n'.join(props.get(k, '') for k in req) + '\n'
                        else:
                            out = '\n'.join(f'{k}={props.get(k, "")}' for k in (req or props)) + '\n'
                        return SimpleNamespace(returncode=0, stdout=out, stderr='')
                    if cmd[1] == 'start':
                        active_units.add(cmd[2])
                        return SimpleNamespace(returncode=0, stdout='', stderr='')
                    if cmd[1] == 'stop':
                        active_units.discard(cmd[2])
                        return SimpleNamespace(returncode=0, stdout='', stderr='')
                    if cmd[1] == 'list-units':
                        return SimpleNamespace(returncode=0, stdout='', stderr='')
                return SimpleNamespace(returncode=0, stdout='', stderr='')

            keeper = standing.Standing(
                state_dir=state_dir, run_dir=run_dir, etc_dir=etc_dir, runtime_root=ROOT,
                dotenv=dotenv, run=fake_systemctl,
                machine=lambda: {'machine_id': 'syn-machine-1', 'serial': 'syn-serial-1'},
                wait=lambda _: None,
            )
            preview = keeper.enroll()
            enrolled = keeper.enroll(preview['enrollment_sha256'])
            self.assertIn('tax-metadata', enrolled['components'])

            # Simulate ordinary reboot: volatile /run wiped and units inactive -> boot-resume restores everything!
            for p in list(run_dir.iterdir()):
                p.unlink()
            active_units.clear()
            resumed = keeper.resume()
            self.assertTrue(resumed['ok'], resumed)
            self.assertIn('rootedops-tax-metadata.socket', active_units)
            self.assertTrue((run_dir / 'commerce-tax-metadata.env').is_file())
            self.assertTrue((run_dir / 'tax-metadata-authorized').is_file())

            # Simulate restore fence: stops socket and removes authorization
            fenced = keeper.fence('test-restore')
            self.assertTrue(fenced['fenced'])
            self.assertNotIn('rootedops-tax-metadata.socket', active_units)
            self.assertFalse((run_dir / 'tax-metadata-authorized').exists())

    def test_n8n_tax_metadata_workflow_contract_and_attention_alerting(self):
        wf_path = ROOT / 'n8n' / 'RootedOps - Colorado Tax Metadata.json'
        wf, problems = n8n_inst.validate(wf_path)
        self.assertEqual(problems, [])
        self.assertEqual(wf['id'], 'RoTaxMeta0000001')
        self.assertIs(wf['active'], False)
        [http] = [n for n in wf['nodes'] if n['type'].endswith('.httpRequest')]
        self.assertEqual(http['parameters']['url'], '={{ `${$env.COMMERCE_TAX_METADATA_URL}/v1/run` }}')
        body = json.loads(http['parameters']['jsonBody'])
        self.assertEqual(body, {'interval_seconds': 21600, 'max_age_hours': 20, 'warn_expiry_days': 14})

        # Verify RoCatOutcomes001 flags tax_metadata status=attention (expiring soon) as an operator error in n8n!
        if not shutil.which('node'):
            self.skipTest('node required')
        outcomes_wf = json.loads((ROOT / 'n8n' / 'RootedOps - Catalog Run Outcomes.json').read_text(encoding='utf-8'))
        list_code = next(n['parameters']['jsCode'] for n in outcomes_wf['nodes'] if n['id'] == 'rco-list')
        attn_code = next(n['parameters']['jsCode'] for n in outcomes_wf['nodes'] if n['id'] == 'rco-attention')
        harness = f"""
const listFn = new Function('$input', {json.dumps(list_code)});
const attnFn = new Function('$input', {json.dumps(attn_code)});
const run = (payload) => {{
  const listed = listFn({{ first: () => ({{ json: payload }}) }});
  try {{
    attnFn({{ all: () => listed }});
    return {{ ok: true, listed }};
  }} catch (e) {{
    return {{ ok: false, error: e.message, listed }};
  }}
}};
console.log(JSON.stringify({{
  okRun: run({{ component: 'tax_metadata', correlation_id: 'n8n-1', status: 'ok', refreshed: true, changed: true, cache_sha256: 'abc', valid_through: '2027-06-30', cache: {{ days_until_expiry: 180, alert: {{ level: 'ok', codes: [] }} }} }}),
  expiringRun: run({{ component: 'tax_metadata', correlation_id: 'n8n-2', status: 'attention', refreshed: false, changed: false, cache_sha256: 'abc', valid_through: '2026-12-31', cache: {{ days_until_expiry: 3, alert: {{ level: 'warning', codes: ['cache_expiring_soon'] }} }} }}),
}}));
"""
        proc = subprocess.run(['node', '-e', harness], capture_output=True, text=True, check=True, timeout=15)
        res = json.loads(proc.stdout)
        self.assertTrue(res['okRun']['ok'])
        self.assertFalse(res['expiringRun']['ok'])
        self.assertIn('cache_expiring_soon', res['expiringRun']['error'])


if __name__ == '__main__':
    unittest.main()

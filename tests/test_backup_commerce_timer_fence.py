"""Exercise writer drain and cleanup with a fake systemd boundary; no host calls."""
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class CommerceTimerFenceTests(unittest.TestCase):
    def run_fence(self, setup, body, paused='/nonexistent/units'):
        script = f'''set -Eeuo pipefail
source '{ROOT}/backup/commerce-timer-fence.sh'
BACKUP_FENCE_COMMERCE_TIMERS=true
COMMERCE_PAUSED_UNITS={paused}  # never the /run of the machine that runs these tests
sudo() {{ "$@"; }}
{setup}
commerce_systemctl() {{
  local operation=$1 unit=$2 property=${{3:-}}
  case "$operation:$unit:$property" in
    show:rootedops-stock-publisher.timer:--property=LoadState) echo "${{publisher_timer_load:-not-found}}" ;;
    show:rootedops-stock-publisher.service:--property=LoadState) echo "${{publisher_service_load:-not-found}}" ;;
    show:rootedops-stock-publisher.timer:--property=ActiveState) echo "${{publisher_timer_state:-inactive}}" ;;
    show:rootedops-stock-publisher.service:--property=ActiveState) echo "${{publisher_writer_state:-inactive}}" ;;
    show:rootedops-order-admission.timer:--property=LoadState) echo "${{admission_timer_load:-not-found}}" ;;
    show:rootedops-order-admission.service:--property=LoadState) echo "${{admission_service_load:-not-found}}" ;;
    show:rootedops-order-admission.timer:--property=ActiveState) echo "${{admission_timer_state:-inactive}}" ;;
    show:rootedops-order-admission.service:--property=ActiveState) echo "${{admission_writer_state:-inactive}}" ;;
    show:rootedops-catalog-tax.timer:--property=LoadState) echo "${{catalog_load:-not-found}}" ;;
    show:rootedops-catalog-tax.service:--property=LoadState) echo not-found ;;
    show:rootedops-catalog-tax.timer:--property=ActiveState) echo active ;;
    show:rootedops-postage-reconciliation.timer:--property=LoadState) echo "${{postage_load:-not-found}}" ;;
    show:rootedops-postage-reconciliation.service:--property=LoadState) echo not-found ;;
    show:rootedops-postage-reconciliation.timer:--property=ActiveState) echo active ;;
    show:rootedops-commerce-notifications.timer:--property=LoadState) echo "${{notif_load:-not-found}}" ;;
    show:rootedops-commerce-notifications.service:--property=LoadState) echo not-found ;;
    show:rootedops-commerce-notifications.timer:--property=ActiveState) echo active ;;
    show:rootedops-woo-scheduler.timer:--property=LoadState) echo "${{scheduler_load:-not-found}}" ;;
    show:rootedops-woo-scheduler.service:--property=LoadState) echo not-found ;;
    show:rootedops-woo-scheduler.timer:--property=ActiveState) echo active ;;
    show:dank-usps-label@production.timer:--property=LoadState) echo "${{label_load:-not-found}}" ;;
    show:dank-usps-label@production.service:--property=LoadState) echo not-found ;;
    show:dank-usps-label@production.timer:--property=ActiveState) echo active ;;
    show:dank-usps-tracking@production.timer:--property=LoadState) echo "${{tracking_load:-not-found}}" ;;
    show:dank-usps-tracking@production.service:--property=LoadState) echo not-found ;;
    show:dank-usps-tracking@production.timer:--property=ActiveState) echo active ;;
    show:rootedops-catalog-requests.socket:--property=LoadState) echo "${{endpoint_load:-not-found}}" ;;
    show:rootedops-catalog-metadata.socket:--property=LoadState) echo "${{endpoint_load:-not-found}}" ;;
    show:rootedops-tax-metadata.socket:--property=LoadState) echo "${{endpoint_load:-not-found}}" ;;
    show:rootedops-catalog-requests.socket:--property=ActiveState) echo "${{endpoint_state:-active}}" ;;
    show:rootedops-catalog-metadata.socket:--property=ActiveState) echo inactive ;;
    show:rootedops-tax-metadata.socket:--property=ActiveState) echo "${{tax_endpoint_state:-inactive}}" ;;
    list-units:*:*) echo "${{endpoint_runs:-}}" ;;
    show:dank-woo-stock.timer:--property=LoadState) echo "${{stock_load:-loaded}}" ;;
    show:*.timer:--property=LoadState) echo loaded ;;
    show:dank-customer-sync.timer:--property=ActiveState) echo active ;;
    show:dank-woo-stock.timer:--property=ActiveState) echo "${{stock_state:-inactive}}" ;;
    show:*.service:--property=ActiveState) echo "${{writer_state:-inactive}}" ;;
    show:*.service:--property=Result) echo "${{writer_result:-success}}" ;;
    stop:*:*) echo "stop $unit" ;;
    start:*:*) echo "start $unit"; [[ "${{restart_failure:-false}}" != true ]] ;;
    *) return 99 ;;
  esac
}}
{body}
'''
        return subprocess.run(['bash', '-c', script], text=True, capture_output=True)

    def test_stopped_units_are_noted_until_they_run_again(self):
        with tempfile.TemporaryDirectory() as folder:
            paused = pathlib.Path(folder) / 'units'
            fenced = f'fence_commerce_timers; cat {paused}; resume_commerce_timers'
            result = self.run_fence('notif_load=loaded', fenced + f'; test ! -e {paused}', paused)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('\ndank-customer-sync.timer\nrootedops-commerce-notifications.timer\n', result.stdout)
            held = f'fence_commerce_timers; sed -i /notifications/d {paused}; resume_commerce_timers'  # hold --component notifications
            result = self.run_fence('notif_load=loaded', held, paused)
            self.assertIn('start dank-customer-sync.timer', result.stdout); self.assertNotIn('start rootedops-commerce-notifications', result.stdout)
            result = self.run_fence('notif_load=loaded\nrestart_failure=true', fenced + ' || true', paused)
            self.assertIn('rootedops-commerce-notifications.timer', paused.read_text())  # a reboot would still start it

    def test_catalog_fence(self):
        result = self.run_fence('catalog_load=loaded\npostage_load=loaded\nnotif_load=loaded\nscheduler_load=loaded\nlabel_load=loaded\ntracking_load=loaded',
                                'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('stop rootedops-catalog-tax.timer', result.stdout)
        self.assertIn('stop rootedops-postage-reconciliation.timer', result.stdout)
        self.assertIn('stop rootedops-commerce-notifications.timer', result.stdout)
        self.assertIn('stop rootedops-woo-scheduler.timer', result.stdout)
        self.assertIn('start rootedops-woo-scheduler.timer', result.stdout)
        self.assertIn('stop dank-usps-label@production.timer', result.stdout)
        self.assertIn('stop dank-usps-tracking@production.timer', result.stdout)
        self.assertIn('start rootedops-catalog-tax.timer', result.stdout)
        self.assertIn('start rootedops-postage-reconciliation.timer', result.stdout)
        self.assertIn('start rootedops-commerce-notifications.timer', result.stdout)
        self.assertIn('start dank-usps-label@production.timer', result.stdout)
        self.assertIn('start dank-usps-tracking@production.timer', result.stdout)

    def test_catalog_endpoint_socket_stops_and_runs_drain_before_capture(self):
        result = self.run_fence(
            'endpoint_load=loaded\ntax_endpoint_state=active\n'
            'endpoint_runs="rootedops-catalog-requests@1-10.0.0.1:8104-10.0.0.2:5000.service"\n'
            'sleep() { endpoint_runs=; echo drained; }',
            'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'stop dank-customer-sync.timer', 'stop rootedops-catalog-requests.socket',
            'stop rootedops-tax-metadata.socket', 'drained', 'captured',
            'start dank-customer-sync.timer', 'start rootedops-catalog-requests.socket',
            'start rootedops-tax-metadata.socket',
        ])

    def test_catalog_endpoint_run_that_never_drains_blocks_capture(self):
        result = self.run_fence(
            'endpoint_load=loaded\nendpoint_runs=running\nBACKUP_COMMERCE_DRAIN_SECONDS=1\nsleep() { SECONDS=$((SECONDS+2)); }',
            'fence_commerce_timers && echo captured')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('captured', result.stdout)
        self.assertIn('Catalog endpoint run did not drain', result.stderr)

    def test_only_previously_active_timer_restored(self):
        result = self.run_fence('', 'fence_commerce_timers; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['stop dank-customer-sync.timer', 'start dank-customer-sync.timer'])

    def test_scoped_stock_publisher_stops_and_drains_before_capture(self):
        result = self.run_fence(
            'publisher_timer_load=loaded\npublisher_timer_state=active\npublisher_writer_state=active\n'
            'sleep() { publisher_writer_state=inactive; echo drained; }',
            'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'stop dank-customer-sync.timer', 'stop rootedops-stock-publisher.timer',
            'drained', 'captured', 'start dank-customer-sync.timer', 'start rootedops-stock-publisher.timer',
        ])

    def test_previous_stock_timer_may_be_absent_only_when_the_scoped_publisher_replaced_it(self):
        replaced = self.run_fence('stock_load=not-found\npublisher_timer_load=loaded\npublisher_timer_state=active',
                                  'fence_commerce_timers; echo captured')
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(replaced.stdout.splitlines(), ['stop dank-customer-sync.timer', 'stop rootedops-stock-publisher.timer', 'captured'])
        neither = self.run_fence('stock_load=not-found', 'fence_commerce_timers; echo captured')
        self.assertNotEqual(neither.returncode, 0)
        self.assertIn('Missing commerce timer: dank-woo-stock.timer', neither.stderr); self.assertNotIn('captured', neither.stdout)

    def test_admission_timer_stops_and_writer_drains_before_capture(self):
        result = self.run_fence(
            'admission_timer_load=loaded\nadmission_timer_state=active\nadmission_writer_state=active\n'
            'sleep() { admission_writer_state=inactive; echo drained; }',
            'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'stop dank-customer-sync.timer', 'stop rootedops-order-admission.timer',
            'drained', 'captured', 'start dank-customer-sync.timer', 'start rootedops-order-admission.timer',
        ])

    def test_admission_writer_drains_even_if_only_service_installed(self):
        result = self.run_fence(
            'admission_service_load=loaded\nadmission_writer_state=active\n'
            'sleep() { admission_writer_state=inactive; echo drained; }',
            'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'stop dank-customer-sync.timer', 'drained', 'captured', 'start dank-customer-sync.timer',
        ])

    def test_failure_still_restores_both_timers(self):
        result = self.run_fence('stock_state=active\nwriter_result=exit-code',
                                "trap resume_commerce_timers EXIT; fence_commerce_timers")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('start dank-customer-sync.timer', result.stdout)
        self.assertIn('start dank-woo-stock.timer', result.stdout)

    def test_test_profile_cannot_touch_host_timers(self):
        result = self.run_fence('TEST_DEPLOYMENT=/isolated', 'fence_commerce_timers')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')

    def test_timeout_restores_timer_without_killing_writer(self):
        result = self.run_fence('writer_state=active\nBACKUP_COMMERCE_DRAIN_SECONDS=1',
                                'trap resume_commerce_timers EXIT; fence_commerce_timers')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('did not drain', result.stderr)
        self.assertIn('start dank-customer-sync.timer', result.stdout)
        self.assertNotIn('stop dank-customer-sync.service', result.stdout)

    def test_restart_failure_retains_retry_state(self):
        result = self.run_fence('restart_failure=true',
                                'fence_commerce_timers; resume_commerce_timers || :; test "${#FENCED_COMMERCE_TIMERS[@]}" = 1')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_running_writer_drains_naturally_before_success(self):
        result = self.run_fence('writer_state=active\nsleep() { writer_state=inactive; echo drained; }',
                                'fence_commerce_timers; echo captured; resume_commerce_timers')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(result.stdout.index('drained'), result.stdout.index('captured'))
        self.assertNotIn('stop dank-customer-sync.service', result.stdout)


if __name__ == '__main__':
    unittest.main()

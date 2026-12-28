#!/usr/bin/env python3
"""Reboot acceptance of the standing commerce authorization, in a disposable virtual machine with a real systemd.

Boots an Ubuntu cloud image with KVM, installs this checkout with synthetic data (commerce_reboot_ci_guest.py) and
restarts the machine through every case that commerce_standing.py distinguishes. Reaches no RootedOps host.
Usage: commerce_reboot_ci.py WORK_DIRECTORY CLOUD_IMAGE  (needs qemu-system-x86, qemu-utils, cloud-image-utils, ssh)
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
WORK, IMAGE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
TIMERS = {'admission': 'rootedops-order-admission.timer', 'stock': 'rootedops-stock-publisher.timer', 'notifications': 'rootedops-commerce-notifications.timer',
          'usps-label': 'dank-usps-label@production.timer', 'usps-tracking': 'dank-usps-tracking@production.timer'}
OTHERS = {'checkout-tax': 'rootedops-checkout-tax.service', 'operator': 'rootedops-order-operator.service',
          'catalog-requests': 'rootedops-catalog-requests.socket', 'catalog-metadata': 'rootedops-catalog-metadata.socket',
          'tax-metadata': 'rootedops-tax-metadata.socket'}
UNITS = {**TIMERS, **OTHERS}
NEVER = {'woo-scheduler': 'rootedops-woo-scheduler.timer', 'postage': 'rootedops-postage-reconciliation.timer'}  # installed, never authorized
KINDS = {'admission': 'financial', 'stock': 'inventory', 'notifications': 'notification', 'usps-label': 'carrier-label', 'usps-tracking': 'carrier-tracking'}
RESUME = 'rootedops-commerce-resume.service'
DEPLOY = 'cd /home/dankmushrooms/RootedOps && .commerce-venv/bin/python -B scripts/deploy_commerce_release_b.py --runtime-root /home/dankmushrooms/RootedOps '
GUEST = '/home/dankmushrooms/RootedOps/.commerce-venv/bin/python -B /home/dankmushrooms/RootedOps/scripts/commerce_reboot_ci_guest.py '
results = []


class Machine:
    def __init__(self, disk, serial, mac):
        self.disk, self.serial, self.mac, self.process, self.boot = disk, serial, mac, None, None

    def power_on(self):
        self.process = subprocess.Popen(
            ['qemu-system-x86_64', '-machine', 'accel=kvm', '-cpu', 'host', '-smp', '2', '-m', '3072', '-display', 'none', '-serial', f'file:{WORK / "console.log"}',
             '-drive', f'file={self.disk},if=virtio', '-drive', f'file={WORK / "seed.img"},if=virtio,format=raw', '-smbios', f'type=1,serial={self.serial}',
             '-netdev', 'user,id=n,hostfwd=tcp:127.0.0.1:2222-:22', '-device', f'virtio-net-pci,netdev=n,mac={self.mac}'])
        self.wait_boot(None)

    def ssh(self, command, *, check=True, **options):
        result = subprocess.run(['ssh', '-i', str(WORK / 'key'), '-p', '2222', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
                                 '-o', 'ConnectTimeout=5', '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=3', 'dankmushrooms@127.0.0.1', "sudo bash -c '" + command.replace("'", "'\\''") + "'"],
                                text=True, capture_output=True, timeout=600, **options)
        if check and result.returncode:
            raise AssertionError(f'{command[:200]}: exit {result.returncode}\n{(result.stdout + result.stderr)[-3000:]}')
        return result

    def wait_boot(self, previous):
        for _ in range(180):
            if self.process.poll() is not None:
                raise AssertionError('The virtual machine stopped')
            found = self.ssh('cat /proc/sys/kernel/random/boot_id', check=False)
            if not found.returncode and found.stdout.strip() != previous:
                self.boot = found.stdout.strip()
                return
            time.sleep(1)
        raise AssertionError('The virtual machine did not start')

    def reboot(self):
        previous = self.boot
        self.ssh('systemctl reboot', check=False)
        self.wait_boot(previous)

    def power_loss(self):
        self.process.kill()
        self.process.wait()
        self.power_on()

    def shut_down(self):
        self.ssh('systemctl poweroff', check=False)
        self.process.wait(timeout=180)

    # --- what the host does
    def deploy(self, command, **options):
        return self.ssh(DEPLOY + command, **options)

    def active(self):
        names = [*UNITS.values(), *NEVER.values()]
        states = self.ssh('systemctl is-active ' + ' '.join(names), check=False).stdout.split()
        return {c for c, state in zip([*UNITS, *NEVER], states) if state == 'active'}

    def resumed(self, *, waiting=False):
        """The answer of the boot service, once it has finished (or is waiting for a dependency)."""
        for _ in range(120):
            state = self.ssh(f'systemctl show {RESUME} -p ActiveState -p SubState --value; systemctl is-system-running; cat /run/rootedops/commerce-resume.json', check=False).stdout.split('\n', 3)
            if len(state) > 3 and state[3].strip().startswith('{') and (waiting and json.loads(state[3])['waiting'] or state[0] in ('inactive', 'failed') and 'auto' not in state[1]):
                return json.loads(state[3])
            time.sleep(1)
        raise AssertionError(f'{RESUME} did not finish: {state}\n' + self.journal())

    def ended(self):
        """Exit code of the boot service on a host where it leaves no answer behind, because nothing may be created."""
        for _ in range(120):
            found = dict(line.split('=', 1) for line in self.ssh(f'systemctl show {RESUME} -p ActiveState -p ExecMainExitTimestampMonotonic -p ExecMainStatus', check=False).stdout.splitlines())
            if found.get('ActiveState') in ('inactive', 'failed') and found.get('ExecMainExitTimestampMonotonic', '0') != '0':
                return int(found['ExecMainStatus'])
            time.sleep(1)
        raise AssertionError(f'{RESUME} did not finish: {found}\n' + self.journal())

    def journal(self):
        return self.ssh(f'journalctl -b --no-pager -o cat -u {RESUME} -u rootedops-commerce-observe.service | tail -40', check=False).stdout

    def queue(self, key):
        values = ','.join(f"('{kind}','{key}')" for kind in KINDS.values())
        self.ssh(f'docker exec mushroomprocess-bridge-postgres psql -U postgres -d mushroomprocess_bridge -v ON_ERROR_STOP=1 -qc "INSERT INTO queue(kind,key) VALUES {values}"')

    def effects(self):
        return self.ssh('cat /var/lib/commerce-fixture/effects.log').stdout.splitlines()

    def completed(self, key, components=KINDS):
        """Each running component completes the operation exactly once; the others do not touch it."""
        wanted = sorted(f'{KINDS[c]} {key}' for c in components)
        for _ in range(60):
            found = self.effects()
            if {line for line in found if line.endswith(' ' + key)} >= set(wanted):
                break
            time.sleep(1)
        time.sleep(6)  # longer than one interval, so that a repeated operation would show
        found = self.effects()
        expect(sorted(line for line in found if line.endswith(' ' + key)), wanted, f'operations of {key}')
        expect(len(found), len(set(found)), 'every operation once')


def expect(found, wanted, what):
    if found != wanted:
        raise AssertionError(f'{what}: expected {wanted}, found {found}\n' + host.journal())


def case(name):
    def register(function):
        started = time.monotonic()
        try:
            function()
        except Exception as exc:
            text = f'{name}: {type(exc).__name__}: {exc}'
            print('::error::' + text.replace('%', '%25').replace('\n', '%0A'), flush=True)
            raise SystemExit(1) from None
        results.append(name)
        print(f'PASSED ({time.monotonic() - started:.0f} s) {name}', flush=True)
    return register


def enroll():
    review = json.loads(host.deploy('enroll').stdout)
    expect(review['not_covered'], {}, 'components that a reboot would lose')
    host.deploy('enroll --confirm-enrollment-sha256 ' + review['enrollment_sha256'])
    return review


def attention():
    return json.loads(host.deploy('standing').stdout)['attention']


def start(components=UNITS):
    host.ssh('systemctl start ' + ' '.join(UNITS[c] for c in components))


def psql(text):
    return host.ssh(f'docker exec mushroomprocess-bridge-postgres psql -U postgres -d mushroomprocess_bridge -Atc "{text}"').stdout.strip()


WORK.mkdir(parents=True, exist_ok=True)
subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(WORK / 'key')], check=True)
(WORK / 'user-data').write_text('#cloud-config\nusers:\n  - name: dankmushrooms\n    shell: /bin/bash\n    sudo: ALL=(ALL) NOPASSWD:ALL\n    ssh_authorized_keys:\n      - '
                                + (WORK / 'key.pub').read_text() + 'packages: [docker.io, python3-venv, nftables]\npackage_update: true\n')
(WORK / 'meta-data').write_text('instance-id: reboot-acceptance\nlocal-hostname: reboot-acceptance\n')
(WORK / 'network').write_text('version: 2\nethernets:\n  any:\n    match: {name: "e*"}\n    dhcp4: true\n')
subprocess.run(['cloud-localds', '-N', str(WORK / 'network'), str(WORK / 'seed.img'), str(WORK / 'user-data'), str(WORK / 'meta-data')], check=True)
shutil.copy(IMAGE, WORK / 'disk.qcow2')
subprocess.run(['qemu-img', 'resize', '-q', str(WORK / 'disk.qcow2'), '16G'], check=True)
host = Machine(WORK / 'disk.qcow2', '51112222', '52:54:00:00:00:01')


@case('The synthetic host is installed from this checkout')
def installation():
    host.power_on()
    host.ssh('cloud-init status --wait >/dev/null; command -v docker nft')
    archive = subprocess.run(['git', '-C', str(ROOT), 'archive', 'HEAD'], capture_output=True, check=True).stdout
    (WORK / 'repo.tar').write_bytes(archive)
    subprocess.run(['scp', '-q', '-i', str(WORK / 'key'), '-P', '2222', '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
                    str(WORK / 'repo.tar'), 'dankmushrooms@127.0.0.1:'], check=True)
    host.ssh('mkdir -p /home/dankmushrooms/RootedOps && tar -xf /home/dankmushrooms/repo.tar -C /home/dankmushrooms/RootedOps')
    host.ssh('python3 -B /home/dankmushrooms/RootedOps/scripts/commerce_reboot_ci_guest.py setup')
    host.ssh('nft add table inet rootedops_order_operator && nft add chain inet rootedops_order_operator input "{ type filter hook input priority 0; }" '
             '&& nft add rule inet rootedops_order_operator input tcp dport 8103 iifname != lo drop')
    start()
    host.queue('first')
    host.completed('first')
    expect(host.active(), set(UNITS), 'running components')


@case('A host that nobody enrolled starts nothing after a reboot, and says so before')
def not_enrolled():
    assert any('not enrolled' in a for a in attention())
    host.reboot()
    time.sleep(10)
    expect(host.active(), set(), 'running components')
    host.ssh('python3 -B /home/dankmushrooms/RootedOps/scripts/commerce_reboot_ci_guest.py activate')
    host.ssh('nft list table inet rootedops_order_operator >/dev/null 2>&1 || { nft add table inet rootedops_order_operator && nft add chain inet rootedops_order_operator input "{ type filter hook input priority 0; }" '
             '&& nft add rule inet rootedops_order_operator input tcp dport 8103 iifname != lo drop; }')
    start()
    enroll()
    expect(attention(), [], 'attention after the enrollment')


@case('1. An ordinary reboot brings back every authorized component without an operator')
def ordinary():
    before = host.ssh('cd /run/rootedops && sha256sum *-authorized *.env commerce-order.json commerce-checkout-tax.json').stdout
    for key in ('reboot-a', 'reboot-b'):
        host.queue(key)
        host.reboot()
        result = host.resumed()
        expect((result['ok'], len(result['started'])), (True, len(UNITS)), 'boot service')
        expect(host.active(), set(UNITS), 'running components')
        host.completed(key)
    expect(host.ssh('cd /run/rootedops && sha256sum *-authorized *.env commerce-order.json commerce-checkout-tax.json').stdout, before, 'runtime files')
    host.ssh('stat -c %a /run/rootedops/* | sort -u | grep -qx 600 && nft list table inet rootedops_order_operator | grep -q "dport 8103"')
    host.ssh('for port in 8102 8103 8104 8105 8106; do curl -fsS --max-time 10 http://127.0.0.1:$port/ | grep -q ok || { echo "port $port"; exit 1; }; done')
    expect(attention(), [], 'attention')


@case('1. A power loss is an ordinary reboot too')
def power_loss():
    host.ssh('sync')
    host.power_loss()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')
    host.queue('power')
    host.completed('power')


@case('2. Docker and the database may come late')
def late():
    host.ssh('mkdir -p /etc/systemd/system/docker.service.d && printf "[Service]\\nExecStartPre=/bin/sleep 20\\n" > /etc/systemd/system/docker.service.d/late.conf '
             '&& docker update --restart=no mushroomprocess-bridge-postgres && systemctl daemon-reload')
    host.reboot()
    result = host.resumed(waiting=True)
    expect(result['refused'], {}, 'refused components')
    assert set(result['waiting']) >= {'admission', 'stock', 'usps-label', 'usps-tracking'}, result
    assert not host.active() & {'admission', 'stock', 'usps-label', 'usps-tracking'}
    host.ssh('! test -e /run/rootedops/commerce-stock-authorized')
    host.ssh('docker start mushroomprocess-bridge-postgres && docker update --restart=unless-stopped mushroomprocess-bridge-postgres && rm -r /etc/systemd/system/docker.service.d && systemctl daemon-reload')
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')
    host.queue('late')
    host.completed('late')


@case('3. Paused and revoked components stay off, others continue')
def paused():
    host.deploy('hold --component stock')
    host.ssh('systemctl stop ' + TIMERS['usps-tracking'])  # plain systemctl counts too
    host.deploy('rollback --component notifications')
    host.ssh('systemctl stop ' + TIMERS['notifications'])
    remaining = set(UNITS) - {'stock', 'usps-tracking', 'notifications'}
    for key in ('paused-a', 'paused-b'):
        host.queue(key)
        host.reboot()
        expect(host.resumed()['ok'], True, 'boot service')
        expect(host.active(), remaining, 'running components')
        host.completed(key, remaining & set(KINDS))
    host.ssh('test -e /run/rootedops/commerce-stock-authorized && ! test -e /run/rootedops/commerce-notifications-authorized')
    for component in ('stock', 'usps-tracking'):
        host.deploy('resume --component ' + component)
    digest = host.ssh('sha256sum /etc/rootedops/commerce-notifications.json').stdout.split()[0]
    host.deploy('install --components notifications --dotenv .env')
    host.deploy('activate --component notifications --config /etc/rootedops/commerce-notifications.json --confirm-policy-sha256 ' + digest)
    host.deploy('resume --component notifications')
    host.reboot()
    host.resumed()
    expect(host.active(), set(UNITS), 'running components')
    for key in ('paused-a', 'paused-b'):
        host.completed(key)


UPGRADE = 'sudo -u dankmushrooms bash /home/dankmushrooms/RootedOps/scripts/deploy_commerce.sh --skip-inbox-schema'
# Its final check cannot read this file. No worker reads it, so nothing else fails.
FAILING_UPGRADE = 'echo damaged > /root/damaged.json; ' + UPGRADE + ' --receiver-config /root/damaged.json'


@case('4. Repeated deployments with the ordinary upgrade command change nothing')
def repeated():
    for _ in range(2):
        host.ssh(UPGRADE)
        expect((host.active(), attention()), (set(UNITS), []), 'after an upgrade')
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')
    host.queue('upgraded')
    host.completed('upgraded')


@case('5. After an interrupted deployment and a power loss its timers wait for a successful one')
def interrupted():
    # The final check of the upgrade fails after its first change.
    failed = host.ssh(FAILING_UPGRADE, check=False)
    assert failed.returncode and 'PARTIAL INSTALL' in failed.stderr, failed.stdout[-1500:] + failed.stderr[-1500:]
    host.ssh('sync')
    host.queue('interrupted')
    host.power_loss()
    result = host.resumed()
    expect(set(result['refused']), set(TIMERS), 'components kept off')
    expect(host.active(), set(OTHERS), 'running components')
    host.completed('interrupted', ())
    host.ssh(UPGRADE)
    expect((host.active(), attention()), (set(UNITS), []), 'after the repeated upgrade')
    host.completed('interrupted')
    host.reboot()
    host.resumed()
    expect(host.active(), set(UNITS), 'running components')


DOTENV = '/home/dankmushrooms/RootedOps/.env'


def renew(name, value):
    """Another value for one setting of .env, as an operator would write it."""
    host.ssh(f'grep -v "^{name}=" {DOTENV} > /root/new-dotenv; echo "{name}={value}" >> /root/new-dotenv; cat /root/new-dotenv > {DOTENV}')


def refusal(result):
    units = host.ssh('systemctl --failed --no-legend --plain; for u in $(systemctl list-units --all --plain --no-legend "rootedops-*.service" "dank-usps-*.service" | cut -d" " -f1); do '
                     'systemctl show $u -p Id -p ActiveState -p Result | paste -sd" "; done; journalctl -b --no-pager -o short -u "rootedops-*" -u "dank-usps-*" | grep -viE "started|starting|finished|deactivated|consumed" | tail -12', check=False).stdout
    return f'exit {result.returncode}: {result.stderr[-500:]}\n{units[-2800:]}'


@case('5a. An upgrade renews changed credentials, keeps what was off, and a reboot still works')
def drift():
    host.deploy('hold --component stock')
    markers = host.ssh('cd /run/rootedops && ls *-authorized').stdout
    renew('ERP_AUTHORIZATION', 'token order:renewed-one')
    renew('MP_SHIPPING_USPS_CLIENT_SECRET', 'renewed-one')
    renew('MP_SHIPPING_USPS_PICKUP_ENABLED', 'false')
    affected = {'admission', 'catalog-requests', 'usps-label', 'usps-tracking'}
    expect({a.partition(':')[0] for a in attention()}, affected, 'attention before the upgrade')
    expect(set(json.loads(host.deploy(f'projections --dotenv {DOTENV}').stdout)['refresh']), affected, 'what the upgrade would renew')
    for _ in range(2):  # a repeat finds nothing to renew
        text = host.ssh(UPGRADE)
        assert 'renewed-one' not in text.stdout + text.stderr
        expect((host.active(), attention()), (set(UNITS) - {'stock'}, []), 'after the upgrade')
        expect(json.loads(host.deploy(f'projections --dotenv {DOTENV}').stdout)['refresh'], {}, 'left to renew')
    expect(host.ssh('cd /run/rootedops && ls *-authorized').stdout, markers, 'authorizations')
    host.ssh('cd /run/rootedops && grep -q renewed-one commerce-order-worker.env && grep -q renewed-one commerce-catalog-requests.env && grep -q renewed-one mp-shipping.env')
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS) - {'stock'}, 'running components')
    host.deploy('resume --component stock')


@case('5b. A wider change stops the upgrade before it changes anything')
def wider():
    for _ in range(25):  # the check only reads, so workers that run meanwhile never block it
        checked = host.ssh(UPGRADE + ' --dry-run', check=False)
        assert not checked.returncode, refusal(checked)
    host.ssh(f'cp -a {DOTENV} /root/narrow')
    renew('MP_SHIPPING_USPS_PICKUP_ENABLED', 'true')
    before = host.ssh('cd /run/rootedops && sha256sum *-authorized *.env').stdout
    refused = host.ssh(UPGRADE, check=False)
    assert refused.returncode and 'reviewed_activation_required:usps-label:MP_SHIPPING_USPS_PICKUP_ENABLED' in refused.stderr, refused.stderr[-1500:]
    expect((host.ssh('cd /run/rootedops && sha256sum *-authorized *.env').stdout, host.active()), (before, set(UNITS)), 'after the refusal')
    host.ssh(f'cat /root/narrow > {DOTENV}')


@case('5c. An upgrade interrupted after it renewed credentials is finished by the next one')
def drift_interrupted():
    renew('ERP_AUTHORIZATION', 'token order:renewed-two')
    failed = host.ssh(FAILING_UPGRADE, check=False)
    if 'PARTIAL INSTALL' not in failed.stderr:
        raise AssertionError(refusal(failed))
    host.ssh('sync')
    host.power_loss()
    expect(set(host.resumed()['refused']), set(TIMERS), 'components kept off')
    host.ssh(UPGRADE)
    expect((host.active(), attention()), (set(UNITS), []), 'after the repeated upgrade')
    host.queue('renewed')
    host.completed('renewed')
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')


@case('6. A changed policy or credential keeps only its component off')
def changed():
    host.ssh('cp -a /etc/rootedops/commerce-notifications.json /root/policy && cp -a /home/dankmushrooms/RootedOps/.env /root/dotenv')
    host.ssh('echo "{\\"enabled\\": true, \\"changed\\": 1}" > /etc/rootedops/commerce-notifications.json && sed -i "s/^MP_SHIPPING_DATABASE_URL=.*/&?application_name=changed/" /home/dankmushrooms/RootedOps/.env')
    warned = {a.partition(':')[0] for a in attention()}
    expect(warned, {'notifications', 'usps-label', 'usps-tracking'}, 'attention before the reboot')
    host.reboot()
    expect(set(host.resumed()['refused']), warned, 'refused components')
    expect(host.active(), set(UNITS) - warned, 'running components')
    host.ssh('! test -e /run/rootedops/commerce-notifications-authorized && ! test -e /run/rootedops/usps-production-authorized')
    expect(host.ssh(f'systemctl show {RESUME} -p Result --value').stdout.strip(), 'exit-code', 'visible failure')
    host.ssh('cat /root/policy > /etc/rootedops/commerce-notifications.json && cat /root/dotenv > /home/dankmushrooms/RootedOps/.env')
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')


REPLACE = ('docker stop mushroomprocess-bridge-postgres >/dev/null && docker run --rm -v pg:/data -v /root:/copy postgres:16 sh -c "rm -rf /data/* && tar -xpf /copy/older.tar -C /data" '
           '&& docker start mushroomprocess-bridge-postgres >/dev/null && ' + GUEST + 'ready')


@case('6. and 7. An older copy of the database that came back without a fence is recognized')
def restored_without_fence():
    # First the older copy, as from a backup. Then more operations are completed and forgotten by the restore.
    host.ssh('docker stop mushroomprocess-bridge-postgres >/dev/null && docker run --rm -v pg:/data -v /root:/copy postgres:16 tar -cf /copy/older.tar -C /data . '
             '&& docker start mushroomprocess-bridge-postgres >/dev/null && ' + GUEST + 'ready')
    host.queue('after-the-backup')
    host.completed('after-the-backup')
    psql('SELECT pg_switch_wal()')  # a synthetic database writes far less than a real one
    host.reboot()
    host.resumed()
    host.ssh('systemctl stop ' + ' '.join(TIMERS.values()) + ' && sleep 3 && ' + REPLACE)
    host.queue('after-the-backup')  # restored as not completed: a worker that ran now would repeat these operations
    host.ssh('sync')
    host.power_loss()  # nothing noted the pause above: only the database itself shows the restore
    result = host.resumed()
    assert {'admission', 'stock', 'usps-label', 'usps-tracking'} <= set(result['refused']), result
    assert not host.active() & {'admission', 'stock', 'usps-label', 'usps-tracking'}


@case('7. A fenced restore stays off through reboots until it is reviewed, released and activated')
def fenced():
    host.deploy('fence --reason "restore of acceptance"')
    expect(host.active(), set(), 'running components')
    for _ in range(2):
        host.reboot()
        expect((host.ended(), host.active()), (0, set()), 'after a reboot')
        host.ssh('! ls /run/rootedops/*-authorized /run/rootedops/*.env 2>/dev/null')
    digest = host.ssh('sha256sum /etc/rootedops/commerce-notifications.json').stdout.split()[0]
    refused = host.deploy('activate --component notifications --config /etc/rootedops/commerce-notifications.json --confirm-policy-sha256 ' + digest, check=False)
    assert refused.returncode and 'fenced' in refused.stderr, refused.stderr[-1500:]
    before = host.effects()
    psql('UPDATE queue SET done=true')  # the operator reconciles restored work with the providers
    review = json.loads(host.deploy('enroll').stdout)
    expect((sorted(review['components']), bool(review['releases_fence'])), ([], True), 'the release')
    host.deploy('enroll --confirm-enrollment-sha256 ' + review['enrollment_sha256'])
    host.reboot()
    host.resumed()
    expect((host.active(), host.effects()), (set(), before), 'released, but nothing activated')
    host.ssh(GUEST + 'activate')
    start()
    enroll()
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS), 'running components')
    host.queue('restored')
    host.completed('restored')


@case('7. A reboot in the middle of a backup starts what the backup had stopped')
def backup():
    host.ssh('cd /home/dankmushrooms/RootedOps; printf "[Timer]\\nOnActiveSec=1d\\n" > /etc/systemd/system/dank-customer-sync.timer; '  # the script requires it
             'printf "[Service]\\nType=oneshot\\nExecStart=/bin/true\\n" > /etc/systemd/system/dank-customer-sync.service; systemctl daemon-reload; '
             'export BACKUP_FENCE_COMMERCE_TIMERS=true; source backup/commerce-timer-fence.sh && fence_commerce_timers')
    assert not host.active() & set(TIMERS)
    host.deploy('hold --component stock')  # a pause during the backup is final
    host.reboot()
    expect(host.resumed()['ok'], True, 'boot service')
    expect(host.active(), set(UNITS) - {'stock'}, 'running components')
    host.queue('backup')
    host.completed('backup', set(KINDS) - {'stock'})
    host.deploy('resume --component stock')
    host.completed('backup')


@case('8. A copy of the disk on another machine starts nothing')
def clone():
    global host
    host.queue('clone')
    host.completed('clone')
    host.shut_down()
    original = host
    subprocess.run(['qemu-img', 'create', '-q', '-f', 'qcow2', '-b', str(original.disk), '-F', 'qcow2', str(WORK / 'clone.qcow2')], check=True)
    host = Machine(WORK / 'clone.qcow2', '51113333', '52:54:00:00:00:02')
    host.power_on()
    expect(host.ended(), 3, 'boot service of the copy')
    # Work that waits on the copy. Queued before the copy was made, the original could still complete it.
    host.ssh('for i in $(seq 90); do docker exec mushroomprocess-bridge-postgres pg_isready -q -U postgres -d mushroomprocess_bridge && exit 0; sleep 1; done; exit 1')
    host.queue('on-the-copy')
    host.reboot()
    expect((host.ended(), host.active()), (3, set()), 'the copy after another reboot')
    host.ssh('! ls /run/rootedops/*-authorized /run/rootedops/*.env 2>/dev/null')
    found = attention()
    assert any('another machine' in a for a in found), found
    time.sleep(10)  # longer than one interval of every worker
    expect([line for line in host.effects() if line.endswith(' on-the-copy')], [], 'operations of the copy')
    host.process.kill()
    host.process.wait()
    host = original
    host.power_on()
    expect(host.resumed()['ok'], True, 'boot service of the original')
    host.queue('for-the-original')
    host.completed('for-the-original')


@case('9. No financial, inventory, notification or carrier operation ran twice')
def duplicates():
    found = host.effects()
    expect(len(found), len(set(found)), 'every operation once')
    expect({line.split()[0] for line in found}, set(KINDS.values()), 'kinds of operations')
    results.append(f'{len(found)} operations, each exactly once')


host.process.kill()
summary = '\n'.join('- ' + r for r in results)
print('::notice title=Reboot acceptance::' + summary.replace('\n', '%0A'))
if os.environ.get('GITHUB_STEP_SUMMARY'):
    Path(os.environ['GITHUB_STEP_SUMMARY']).write_text('### Reboot acceptance\n\n' + summary + '\n')

#!/usr/bin/env python3
"""Prepare future acceptance assets. Never contacts Test3; execution is explicit.

Small workload uses a reviewed, already prepared offline Linux bootstrap image.
No Linode bootstrap, cloud API, networked guest, or full-stack image load occurs.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from recovery_orchestrator import Blocked, digest, private_dir, read, repository_seal, validate_plan, write


def command(argv, **kwargs):
    return subprocess.check_output(argv,text=True,**kwargs).strip()


def make_bundle(path):
    root=private_dir(path)
    payload={'scope':'synthetic-only','rows':[[1,'synthetic-alpha'],[2,'synthetic-beta']]}
    write(root/'synthetic.json',payload,exclusive=True)
    write(root/'fixture-inventory.json',{'format':1,'scope':'orchestration-fixture','rows':2,
          'full_stack_backup':False},exclusive=True)
    hashes=''.join(digest(root/name)+'  '+name+'\n' for name in ('synthetic.json','fixture-inventory.json'))
    fd=os.open(root/'SHA256SUMS',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:f.write(hashes);f.flush();os.fsync(f.fileno())
    return root


def cloud_seed(machine):
    # Frozen bootstrap prerequisite: cloud-init, Python, Git, iproute2, QGA,
    # and kernel 9p/virtio modules already installed. No package downloads.
    return '''#cloud-config
network: {config: disabled}
growpart: {mode: off}
resize_rootfs: false
ssh_pwauth: false
bootcmd:
  - [systemctl, mask, apt-daily.timer, apt-daily-upgrade.timer, unattended-upgrades.service]
write_files:
  - path: /etc/machine-id
    permissions: '0444'
    content: MACHINE_ID
runcmd:
  - [mkdir, -p, /opt/rootedops-source, /recovery/fixture, /var/lib/rootedops-fixture/environment]
  - [mount, -t, 9p, -o, 'trans=virtio,version=9p2000.L,ro', rootedops_source, /opt/rootedops-source]
  - [mount, -t, 9p, -o, 'trans=virtio,version=9p2000.L,ro', rootedops_fixture, /recovery/fixture]
  - [env, HOME=/root, git, config, --global, --add, safe.directory, /opt/rootedops-source]
  - [sh, -c, 'umask 077; echo synthetic-only-v1 > /var/lib/rootedops-fixture/environment/ORCHESTRATION_FIXTURE']
  - [systemctl, start, qemu-guest-agent]
'''.replace('MACHINE_ID',machine)


def qemu_args(memory=512):
    return ['-accel','tcg,thread=multi,tb-size=128','-m',str(memory),'-smp','2','-nographic','-nic','none',
        '-drive','file=/guest/disk.qcow2,format=qcow2,if=virtio',
        '-drive','file=/guest/seed.img,format=raw,if=virtio,readonly=on',
        '-chardev','socket,path=/guest/qga.sock,server=on,wait=off,id=qga0',
        '-device','virtio-serial','-device','virtserialport,chardev=qga0,name=org.qemu.guest_agent.0',
        '-virtfs','local,path=/source,mount_tag=rootedops_source,security_model=none,readonly=on',
        '-virtfs','local,path=/assets,mount_tag=rootedops_fixture,security_model=none,readonly=on',
        '-serial','file:/guest/serial.log']


def prepare_guests(config, output, repo, authorized):
    if not authorized:raise Blocked('explicit_disposable_host_preparation_required')
    if config.get('existing_native_rehearsal_released') is not True:
        raise Blocked('native_rehearsal_still_owned')
    repo=Path(repo).resolve();source=repository_seal(repo)
    if not (repo/'.git/HEAD').is_file():raise Blocked('separate_full_clone_required')
    base=Path(config['base']);image=config['qemu_image']
    if base.name!='disk.qcow2' or not base.is_absolute() or digest(base)!=config['base_sha256'] or not re.fullmatch('sha256:[0-9a-f]{64}',image):
        raise Blocked('reviewed_bootstrap_and_qemu_image_required')
    if config.get('bootstrap_contract')!='offline-linux-cloudinit-qga-git-python-9p-v1':
        raise Blocked('frozen_bootstrap_contract_required')
    actual=command(['docker','image','inspect','--format','{{.Id}}',image])
    if actual!=image:raise Blocked('qemu_image_identity_changed')
    root=Path(output)
    if root.exists():raise Blocked('new_acceptance_directory_required')
    root=private_dir(root);assets=make_bundle(root/'assets')
    # Resource/path receipt precedes all guest creation; no guest is started here.
    write(root/'preparation.json',{'status':'preparing','source':source,'base_sha256':config['base_sha256'],
                                  'workload':'orchestration-fixture'},exclusive=True)
    info=json.loads(command(['qemu-img','info','--output=json',str(base)]))
    if info.get('backing-filename') or info.get('format')!='qcow2':raise Blocked('standalone_frozen_bootstrap_required')
    firmware=config.get('firmware')
    if firmware and (digest(firmware['code'])!=firmware['code_sha256'] or digest(firmware['vars'])!=firmware['vars_sha256']):
        raise Blocked('frozen_firmware_identity_changed')
    candidates=[]
    for name in ('one','two'):
        guest=private_dir(root/name);machine=uuid.uuid4().hex
        command(['qemu-img','create','-f','qcow2','-F','qcow2','-b','/base/disk.qcow2','-u',str(guest/'disk.qcow2'),str(info['virtual-size'])])
        (guest/'user-data').write_text(cloud_seed(machine));os.chmod(guest/'user-data',0o600)
        (guest/'meta-data').write_text('instance-id: rootedops-fixture-'+machine+'\nlocal-hostname: fixture-'+name+'\n')
        command(['cloud-localds',str(guest/'seed.img'),str(guest/'user-data'),str(guest/'meta-data')])
        firmware_mount=[];boot_args=[]
        if firmware:
            shutil.copyfile(firmware['vars'],guest/'vars.fd');os.chmod(guest/'vars.fd',0o600)
            firmware_mount=['--mount',f"type=bind,src={firmware['code']},dst=/firmware/code.fd,readonly"]
            boot_args=['-drive','if=pflash,format=raw,readonly=on,file=/firmware/code.fd',
                       '-drive','if=pflash,format=raw,file=/guest/vars.fd']
        cid=command(['docker','create','--name','rootedops-fixture-'+machine[:12], '--network','none',
            '--restart','no','--user','0:0','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','2g','--memory-swap','2g','--cpus','2','--read-only','--tmpfs','/tmp:rw,noexec,nosuid,size=64m',
            '--mount',f'type=bind,src={repo},dst=/source,readonly',
            '--mount',f'type=bind,src={assets},dst=/assets,readonly',
            '--mount',f'type=bind,src={base},dst=/base/disk.qcow2,readonly',
            '--mount',f'type=bind,src={guest},dst=/guest',
            *firmware_mount,'--entrypoint','/bin/sh',image,'-c','umask 077; exec /usr/bin/qemu-system-x86_64 "$@"','qemu',*qemu_args(),*boot_args])
        write(guest/'guest-identity.json',{'container_id':cid,'machine_id':machine,'started':False},exclusive=True)
        candidates.append({'id':'fixture-'+name,'machine_id':machine,'workload':'orchestration-fixture',
            'repository':'/opt/rootedops-source','environment':'/var/lib/rootedops-fixture/environment',
            'worker_state':'/var/lib/rootedops-fixture/worker','backup':'/recovery/fixture','source_site':'fixture.invalid',
            'manifest_sha256':digest(assets/'SHA256SUMS'),'inventory_sha256':digest(assets/'fixture-inventory.json'),
            'min_free_bytes':16*1024**2,'min_available_memory':16*1024**2,'fixture_restore_delay':30,
            'fixture_readiness_failure':True,'application_checks':[{'script':'scripts/recovery_fixture_worker.py'}],
            'transport':{'kind':'qga','container_id':cid,'socket':str(guest/'qga.sock'),
                'read_only_mounts':['/source','/assets','/base/disk.qcow2']+(['/firmware/code.fd'] if firmware else []),
                'writable_mounts':[{'source':str(guest),'destination':'/guest'}]},'shutdown':True})
    plan={'format':1,'scope':'isolated-rehearsal','authorized':True,'candidates':candidates}
    validate_plan(plan);write(root/'plan.json',plan,exclusive=True)
    write(root/'review.json',{'scope':'synthetic-only','private_records_present':False,
                            'reviewed_plan_sha256':digest(root/'plan.json')},exclusive=True)
    write(root/'preparation-complete.json',{'status':'prepared','workload':'orchestration-fixture',
          'guest_count':2,'guests_started':False,'full_stack_backup':False},exclusive=True)
    return root/'plan.json'


def integration(manifest, destination):
    """New clone only. Normal merge conflicts stop for review; never auto-resolve."""
    if (manifest.get('repository_url')!='https://github.com/RayzorDuff/RootedOps.git'
            or not re.fullmatch('[0-9a-f]{40}',manifest.get('base_revision',''))
            or not manifest.get('predecessors') or any(not re.fullmatch('[0-9a-f]{40}',x.get('revision','')) for x in manifest['predecessors'])):
        raise Blocked('pinned_integration_manifest_required')
    if not Path(destination).is_absolute() or Path(destination).exists():raise Blocked('new_integration_checkout_required')
    command(['git','clone','--no-checkout',manifest['repository_url'],str(destination)])
    command(['git','-C',str(destination),'checkout','-b','integration/orchestration-acceptance',manifest['base_revision']])
    for item in manifest['predecessors']:
        sha=item['revision']
        if not re.fullmatch('[0-9a-f]{40}',sha):raise Blocked('exact_predecessor_revision_required')
        command(['git','-C',str(destination),'fetch','origin',sha])
        command(['git','-C',str(destination),'merge','--no-ff','--no-edit',sha])
    return command(['git','-C',str(destination),'rev-parse','HEAD'])


def report(run, output):
    from recovery_orchestrator import Controller, PHASES, read
    controller=Controller(run);value=controller.report();plan=controller.plan
    value['scope']='Orchestration only' if all(c.get('workload')=='orchestration-fixture' for c in plan['candidates']) else 'Scoped full-stack rehearsal'
    value['native_signoff']='pending independent reviewer'
    candidates=plan['candidates'];ordering=[]
    for previous,current in zip(candidates,candidates[1:]):
        stop=Path(run)/(previous['id']+':shutdown.json');start=Path(run)/(current['id']+':launch.json')
        if stop.exists() and start.exists():
            a,b=read(stop),read(start)
            ordering.append(a['status']=='passed' and a['container_exit_code']==0 and not a['oom'] and a['completed']<=b['completed'])
        else:ordering.append(False)
    value['sequential_execution_verified']=bool(ordering) and all(ordering)
    value['attempts']=controller.state['attempts']
    value['mutating_replay_detected']=any(n!=1 for key,n in controller.state['attempts'].items() if not key.endswith(':readiness'))
    write(output,value,exclusive=True)
    return value


def application_hooks(config, output, guest_root, repository):
    """Render private, candidate-specific producer specs from one reviewed input.

    output is a private staging directory. guest_root is its eventual read-only
    mount path inside that candidate; never put these credentials into Git.
    """
    from recovery_application_acceptance import CONTRACTS
    if not Path(guest_root).is_absolute() or not Path(repository).is_absolute():raise Blocked('absolute_guest_paths_required')
    root=Path(output)
    if root.exists():raise Blocked('new_private_adapter_directory_required')
    root=private_dir(root);checks=[]
    producer=Path(__file__).with_name('recovery_application_producer.py')
    supported={'authentik','wordpress-runtime','signaturegate','mushroomprocess','nocodb','n8n'}
    for app,fixture in config['applications'].items():
        if app not in supported:raise Blocked('use_existing_mailflow_woo_erp_adapter')
        write(root/(app+'-fixture.json'),fixture,exclusive=True)
        spec={'execution':'native','external_operations':False,
              'runner':str(Path(repository)/'scripts/recovery_application_producer.py'),
              'runner_sha256':digest(producer),
              'args':['--app',app,'--fixture',str(Path(guest_root)/(app+'-fixture.json')),
                      '--fixture-sha256',digest(root/(app+'-fixture.json'))]}
        write(root/(app+'-spec.json'),spec,exclusive=True)
        checks.append({'script':'scripts/recovery_application_acceptance.py','args':['--app',app,
            '--spec',str(Path(guest_root)/(app+'-spec.json')),'--spec-sha256',digest(root/(app+'-spec.json'))]})
    startup=[]
    if config.get('startup'):
        write(root/'startup.json',config['startup'],exclusive=True)
        startup=[{'script':'scripts/recovery_service_startup.py','args':['--fixture',str(Path(guest_root)/'startup.json'),
                  '--fixture-sha256',digest(root/'startup.json')]}]
    hooks={'startup_checks':startup,'application_checks':checks}
    write(root/'hooks.json',hooks,exclusive=True)
    return root/'hooks.json'


def select_full_stack(config, output):
    from recovery_worker import verify_inputs
    from recovery_bundle import MANIFEST,validate_bundle
    backup=Path(config['backup'])
    if config.get('scope')!='synthetic-only' or config.get('private_records_present') is not False:
        raise Blocked('reviewed_synthetic_donor_required')
    if digest(backup/'SHA256SUMS')!=config['manifest_sha256'] or digest(backup/MANIFEST)!=config['inventory_sha256']:
        raise Blocked('reviewed_full_stack_identity_changed')
    verify_inputs(backup);validate_bundle(backup)
    value={'status':'selected','scope':'synthetic-full-stack','backup':str(backup),
           'manifest_sha256':config['manifest_sha256'],'inventory_sha256':config['inventory_sha256'],
           'original_inputs_unchanged':True,'native_acceptance_claim':False}
    write(output,value,exclusive=True);return output


def exercise(run, released, timeout=3600):
    """Actual systemd/QGA trial, explicit future action on a released host only."""
    import signal
    import time
    from recovery_orchestrator import Controller, Transport, active, process_identity
    if not released:raise Blocked('native_rehearsal_release_required')
    run=Path(run);controller=Controller(run)
    if len(controller.plan['candidates'])!=2 or any(c.get('workload')!='orchestration-fixture' for c in controller.plan['candidates']):
        raise Blocked('exercise_requires_two_small_fixture_guests')
    if controller.state['status']!='prepared' or controller.state['attempts']:
        raise Blocked('exercise_requires_new_prepared_run')
    observations=private_dir(run/'native-trial')
    write(observations/'driver-started.json',{'scope':'native synthetic orchestration only'},exclusive=True)
    script=Path(__file__).resolve().with_name('recovery_orchestrator.py')
    def launch():
        unit='rootedops-fixture-'+uuid.uuid4().hex
        command(['systemd-run','--unit='+unit,'--property=Type=exec','--property=Restart=no',
                 '--property=KillMode=process','--property=UMask=0077','--property=StandardOutput=null',
                 '--property=StandardError=null','/usr/bin/python3',str(script),'resume',str(run)])
        return unit
    deadline=time.monotonic()+timeout
    def wait(predicate):
        while time.monotonic()<deadline:
            c=Controller(run)
            if c.state['status']=='blocked':raise Blocked('native_trial_blocked_preserve_evidence')
            if predicate(c):return c
            time.sleep(1)
        raise Blocked('native_trial_timeout_workers_preserved')
    first=controller.plan['candidates'][0];unit=launch()
    c=wait(lambda c:c.state['candidate']==first['id'] and c.state['phase']=='restore'
           and c.state['attempts'].get(first['id']+':restore')==1
           and Transport(c.plan,first).invoke('inspect','restore',1)['status']=='running')
    duplicate=subprocess.run(['/usr/bin/python3',str(script),'start',str(run)],capture_output=True,text=True)
    if duplicate.returncode!=2 or 'controller_or_target_busy' not in duplicate.stdout:
        raise Blocked('duplicate_controller_not_rejected')
    write(observations/'duplicate.json',{'status':'passed','exit_code':2},exclusive=True)
    identity=c.state['controller'];pid=identity['pid']
    if int(command(['systemctl','show',unit,'--property=MainPID','--value']))!=pid:
        raise Blocked('controller_identity_changed')
    fd=os.pidfd_open(pid)
    try:
        if not active(identity):raise Blocked('controller_identity_changed')
        signal.pidfd_send_signal(fd,signal.SIGKILL)
    finally:os.close(fd)
    wait(lambda c:not active(identity))
    alive=Transport(c.plan,first).invoke('inspect','restore',1)['status']=='running'
    if not alive:raise Blocked('worker_finished_before_orphan_observation')
    write(observations/'interruption.json',{'status':'passed','controller_birth':identity,'worker_observed_running':True},exclusive=True)
    launch()
    resumed=wait(lambda c:c.state['status']=='running' and active(c.state.get('controller')))
    resumed_identity=resumed.state['controller']
    write(run/'STOP',{'purpose':'native safe boundary acceptance'})
    wait(lambda c:c.state['status']=='stopped' and not active(resumed_identity))
    c=Controller(run)
    if first['id']+':restore' not in c.state['completed'] or c.state['attempts'].get(first['id']+':audit'):
        raise Blocked('boundary_stop_not_observed')
    write(observations/'boundary.json',{'status':'passed','restore_completed_before_stop':True},exclusive=True)
    launch();wait(lambda c:c.state['status']=='passed')
    value=report(run,observations/'report.json')
    if value['mutating_replay_detected'] or not value['sequential_execution_verified']:
        raise Blocked('native_orchestration_guarantee_failed')
    if any(value['attempts'].get(c['id']+':readiness')!=2 for c in controller.plan['candidates']):
        raise Blocked('controlled_readiness_failure_not_observed')
    write(observations/'trial-complete.json',{'status':'passed','scope':'native synthetic orchestration only',
          'full_stack_certified':False,'independent_native_review_required':True},exclusive=True)
    return observations/'report.json'


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    q=sub.add_parser('integrate');q.add_argument('--manifest',type=Path,required=True);q.add_argument('--destination',type=Path,required=True)
    q=sub.add_parser('prepare-small');q.add_argument('--config',type=Path,required=True);q.add_argument('--repository',type=Path,required=True);q.add_argument('--output',type=Path,required=True);q.add_argument('--authorize-disposable-host',action='store_true')
    q=sub.add_parser('application-hooks');q.add_argument('--config',type=Path,required=True);q.add_argument('--output',type=Path,required=True);q.add_argument('--guest-root',required=True);q.add_argument('--guest-repository',default='/opt/rootedops-source')
    q=sub.add_parser('select-full-stack');q.add_argument('--config',type=Path,required=True);q.add_argument('--output',type=Path,required=True)
    q=sub.add_parser('exercise');q.add_argument('--run',type=Path,required=True);q.add_argument('--existing-rehearsal-released',action='store_true')
    q=sub.add_parser('bundle');q.add_argument('--output',type=Path,required=True)
    q=sub.add_parser('report');q.add_argument('--run',type=Path,required=True);q.add_argument('--output',type=Path,required=True)
    a=p.parse_args();os.umask(0o077)
    if a.action=='integrate':print(integration(read(a.manifest),a.destination))
    elif a.action=='prepare-small':print(prepare_guests(read(a.config),a.output,a.repository,a.authorize_disposable_host))
    elif a.action=='application-hooks':print(application_hooks(read(a.config),a.output,a.guest_root,a.guest_repository))
    elif a.action=='select-full-stack':print(select_full_stack(read(a.config),a.output))
    elif a.action=='exercise':print(exercise(a.run,a.existing_rehearsal_released))
    elif a.action=='bundle':print(make_bundle(a.output))
    else:print(json.dumps(report(a.run,a.output),indent=2))


if __name__=='__main__':main()

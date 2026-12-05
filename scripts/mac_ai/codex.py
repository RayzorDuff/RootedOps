"""Native ChatGPT Codex contract without consuming inference during discovery.

The exec protocol is retained for qualification. Dispatch is blocked until a
credential-separated native execution boundary is implemented and accepted.
"""
import shutil
import subprocess
from .providers import ProviderAdapter, DoctorReport
from .schema import ContractError, AllowanceState


def build_codex_command(binary, task):
    return [binary, 'exec', '--json', '--ephemeral', '--skip-git-repo-check',
            '--sandbox', 'workspace-write' if task.authorization.mode == 'workspace-write' else 'read-only',
            '-C', task.repository, '--model', task.model.name, '-']


class NativeCodexAdapter(ProviderAdapter):
    def __init__(self, capability):
        self._capability = capability
    @property
    def capability(self):
        return self._capability
    def doctor(self, request):
        binary = shutil.which('codex')
        authenticated = False
        if binary:
            try:
                proc = subprocess.run([binary, 'login', 'status'], capture_output=True, text=True, timeout=10)
                authenticated = proc.returncode == 0 and 'ChatGPT' in proc.stdout + proc.stderr
            except (OSError, subprocess.TimeoutExpired):
                pass
        return DoctorReport(self.capability.provider_id, False, 'unhealthy',
                            'ChatGPT auth observed' if authenticated else 'ChatGPT auth not verified',
                            checks=('dispatch-blocked-native-credential-isolation-unqualified',),
                            allowance=AllowanceState('unknown', 'no-supported-quota-interface-verified').to_dict())
    def execute(self, task, authorization, eligibility):
        raise ContractError('Native Codex dispatch blocked: credential isolation and quota qualification incomplete; no allowance consumed')

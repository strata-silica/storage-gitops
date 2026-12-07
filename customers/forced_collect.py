#!/usr/bin/env python3
"""Customer-owned fixed SSH command. Install root-owned outside writable homes."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

import runtime_report
import usage_report


def collect(config):
    issued = subprocess.run(['sudo', '-n', '/usr/local/sbin/storage-report-token'],
                            capture_output=True, text=True, timeout=20)
    if issued.returncode:
        raise RuntimeError('read-only token issuance failed')
    with tempfile.TemporaryDirectory(prefix='storage-report-') as directory:
        kubeconfig = Path(directory)/'config'
        value = {'apiVersion': 'v1', 'kind': 'Config',
                 'clusters': [{'name': 'customer', 'cluster': {'server': 'https://127.0.0.1:6443',
                    'certificate-authority': '/usr/local/lib/storage-report/cluster-ca.crt'}}],
                 'users': [{'name': 'reader', 'user': {'token': issued.stdout.strip()}}],
                 'contexts': [{'name': 'reader', 'context': {'cluster': 'customer', 'user': 'reader'}}],
                 'current-context': 'reader'}
        kubeconfig.write_text(json.dumps(value))
        kubeconfig.chmod(0o600)
        os.environ['KUBECONFIG'] = str(kubeconfig)
        def allowed(*args):
            result = subprocess.run(['kubectl', '--request-timeout=10s', 'auth', 'can-i', *args],
                                    capture_output=True, text=True, timeout=20)
            return result.stdout.strip() == 'yes'
        ns, name = config['namespace'], config['recordName']
        if not allowed('get', '/version') or not allowed('list', 'nodes') or not allowed('get', 'configmap/'+name, '-n', ns):
            raise ValueError('declared reads unavailable')
        denials = [('get', 'secrets', '-A'), ('list', 'pods', '-A'), ('patch', 'nodes'),
                   ('impersonate', 'users'), ('list', 'configmaps', '-n', ns),
                   ('get', 'configmap/unrelated', '-n', ns), ('patch', 'configmap/'+name, '-n', ns)]
        if any(allowed(*args) for args in denials):
            raise ValueError('report identity can exceed its declared read scope')
        native = runtime_report.collect(config['customer'], config['recordUID'], ns, name)
        usage = usage_report.collect(config['customer'], native['pillarsVersion'])
        return {'runtime': native, 'usage': usage, 'access': 'read-only-denials-verified'}


if __name__ == '__main__':
    if os.environ.get('SSH_ORIGINAL_COMMAND') != 'collect':
        raise SystemExit(126)
    try:
        print(json.dumps(collect(json.loads(Path('/usr/local/lib/storage-report/binding.json').read_text()))))
    except Exception:
        # No raw endpoint, identity, object or subprocess output crosses SSH.
        raise SystemExit('bounded read-only report failed')

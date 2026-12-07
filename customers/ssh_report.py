#!/usr/bin/env python3
"""Collect allowlisted reports through an opt-in, pinned, forced-command SSH key.

The customer endpoint is read-only. It must reject all commands except collect;
no vendor token or remote reporting agent is installed in the cluster.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import runtime_report
import usage_report


def validate(payload, customer):
    if set(payload) != {'runtime', 'usage', 'access'} or payload['access'] != 'read-only-denials-verified':
        raise ValueError('unexpected SSH report envelope')
    native = runtime_report.validate(payload['runtime'])
    usage = usage_report.validate(payload['usage'])
    if native['customer'] != customer or usage['customer'] != customer:
        raise ValueError('SSH report customer mismatch')
    if usage['pillarsVersion'] != native['pillarsVersion']:
        raise ValueError('usage/native installed version mismatch')
    return native, usage


def collect(customer, output):
    host, user, port = (os.environ[n] for n in
                        ('CUSTOMER_REPORT_SSH_HOST', 'CUSTOMER_REPORT_SSH_USER', 'CUSTOMER_REPORT_SSH_PORT'))
    if not re.fullmatch(r'[a-zA-Z0-9.-]+', host) or not re.fullmatch(r'[a-z_][a-z0-9_-]*', user):
        raise ValueError('invalid customer SSH destination')
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError('invalid SSH port')
    with tempfile.TemporaryDirectory(prefix='storage-report-') as temporary:
        root = Path(temporary)
        key, known = root/'identity', root/'known_hosts'
        for path, value in [(key, os.environ['CUSTOMER_REPORT_SSH_PRIVATE_KEY']),
                            (known, os.environ['CUSTOMER_REPORT_SSH_KNOWN_HOSTS'])]:
            path.write_text(value+'\n')
            path.chmod(0o600)
        argv = ['ssh', '-F', '/dev/null', '-i', str(key), '-p', port,
                '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile='+str(known),
                user+'@'+host]
        # Prove the transport does not expose a general-purpose shell.
        denied = subprocess.run([*argv, 'true'], capture_output=True, timeout=30)
        if denied.returncode != 126:
            raise ValueError('report key does not enforce the fixed-command boundary')
        result = subprocess.run([*argv, 'collect'], capture_output=True, timeout=120)
        if result.returncode or len(result.stdout) > 128*1024:
            raise RuntimeError('bounded customer report failed')
        native, usage = validate(json.loads(result.stdout), customer)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output/'runtime.json').write_text(json.dumps(native, sort_keys=True)+'\n')
    (output/'report.json').write_text(json.dumps(usage, sort_keys=True)+'\n')


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--customer', required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    collect(a.customer, a.output)

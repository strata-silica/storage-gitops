from pathlib import Path
import os
import re
import subprocess
import tempfile
import unittest
import yaml
ROOT = Path(__file__).resolve().parents[1]


class PublisherRouteTest(unittest.TestCase):
    def workflow(self):
        return yaml.safe_load((ROOT/'.github/workflows/ceph-shadow-compile.yml').read_text())

    def test_existing_exact_publisher_identity_and_scope_are_preserved(self):
        workflow = self.workflow(); job = workflow['jobs']['compile-sign-promote']
        self.assertEqual(job['runs-on'], 'ubuntu-24.04')
        self.assertEqual(job['if'], "github.ref == 'refs/heads/main'")
        self.assertEqual(job['environment'], 'release-ceph-compiler')
        identity = next(s for s in job['steps'] if s.get('name') == 'Acquire artifact-publisher identity')
        self.assertEqual(identity['env']['EXECUTOR_AUDIENCE'], 'https://kube-api.re8ch.com/release-artifact-publisher')
        body = '\n'.join(s.get('run','') for s in job['steps'])
        self.assertNotIn('ssa_executor.py',body)
        self.assertNotIn('kubectl apply',body)
        self.assertIn('protected_harbor_mirror.py --apply',body)
        self.assertIn('promote_ceph.py',body)
        helper = (ROOT/'operations/releases/protected_harbor_mirror.py').read_text()
        self.assertIn('"nodeSelector": {"kubernetes.io/hostname": "r640"}',helper)

    def test_actual_identity_shell_uses_only_reviewed_public_endpoint(self):
        step = next(s for s in self.workflow()['jobs']['compile-sign-promote']['steps'] if s.get('name') == 'Acquire artifact-publisher identity')
        script = re.sub(r'\$\{\{.*?\}\}', '', step['run'])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            curl = root/'curl'; curl.write_text('#!/bin/sh\nprintf \'{"value":"fake-nonsecret"}\\n\'\n');curl.chmod(0o700)
            kubectl = root/'kubectl';kubectl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$RUNNER_TEMP/commands"\n');kubectl.chmod(0o700)
            result = subprocess.run(['bash','-euo','pipefail','-c',script],cwd=ROOT,
                env={**os.environ,'PATH':str(root)+os.pathsep+os.environ['PATH'],'RUNNER_TEMP':str(root),
                     'GITHUB_ENV':str(root/'env'),'KUBE_API_CA':'fake-nonsecret-ca',
                     'EXECUTOR_AUDIENCE':step['env']['EXECUTOR_AUDIENCE'],
                     'ACTIONS_ID_TOKEN_REQUEST_TOKEN':'fake-nonsecret','ACTIONS_ID_TOKEN_REQUEST_URL':'https://not-contacted.invalid'},capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            commands=(root/'commands').read_text()
            self.assertIn('--server=https://kube-api.service.re8ch.com',commands)
            self.assertNotIn('10.181.',commands)
            self.assertTrue(all(' config ' in (' '+line+' ') for line in commands.splitlines()))

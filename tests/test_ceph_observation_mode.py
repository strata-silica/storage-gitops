import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'operations/releases'))
import ceph_cloud_request


class CephObservationTest(unittest.TestCase):
    def test_dependency_uses_accepted_execution_without_inventing_health(self):
        state = {'releaseId':'rook-ceph', 'appliedDigest':'sha256:'+'a'*64,
                 'acceptedDigest':'sha256:'+'a'*64, 'healthyDigest':'sha256:'+'b'*64}
        self.assertTrue(ceph_cloud_request.dependency_accepted('rook-ceph', state))
        for changed in ({'blocked':True}, {'suspended':True}, {'releaseId':'other'},
                        {'acceptedDigest':'sha256:'+'c'*64}):
            self.assertFalse(ceph_cloud_request.dependency_accepted('rook-ceph', {**state, **changed}))
        legacy = {'releaseId':'rook-ceph', 'appliedDigest':'sha256:'+'a'*64, 'healthyDigest':'sha256:'+'a'*64}
        self.assertTrue(ceph_cloud_request.dependency_accepted('rook-ceph', legacy))

    def test_pending_bundle_cannot_select_old_or_caller_digest(self):
        # Pending is a release state, not a permanent property of checked-in main.
        # A reviewed promotion fills this digest while this rejection stays tested.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            relative = Path('clusters/re8ch/components/release-compat/ceph-static-releases.yaml')
            releases = list(yaml.safe_load_all((ROOT/relative).read_text()))
            pending = next(item for item in releases if item['metadata']['name'] == 'rook-ceph-cluster')
            pending['spec'].pop('bundleDigest', None)
            (root/relative).parent.mkdir(parents=True)
            (root/relative).write_text(yaml.safe_dump_all(releases))
            contract = Path('contracts/releases/ceph/rook-ceph-cluster.yaml')
            (root/contract).parent.mkdir(parents=True)
            (root/contract).write_text((ROOT/contract).read_text())
            for approved in ('', 'sha256:'+'a'*64):
                with self.subTest(approved=approved), patch.object(ceph_cloud_request, 'ROOT', root):
                    with self.assertRaisesRegex(ValueError, 'pending signed bundle promotion'):
                        ceph_cloud_request.prepare({'release': 'rook-ceph-cluster', 'approved_digest': approved}, run_id='123', actor='fixture')

    def test_default_mode_is_observation_and_acceptance_requires_execute(self):
        workflow = yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
        dispatch = workflow.get('on', workflow.get(True))['workflow_dispatch']
        self.assertIs(dispatch['inputs']['execute']['default'], False)
        self.assertIn('inputs.execute', workflow['jobs']['accept']['if'])
        for bad in ('reset', 'suspend', 'rollback', 'force-reconcile'):
            with self.assertRaisesRegex(ValueError, 'observation requires'):
                ceph_cloud_request.prepare({'release':'rook-ceph','action':bad}, run_id='123',actor='fixture')

    def test_real_workflow_stage_shells_cannot_write_in_observation_mode(self):
        workflow = yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
        scripts = [step['run'] for job in workflow['jobs'].values() for step in job.get('steps', [])
                   if step.get('name') in {'Apply schema and RBAC stages','Apply runtime workload stage','Apply Ceph custom-resource stage'}]
        self.assertEqual(len(scripts), 3)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); (root/'bundle').mkdir()
            (root/'bundle/bundle-metadata.json').write_text(json.dumps({'stages':[{'name':x} for x in ('runtime','custom-resources','storage-class')]}))
            (root/'operation-resource.json').write_text('{"metadata":{"uid":"fixture"}}')
            executable = root/'python'
            executable.write_text('#!'+sys.executable+'\nimport sys,json,pathlib\nargs=sys.argv[1:]\nif args[0].endswith("shared_writer.py"): raise SystemExit("writer must not run")\nif args[0].endswith("ssa_executor.py"):\n assert "--dry-run-only" in args\n with pathlib.Path("'+str(root/'calls.jsonl')+'").open("a") as out: out.write(json.dumps(args)+"\\n")\n print("{}")\n')
            executable.chmod(0o700)
            # kubectl in any body would be a write/transport escape from the fake executor.
            forbidden = root/'kubectl'; forbidden.write_text('#!/bin/sh\nexit 99\n'); forbidden.chmod(0o700)
            for script in scripts:
                script = re.sub(r'\$\{\{.*?\}\}', '', script)
                result = subprocess.run(['bash','-euo','pipefail','-c',script],cwd=ROOT,
                    env={**os.environ,'PATH':str(root)+os.pathsep+os.environ['PATH'],'RUNNER_TEMP':str(root),'EXECUTE':'false','RELEASE':'rook-ceph-cluster','ACTION':'reconcile'},capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
            calls = [json.loads(line) for line in (root/'calls.jsonl').read_text().splitlines()]
            self.assertEqual(len(calls),3)
            self.assertTrue(all('--dry-run-only' in call for call in calls))

    def test_real_workflow_load_rejects_legacy_non_reconcile_and_force(self):
        import datetime as dt
        import uuid
        workflow = yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
        load = next(step['run'] for step in workflow['jobs']['infra']['steps'] if step.get('id') == 'operation')
        releases = list(yaml.safe_load_all((ROOT/'clusters/re8ch/components/release-compat/ceph-static-releases.yaml').read_text()))
        release = next(item for item in releases if item['metadata']['name'] == 'rook-ceph')
        for action, force, accepted in [('reconcile', [], True), ('reset', [], False), ('suspend', [], False),
                                        ('rollback', [], False), ('reconcile', ['apps/Deployment/rook-ceph/rook-ceph-operator'], False)]:
            with self.subTest(action=action, force=force), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                legacy = {'kind':'ReleaseOperation', 'metadata': {'name':'fixture','namespace':'flux-system',
                          'uid':str(uuid.uuid4()),'creationTimestamp':dt.datetime.now(dt.timezone.utc).isoformat()},
                          'spec':{'releaseRef':'rook-ceph','action':action,'timeoutSeconds':3600,
                                  'contractDigest':release['spec']['contractDigest'], 'approvedDigest':release['spec']['bundleDigest']}}
                if force: legacy['spec']['forceConflictObjects'] = force
                executable = root/'kubectl'
                executable.write_text('#!'+sys.executable+'\nimport sys,json\nassert sys.argv[1:3] == ["get", "releaseoperation.delivery.re8ch.com"]\nprint('+repr(json.dumps(legacy))+')\n')
                executable.chmod(0o700)
                result = subprocess.run(['bash','-euo','pipefail','-c',load],cwd=ROOT,
                    env={**os.environ,'PATH':str(root)+os.pathsep+os.environ['PATH'],'RUNNER_TEMP':str(root),
                         'REQUEST_INPUTS':json.dumps({'operation_id':'fixture','action':'reconcile','execute':False}),
                         'GITHUB_RUN_ID':'123','GITHUB_ACTOR':'fixture','GITHUB_OUTPUT':str(root/'output'),
                         'GITHUB_ENV':str(root/'env')},capture_output=True,text=True)
                self.assertEqual(result.returncode == 0,accepted,result.stderr)
                self.assertEqual((root/'request/operation-resource.json').exists(),accepted)

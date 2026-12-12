import datetime as dt
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('render_status', ROOT/'operations/customers/render_status.py')
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)


class StatusEvidenceTests(unittest.TestCase):
    def test_fresh_collector_does_not_refresh_old_native_delivery(self):
        now = dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc)
        old = {'observedHour': '2026-12-05T23:00Z'}
        recent = {'observedHour': '2026-12-07T12:00Z'}
        self.assertEqual(status.runtime_state(old, now, 24), 'stale')
        self.assertEqual(status.usage_state(recent, now, 24), 'reporting')
        self.assertEqual(status.runtime_state(None, now, 24), 'not-reporting')

    def test_skipped_or_unrelated_delivery_does_not_mean_installed(self):
        now = dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc)
        run = {'updated_at': '2026-12-07T12:00:00Z', 'conclusion': 'success'}
        self.assertEqual(status.classify(run, [{'name': 'infra', 'conclusion': 'skipped'}], now, 36, 'infra'), 'manual')
        self.assertEqual(status.classify(run, [{'name': 'runtime', 'conclusion': 'success'}], now, 36, 'infra'), 'manual')
        self.assertEqual(status.classify(run, [{'name': 'infra', 'conclusion': 'success'}], now, 36, 'infra'), 'delivered')

class DeploymentReceiptTests(unittest.TestCase):
    def test_dry_run_or_missing_durable_acceptance_never_becomes_deployment(self):
        import sys
        sys.path.insert(0, str(ROOT/'operations/customers'))
        import deployment_receipts as receipts
        run = {'path':'.github/workflows/ceph-static-release.yml','head_branch':'main',
               'event':'workflow_dispatch','status':'completed','head_sha':'a'*40,'id':123}
        result = {'releaseId':'rook-ceph','outcome':'dry-run','approvedDigest':'sha256:'+'b'*64,
                  'finishedAt':'2026-12-12T00:00:00Z'}
        with self.assertRaises(ValueError):
            receipts.summarize(run,result,None)
        result['outcome']='applied'
        with self.assertRaises(ValueError):
            receipts.summarize(run,result,None)
        result['acceptedDigest']=result['approvedDigest']
        summary=receipts.summarize(run,result,{'release':'rook-ceph',
            'health':{'status':'degraded'},'observedAt':'2026-12-12T01:00:00Z'})
        self.assertEqual(summary['execution'],'applied')
        self.assertEqual(summary['health']['status'],'degraded')
        self.assertEqual(summary['functionalAcceptance'],'not-inferred')
        for field,value in [('head_branch','unreviewed'),('path','.github/workflows/validate.yml')]:
            wrong={**run,field:value}
            with self.assertRaises(ValueError):
                receipts.summarize(wrong,result,None)


    def test_durable_readback_refuses_other_operation_or_digest(self):
        import sys,json
        sys.path.insert(0, str(ROOT/'operations/customers'))
        import deployment_receipts as receipts
        result={'releaseId':'rook-ceph','operationId':'op-a','outcome':'applied',
                'approvedDigest':'sha256:'+'a'*64}
        state={'releaseId':'rook-ceph','lastOperationId':'op-a',
               'acceptedDigest':result['approvedDigest'],'appliedDigest':result['approvedDigest']}
        value=receipts.verify_state(result,{'data':{'accepted-state.json':json.dumps(state)}})
        self.assertEqual(value['acceptedDigest'],result['approvedDigest'])
        state['lastOperationId']='old-op'
        with self.assertRaises(ValueError):
            receipts.verify_state(result,{'data':{'accepted-state.json':json.dumps(state)}})


    def test_file_service_receipt_requires_its_own_reviewed_producer(self):
        import sys
        sys.path.insert(0,str(ROOT/'operations/customers'))
        import deployment_receipts as receipts
        run={'path':'.github/workflows/storage-static-release.yml','head_branch':'main',
             'event':'workflow_dispatch','status':'completed','head_sha':'a'*40,'id':456}
        result={'releaseId':'main-data-storage-cloud-disk','outcome':'applied',
                'approvedDigest':'sha256:'+'b'*64,'acceptedDigest':'sha256:'+'b'*64,
                'finishedAt':'2026-12-12T00:00:00Z'}
        value=receipts.summarize(run,result,None)
        self.assertEqual(value['service'],'cloud-disk')
        self.assertEqual(value['health']['status'],'unknown')
        run['path']='.github/workflows/ceph-static-release.yml'
        with self.assertRaises(ValueError):receipts.summarize(run,result,None)

    def test_mcp_healthy_receipt_needs_generation_and_artifact_bound_readiness(self):
        import sys
        sys.path.insert(0,str(ROOT/'operations/customers'))
        import deployment_receipts as receipts
        run={'path':'.github/workflows/storage-static-release.yml','head_branch':'main',
             'event':'workflow_dispatch','status':'completed','head_sha':'a'*40,'id':456}
        artifact='sha256:'+'b'*64
        result={'releaseId':'main-data-storage-toolhive-system','outcome':'applied',
                'approvedDigest':artifact,'acceptedDigest':artifact,'finishedAt':'2026-12-12T00:00:00Z'}
        observation={'releaseId':result['releaseId'],'digest':artifact,'health':{'status':'healthy'}}
        self.assertEqual(receipts.summarize(run,result,observation)['health']['status'],'unknown')
        observation['readinessEvidence']={'kind':'MCPServer','generation':2,'observedGeneration':2,
                                         'acceptedImageMatches':True,'readyReplicas':1}
        self.assertEqual(receipts.summarize(run,result,observation)['health']['status'],'healthy')
        observation['digest']='sha256:'+'c'*64
        self.assertEqual(receipts.summarize(run,result,observation)['health']['status'],'unknown')

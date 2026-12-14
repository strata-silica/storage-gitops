import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/interfaces'))
import console as bridge_module
import workflow
sys.path.insert(0,str(ROOT/'operations/customers'))
import deployment_receipts
import readme_table
import reconcile_plan


class Workflows(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'report.json'
    def test_dependency_outputs_and_async_completion_without_persisting_data(self):
        plan={'steps':[{'id':'read','request':{'operation':'read'}},
            {'id':'write','needs':['read'],'request':{'operation':'write','base64':{'$from':'read#/base64'}}},
            {'id':'copy','needs':['write'],'request':{'operation':'copy'}}]}
        calls=[]
        def invoke(req):
            calls.append(req)
            return {'read':{'base64':'fixture-private-data'},'write':{'ok':True},
                'copy':{'jobId':'native-job'},'job':{'state':'succeeded'}}[req['operation']]
        result=workflow.run(plan,invoke,self.path,interval=0)
        self.assertEqual(result['state'],'succeeded')
        self.assertEqual(calls[1]['base64'],'fixture-private-data')
        self.assertNotIn('fixture-private-data',self.path.read_text())
        with patch.object(workflow,'time') as clock:
            result=workflow.run(plan,lambda _:self.fail('completed mutations replayed'),self.path,resume=True)
        self.assertEqual(result['state'],'succeeded')
    def test_cycles_fail_before_any_operation_or_report(self):
        plan={'steps':[{'id':'a','needs':['b'],'request':{'operation':'copy'}},
            {'id':'b','needs':['a'],'request':{'operation':'copy'}}]}
        with self.assertRaises(ValueError):workflow.run(plan,lambda _:self.fail('called'),self.path)
        self.assertFalse(self.path.exists())
    def test_unknown_job_or_lost_mutation_cannot_be_replayed(self):
        plan={'steps':[{'id':'copy','request':{'operation':'copy'}}]}
        calls=[]
        def invoke(req):calls.append(req);return {'jobId':'lost'} if req['operation']=='copy' else {}
        with self.assertRaises(ValueError):workflow.run(plan,invoke,self.path,interval=0)
        self.assertEqual(json.loads(self.path.read_text())['state'],'unknown')
        with self.assertRaises(ValueError):workflow.run(plan,lambda _:self.fail('replayed'),self.path,resume=True)
        self.assertEqual(len(calls),2)
    def test_resume_polls_native_job_without_starting_duplicate(self):
        plan={'steps':[{'id':'copy','request':{'operation':'copy'}}]}
        fingerprint=hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        workflow.save(self.path,{'planSHA256':fingerprint,'state':'running','steps':{'copy':{'state':'running','jobId':'existing'}}})
        requests=[]
        def invoke(req):requests.append(req);return {'state':'succeeded'}
        self.assertEqual(workflow.run(plan,invoke,self.path,resume=True)['state'],'succeeded')
        self.assertEqual(requests,[{'operation':'job','jobId':'existing'}])


class LocalConsole(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.seen=[]
        class Fake:
            def native(_,provider,path,method,data,headers):
                self.seen.append((provider,path,method,data,headers.get('X-Accept-Vulnerabilities')))
                return 200,{'Content-Type':'application/octet-stream'},b'fixture-binary\x00'
        self.server=bridge_module.ThreadingHTTPServer(('127.0.0.1',0),bridge_module.handler(Fake(),'fixture-session',Path(self.temp.name),'fixture-launch'))
        self.thread=threading.Thread(target=self.server.serve_forever);self.thread.start()
        self.origin='http://127.0.0.1:'+str(self.server.server_port)
        self.cookie='storage_session_'+str(self.server.server_port)+'=fixture-session'
        self.addCleanup(self.stop)
    def stop(self):self.server.shutdown();self.server.server_close();self.thread.join()
    def request(self,path,method='GET',data=None,headers=None):
        return urlopen(Request(self.origin+path,method=method,data=data,headers=headers or {}),timeout=5)
    def test_public_local_page_sets_http_only_session_and_does_not_embed_credentials(self):
        with self.request('/?launch=fixture-launch') as r:
            self.assertIn('HttpOnly',r.headers['Set-Cookie']);self.assertIn('SameSite=Strict',r.headers['Set-Cookie'])
            body=r.read();self.assertNotIn(b'fixture-session',body);self.assertIn(b'telemetry',body)
    def test_native_methods_binary_query_and_headers_are_preserved(self):
        for method in ['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS']:
            with self.request('/native/harbor/api/v2.0/projects/a/repositories/b%252Fc?with_signature=true',method,
                b'binary\x00' if method!='GET' else None,{'Cookie':self.cookie,'X-Accept-Vulnerabilities':'fixture-media'}) as r:
                self.assertEqual(r.read(),b'' if method=='HEAD' else b'fixture-binary\x00')
            self.assertIn('b%252Fc?with_signature=true',self.seen[-1][1])
            self.assertEqual(self.seen[-1][2],method)
            self.assertEqual(self.seen[-1][4],'fixture-media')
    def test_cross_origin_and_missing_session_are_denied(self):
        for headers in [{},{'Cookie':self.cookie,'Origin':'https://other.invalid'},
                        {'Cookie':self.cookie,'Host':'attacker.invalid'}]:
            with self.assertRaises(HTTPError) as error:self.request('/native/harbor/api/v2.0/projects',headers=headers)
            self.assertEqual(error.exception.code,403)
        self.assertEqual(self.seen,[])
    def test_launch_url_is_required_and_one_use(self):
        with self.assertRaises(HTTPError):self.request('/')
        with self.request('/?launch=fixture-launch') as r:r.read()
        with self.assertRaises(HTTPError):self.request('/?launch=fixture-launch')
        with self.request('/',headers={'Cookie':self.cookie}) as r:self.assertEqual(r.status,200)
    def test_encoded_rook_paths_cannot_reach_secret_apis(self):
        b=bridge_module.Bridge(SimpleNamespace(context='fixture'))
        with patch.object(b,'kubectl') as k:
            with self.assertRaises(ValueError):b.native('rook','/apis/ceph.rook.io/v1/%252e%252e/%252e%252e/api/v1/secrets','GET',None,{})
            k.assert_not_called()
    def test_rook_write_does_not_invoke_kubernetes(self):
        b=bridge_module.Bridge(SimpleNamespace(context='fixture'))
        with patch.object(b,'kubectl') as k:
            with self.assertRaises(ValueError):b.native('rook','/apis/ceph.rook.io/v1/namespaces/a/cephblockpools','POST',b'{}',{})
            k.assert_not_called()
    def test_native_commands_reject_unconfigured_remote_and_implicit_deletes(self):
        b=bridge_module.Bridge(SimpleNamespace(context='fixture'))
        with patch.object(b,'kubectl',return_value=b'approved:\n') as k:
            with self.assertRaises(ValueError):b.command({'command':'sync','source':'approved:a','destination':'approved:b'})
            with self.assertRaises(ValueError):b.command({'command':'copy','source':'/etc/passwd','destination':'approved:b'})
            with self.assertRaises(ValueError):b.command({'command':'config','source':'approved:a','destination':'approved:b'})
            result=b.command({'command':'check','source':'approved:a','destination':'approved:b','options':{'checkers':4,'include':['*.json']}})
            self.assertTrue(result['ok']);self.assertIn('--include=*.json',k.call_args.args[1])


class PublishedContracts(unittest.TestCase):
    def test_standard_proves_complete_native_coverage_and_formal_schemas(self):
        import yaml,jsonschema
        standard=json.loads((ROOT/'api/standard.json').read_text())
        schema=json.loads((ROOT/'schemas/openapi-3.0.schema.json').read_text())
        for entry in standard['documents']:
            raw=(ROOT/entry['path']).read_bytes();self.assertEqual(hashlib.sha256(raw).hexdigest(),entry['sha256'])
            v=yaml.safe_load(raw);self.assertEqual(len(v['paths']),entry['paths'])
            if 'openapi' in v:jsonschema.validate(v,schema)
        native=yaml.safe_load((ROOT/'api/harbor/swagger.yaml').read_text())
        self.assertEqual(json.loads((ROOT/'api/harbor/swagger.json').read_text()),native)
        self.assertEqual(next(e for e in standard['documents'] if e['id']=='harbor')['operations'],203)
        text=json.dumps(native)
        for name in ['sbom','with_signature','getVulnerabilitiesAddition','replication','retentions','webhook','quotas']:
            self.assertIn(name,text)
        rook=json.loads((ROOT/'api/rook/openapi.json').read_text())
        for resource in ['cephblockpoolradosnamespaces','cephfilesystemsubvolumegroups','cephobjectstoreusers','cephrbdmirrors','cephfilesystemmirrors']:
            self.assertTrue(any(resource in path for path in rook['paths']))
    def test_one_readme_row_per_customer_and_conservative_ceph_aggregate(self):
        data=json.loads((ROOT/'customers/customers.json').read_text());invitations=readme_table.invited()
        self.assertIn(readme_table.table(data,invitations),(ROOT/'README.md').read_text())
        other=copy.deepcopy(data['customers'][0]);other.update(id='other',name='Other');data['customers'].append(other)
        rows=readme_table.table(data,invitations);self.assertEqual(rows.count('| RE8CH |'),1);self.assertEqual(rows.count('| Other |'),1)
        self.assertIn('other-ceph-deployment.svg',rows)
        native={'execution':'applied','date':'2026-12-12','health':{'status':'healthy'}}
        value=deployment_receipts.combined_ceph_badge('fixture',{'ceph-csi-drivers':native})
        self.assertIn('awaiting',value['message'])
        unknown={**native,'health':{'status':'unknown'}}
        value=deployment_receipts.combined_ceph_badge('fixture',{'ceph-csi-drivers':native,'rook-ceph-cluster':unknown})
        self.assertIn('unknown',value['message'])
    def test_customer_reconcile_uses_only_reviewed_supplier_workflows(self):
        data=json.loads((ROOT/'customers/reconcile.json').read_text())
        self.assertEqual(len(reconcile_plan.plan(data,'re8ch')['include']),4)
        with self.assertRaises(ValueError):reconcile_plan.plan(data,'not-invited')
        altered=copy.deepcopy(data);altered['customers'][0]['releases'][0]['inputs']['action']='force-reconcile'
        with self.assertRaises(ValueError):reconcile_plan.plan(altered)
        source=(ROOT/'.github/workflows/customer-reconcile.yml').read_text()
        self.assertNotIn('kubectl',source);self.assertNotIn('secrets.',source);self.assertIn('gh run watch',source)

import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('storagectl', ROOT/'operations/interfaces/storagectl.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

class Handler(BaseHTTPRequestHandler):
    seen = []
    def log_message(self, *args): pass
    def do_GET(self):
        self.seen.append((self.path, self.headers.get('Authorization')))
        self.__class__.custom=self.headers.get('X-Accept-Vulnerabilities')
        if self.path == '/redirect':
            self.send_response(302); self.send_header('Location', '/leak'); self.end_headers(); return
        if self.path == '/denied':
            self.send_response(403); self.end_headers(); self.wfile.write(b'fixture-sensitive-body'); return
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')

class InfrastructureInterfaces(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()
    def args(self, **kw):
        values = dict(url='http://127.0.0.1:'+str(self.server.server_port), allow_http=True,
            accept='application/json', bearer_env=None, user_env=None, password_env=None,
            ca_file=None, timeout=2)
        values.update(kw); return argparse.Namespace(**values)
    def test_noninteractive_basic_auth_and_json(self):
        with patch.dict(os.environ, {'FIXTURE_USER':'robot','FIXTURE_PASSWORD':'fixture-only'}):
            result = cli.request(self.args(user_env='FIXTURE_USER',password_env='FIXTURE_PASSWORD'), '/projects')
        self.assertEqual(json.loads(result), {'ok':True})
        self.assertEqual(Handler.seen[-1][1], 'Basic '+base64.b64encode(b'robot:fixture-only').decode())
    def test_bearer_and_error_body_not_exposed(self):
        with patch.dict(os.environ, {'FIXTURE_TOKEN':'fixture-only'}):
            with self.assertRaisesRegex(ValueError, '^service returned HTTP 403$'):
                cli.request(self.args(bearer_env='FIXTURE_TOKEN'), '/denied')
    def test_native_headers_use_environment_and_reject_transport_override(self):
        with patch.dict(os.environ, {'FIXTURE_HEADER':'fixture-scan-policy'}):
            cli.request(self.args(header_env=['X-Accept-Vulnerabilities=FIXTURE_HEADER']),'/projects')
            self.assertEqual(Handler.custom,'fixture-scan-policy')
            with self.assertRaisesRegex(ValueError,'transport headers'):
                cli.request(self.args(header_env=['Host=FIXTURE_HEADER']),'/projects')
        with patch.dict(os.environ, {'FIXTURE_HEADER':'bad\nheader'}):
            with self.assertRaisesRegex(ValueError,'invalid HTTP header'):
                cli.request(self.args(header_env=['X-Accept-Vulnerabilities=FIXTURE_HEADER']),'/projects')
    def test_redirect_does_not_forward_credential(self):
        start=len(Handler.seen)
        with patch.dict(os.environ, {'FIXTURE_TOKEN':'fixture-only'}):
            with self.assertRaisesRegex(ValueError, 'HTTP 302'):
                cli.request(self.args(bearer_env='FIXTURE_TOKEN'), '/redirect')
        self.assertEqual(len(Handler.seen)-start, 1)
    def test_https_required_and_origin_cannot_be_overridden(self):
        with self.assertRaisesRegex(ValueError, 'HTTPS required'):
            cli.request(self.args(allow_http=False), '/projects')
        for path in ['//other.invalid/path','/../path','/path\r\nAuthorization:bad']:
            with self.assertRaises(ValueError): cli.request(self.args(),path)
        with self.assertRaises(ValueError):cli.request(self.args(url='https://user:password@example.invalid'),'/')
    def test_missing_and_malformed_credentials_do_not_leak(self):
        with self.assertRaisesRegex(ValueError,'unset'):
            cli.request(self.args(bearer_env='STRATA_UNSET_FIXTURE'),'/')
        with patch.dict(os.environ, {'FIXTURE_TOKEN':'fixture-secret\nextra'}):
            with self.assertRaisesRegex(ValueError,'^invalid HTTP header configuration$'):
                cli.request(self.args(bearer_env='FIXTURE_TOKEN'),'/')
    def test_context_required_and_rook_cannot_read_secrets(self):
        with patch.object(cli.subprocess,'run') as run:
            self.assertEqual(cli.main(['rook','--context','fixture','get','secrets']),1)
            run.assert_not_called()
            self.assertEqual(cli.main(['rook','--context','fixture','get','cephclusters.ceph.rook.io']),0)
            self.assertEqual(run.call_args.args[0],['kubectl','--context','fixture','-n','rook-ceph','get','cephclusters.ceph.rook.io','-o','json'])
    def test_ceph_schema_is_portable_and_has_valid_media_schema(self):
        raw={'openapi':'3.0.0','host':'installation-specific','basePath':'/','schemes':['https'],
             'servers':[{'url':'installation-specific'}], 'paths':{'/api/health/full':{'get':{
             'description':None,'responses':{'200':{'description':'OK','content':{'application/json':{'type':'object'}}}}}}}}
        result=cli.ceph_schema(raw)
        self.assertNotIn('host',result); self.assertNotIn('description',result['paths']['/api/health/full']['get'])
        self.assertEqual(result['servers'],[{'url':'/'}])
        self.assertEqual(result['paths']['/api/health/full']['get']['responses']['200']['content']['application/json'],{'schema':{'type':'object'}})
        self.assertIn('host',raw)
    def test_vendored_harbor_digest_and_file_contract_scope(self):
        import hashlib
        catalog=json.loads((ROOT/'api/interfaces.json').read_text())
        self.assertEqual(hashlib.sha256((ROOT/'api/harbor/swagger.yaml').read_bytes()).hexdigest(),catalog['interfaces']['harbor']['schema']['sha256'])
        file_api=json.loads((ROOT/'api/rclone/openapi.json').read_text())
        self.assertEqual(file_api['paths']['/internal/call']['post']['security'],[{'fileServiceBearer':[]}])
        self.assertEqual(len(file_api['components']['schemas']),13)
        self.assertNotIn('/rc/list',file_api['paths'])

    def test_vendored_openapi_documents_validate(self):
        import jsonschema
        schema=json.loads((ROOT/'schemas/openapi-3.0.schema.json').read_text())
        for name in ('ceph','rclone'):
            jsonschema.validate(json.loads((ROOT/'api'/name/'openapi.json').read_text()),schema)
    def test_embedded_native_transports_compile(self):
        compile(cli.CEPH_SCHEMA_EXPORT,'ceph-schema','exec')
        compile(cli.CEPH_POD_REQUEST,'ceph-request','exec')
        compile(cli.FILE_POD_REQUEST,'file-request','exec')

    def test_client_installs_without_service_or_cluster_credentials(self):
        import tempfile,subprocess
        spec=importlib.util.spec_from_file_location('installer',ROOT/'operations/interfaces/install.py')
        installer=importlib.util.module_from_spec(spec);spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as prefix:
            executable=installer.install(ROOT,prefix)
            self.assertEqual(subprocess.check_output([str(executable),'--version'],text=True).strip(),'storagectl 1.1.0')
            data=subprocess.check_output([str(executable),'rclone','schema'])
            self.assertEqual(json.loads(data)['openapi'],'3.0.3')

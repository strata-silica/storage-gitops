import importlib.util
import json
from pathlib import Path
import sys
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

INTERFACES = Path(__file__).resolve().parents[1] / 'operations/interfaces'
sys.path.insert(0, str(INTERFACES))
spec = importlib.util.spec_from_file_location('verify_harbor', INTERFACES/'verify_harbor.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class Response:
    def __init__(self, status=200, headers=None, body=b''):
        self.status, self.headers, self.body = status, headers or {}, body
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, limit): return self.body[:limit]


class Registry:
    def __init__(self, corrupt=False):
        self.corrupt = corrupt
        self.uploaded = {}
    def open(self, req, timeout):
        path = req.full_url.split('https://registry.invalid',1)[1]
        auth = req.get_header('Authorization')
        if path == '/v2/' or (req.method=='GET' and '/manifests/' in path and not auth):
            raise HTTPError(req.full_url,401,'denied',{'WWW-Authenticate':
                'Bearer realm="https://registry.invalid/service/token",service="harbor-registry"'},None)
        if path.startswith('/service/token?'):
            assert auth.startswith('Basic ')
            return Response(body=b'{"token":"fixture-token"}')
        assert auth == 'Bearer fixture-token'
        if req.method=='POST':
            return Response(202,{'Location':'/v2/owned/storage-interface-smoke/blobs/uploads/fixture'})
        if req.method=='PUT':
            self.uploaded[client.digest(req.data)] = req.data
            return Response(201,{'Docker-Content-Digest':client.digest(req.data)})
        key = path.rsplit('/',1)[1]
        data = self.uploaded[key]
        if self.corrupt and '/blobs/' in path: data += b'corrupted'
        return Response(body=data)


class HarborVerification(unittest.TestCase):
    credential = {'registry':'https://registry.invalid','project':'owned',
        'username':'fixture-robot','password':'fixture-password'}
    def management(self, args, path):
        if path.endswith('/configurations'): raise ValueError('service returned HTTP 403')
        return b'[]'
    def test_native_push_pull_and_scoped_denials(self):
        with patch.object(client,'request',side_effect=self.management), patch.object(client,'build_opener',return_value=Registry()):
            result = client.verify(self.credential,'fixture-1')
        self.assertTrue(result['anonymousDenied'])
        self.assertTrue(result['systemConfigurationDenied'])
        self.assertEqual(result['byteIntegrity'],'passed')
        self.assertNotIn('fixture-password',json.dumps(result))
        self.assertNotIn('fixture-token',json.dumps(result))
    def test_corrupted_download_fails_integrity(self):
        with patch.object(client,'request',side_effect=self.management), patch.object(client,'build_opener',return_value=Registry(corrupt=True)):
            with self.assertRaisesRegex(ValueError,'pulled OCI bytes differ'):
                client.verify(self.credential,'fixture-2')
    def test_registry_cannot_redirect_credentials_to_another_origin(self):
        for target in ['https://other.invalid/upload','http://registry.invalid/upload','//other.invalid/upload','https://user:password@registry.invalid/upload']:
            with self.assertRaises(ValueError): client.same_origin('https://registry.invalid',target)
    def test_overscoped_robot_fails_verification(self):
        with patch.object(client,'request',return_value=b'[]'):
            with self.assertRaisesRegex(ValueError,'unexpectedly has system'):
                client.verify(self.credential,'fixture-3')

    def test_each_run_changes_the_manifest(self):
        with patch.object(client,'request',side_effect=self.management), patch.object(client,'build_opener',return_value=Registry()):
            first = client.verify(self.credential,'run-42-1')
            second = client.verify(self.credential,'run-42-2')
        self.assertNotEqual(first['manifestDigest'], second['manifestDigest'])
        self.assertEqual(second['probeRevision'], 'run-42-2')

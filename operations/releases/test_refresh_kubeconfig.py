import os
import base64
import ssl
import subprocess
import threading
import http.server
import urllib.request
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import refresh_kubeconfig
from ssa_executor import Rejected


class RefreshKubeconfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_dir = tempfile.TemporaryDirectory()
        directory = Path(cls.cert_dir.name)
        cls.cert = directory / 'ca.pem'
        cls.key = directory / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(cls.key), '-out', str(cls.cert), '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
                        '-addext', 'basicConstraints=critical,CA:TRUE'],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.ca = cls.cert.read_text()

    @classmethod
    def tearDownClass(cls):
        cls.cert_dir.cleanup()

    oidc = {
        'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://example.actions.githubusercontent.com/token',
        'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'request-token',
        'EXECUTOR_AUDIENCE': 'https://kube-api.re8ch.com/release-executor-data-storage',
    }

    def kubeconfig(self, directory: str, token: str = 'initial-token') -> Path:
        path = Path(directory) / 'executor.kubeconfig'
        path.write_text(yaml.safe_dump({
            'users': [{'name': 'release-executor', 'user': {'token': token}}],
        }))
        return path

    def test_fresh_initial_credential_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self.kubeconfig(directory)
            env = {**self.oidc, 'KUBECONFIG': str(path)}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(refresh_kubeconfig.Executor, 'actions_kube_token', return_value=None):
                refresh_kubeconfig.refresh()
            self.assertEqual(yaml.safe_load(path.read_text())['users'][0]['user']['token'], 'initial-token')

    def test_refreshed_credential_replaces_initial_credential(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self.kubeconfig(directory)
            env = {**self.oidc, 'KUBECONFIG': str(path)}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(refresh_kubeconfig.Executor, 'actions_kube_token', return_value='new-token'):
                refresh_kubeconfig.refresh()
            self.assertEqual(yaml.safe_load(path.read_text())['users'][0]['user']['token'], 'new-token')

    def test_reuse_requires_complete_oidc_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self.kubeconfig(directory)
            with mock.patch.dict(os.environ, {'KUBECONFIG': str(path)}, clear=True):
                with self.assertRaisesRegex(Rejected, 'incomplete Actions OIDC'):
                    refresh_kubeconfig.refresh()

    def test_initialize_uses_public_service_https_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'executor.kubeconfig'
            env = {**self.oidc, 'KUBECONFIG': str(path),
                   'KUBE_API_SERVER': 'https://kube-api.service.re8ch.com',
                   'KUBE_API_CA_PEM': self.ca}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(refresh_kubeconfig.Executor, 'actions_kube_token', return_value='token'):
                refresh_kubeconfig.initialize()
            initial = yaml.safe_load(path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            cluster = initial['clusters'][0]['cluster']
            self.assertEqual(cluster['server'], 'https://kube-api.service.re8ch.com')
            self.assertEqual(base64.b64decode(cluster['certificate-authority-data']).decode(), self.ca)
            self.assertNotIn('insecure-skip-tls-verify', cluster)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                    refresh_kubeconfig.Executor, 'actions_kube_token', return_value='renewed'):
                refresh_kubeconfig.refresh()
            renewed = yaml.safe_load(path.read_text())
            self.assertEqual(renewed['clusters'], initial['clusters'])
            self.assertEqual(renewed['contexts'], initial['contexts'])
            self.assertEqual(renewed['current-context'], initial['current-context'])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


    def test_all_static_acquisition_steps_use_existing_ca_and_fixed_endpoint(self):
        workflow = yaml.safe_load((Path(__file__).parents[2] /
                                   '.github/workflows/ceph-static-release.yml').read_text())
        steps = [step for job in workflow['jobs'].values() for step in job.get('steps', [])
                 if 'refresh_kubeconfig.py --initialize' in step.get('run', '')]
        self.assertEqual(len(steps), 3)
        for step in steps:
            self.assertEqual(step['env']['KUBE_API_CA_PEM'], '${{ secrets.KUBE_API_CA_PEM }}')
            self.assertEqual(step['env']['KUBE_API_SERVER'], 'https://kube-api.service.re8ch.com')

    def test_initialize_missing_or_invalid_ca_rejects_before_token_or_file(self):
        for ca in ('', 'not a certificate'):
            with self.subTest(ca=ca), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'executor.kubeconfig'
                env = {**self.oidc, 'KUBECONFIG': str(path), 'KUBE_API_CA_PEM': ca}
                with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                        refresh_kubeconfig.Executor, 'actions_kube_token') as acquire:
                    with self.assertRaises(Rejected):
                        refresh_kubeconfig.initialize()
                    acquire.assert_not_called()
                    self.assertFalse(path.exists())

    def test_embedded_ca_verifies_real_tls_and_hostname(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'fixture')
            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(self.cert), str(self.key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'https://localhost:{server.server_port}/'
            with self.assertRaises(urllib.error.URLError):
                urllib.request.urlopen(url, context=ssl.create_default_context(), timeout=3)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'executor.kubeconfig'
                env = {**self.oidc, 'KUBECONFIG': str(path), 'KUBE_API_CA_PEM': self.ca}
                with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
                        refresh_kubeconfig.Executor, 'actions_kube_token', return_value='fake'):
                    refresh_kubeconfig.initialize()
                cluster = yaml.safe_load(path.read_text())['clusters'][0]['cluster']
                trusted = ssl.create_default_context(cadata=base64.b64decode(
                    cluster['certificate-authority-data']).decode())
                with urllib.request.urlopen(url, context=trusted, timeout=3) as response:
                    self.assertEqual(response.read(), b'fixture')
                with self.assertRaises(urllib.error.URLError):
                    urllib.request.urlopen(f'https://127.0.0.1:{server.server_port}/',
                                           context=trusted, timeout=3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_initialize_rejects_retired_parent_and_private_endpoints(self) -> None:
        for server in ('https://kube-api.re8ch.com', 'https://10.181.22.147:6443'):
            with self.subTest(server=server), tempfile.TemporaryDirectory() as directory:
                env = {**self.oidc, 'KUBECONFIG': str(Path(directory) / 'executor.kubeconfig'),
                       'KUBE_API_SERVER': server}
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.assertRaisesRegex(Rejected, 'unexpected Kubernetes API endpoint'):
                        refresh_kubeconfig.initialize()


if __name__ == '__main__':
    unittest.main()

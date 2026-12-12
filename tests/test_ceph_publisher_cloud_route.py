from pathlib import Path
import unittest
import yaml
ROOT = Path(__file__).resolve().parents[1]


class PublisherRouteTest(unittest.TestCase):
    def test_supplier_publication_never_requires_customer_cluster_or_registry(self):
        workflow = yaml.safe_load((ROOT/'.github/workflows/ceph-shadow-compile.yml').read_text())
        job = workflow['jobs']['compile-sign-promote']
        self.assertEqual(job['runs-on'], 'ubuntu-24.04')
        self.assertEqual(job['environment'], 'release-ceph-compiler')
        body = '\n'.join(s.get('run', '') for s in job['steps'])
        self.assertIn('cosign verify', body)
        self.assertIn('promote_ceph.py', body)
        self.assertIn('reference="$source_reference"', body)
        for forbidden in ('registry.re8ch.com', 'kube-api.', 'kubectl', 'KUBE_API_CA',
                          'protected_harbor_mirror.py', 'ACTIONS_ID_TOKEN_REQUEST_TOKEN'):
            self.assertNotIn(forbidden, body)
        lock = yaml.safe_load((ROOT/'contracts/releases/ceph/chart-locks.yaml').read_text())
        for entry in lock['charts']:
            self.assertEqual(entry['mirror'], 'oci://ghcr.io/strata-silica/storage-gitops-chart/'+entry['name'])
        projections = yaml.safe_load_all((ROOT/'clusters/re8ch/components/release-compat/ceph-static-releases.yaml').read_text())
        for release in projections:
            self.assertEqual(release['spec']['bundleRepository'],
                             'oci://ghcr.io/strata-silica/storage-gitops-release/'+release['metadata']['name'])

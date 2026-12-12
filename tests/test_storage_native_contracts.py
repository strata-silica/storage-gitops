import sys
from pathlib import Path
import unittest
import yaml
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
from unified_bundle import compile_bundle

class NativeStorageContractTests(unittest.TestCase):
    def test_storage_contracts_compile_before_delivery(self):
        for name in ('main-data-storage-harbor', 'main-data-storage-cloud-disk', 'main-data-storage-toolhive-system'):
            with self.subTest(release=name):
                contract = yaml.safe_load((ROOT / 'contracts/releases/main-domain' / (name + '.yaml')).read_text())
                source = ROOT / contract['spec']['source']['path'] / 'resources.yaml'
                compile_bundle(contract, source.read_bytes())

    def test_harbor_adoption_cannot_create_prune_or_restart_customer_controllers(self):
        contract = yaml.safe_load((ROOT / 'contracts/releases/main-domain/main-data-storage-harbor.yaml').read_text())
        self.assertTrue(contract['spec']['authorization']['requireExisting'])
        self.assertFalse(contract['spec']['lifecycle']['prune'])
        self.assertEqual(contract['spec']['lifecycle']['stages'][0],{'name':'configuration','kinds':['ConfigMap']})
        source = ROOT / contract['spec']['source']['path'] / 'resources.yaml'
        for obj in yaml.safe_load_all(source.read_text()):
            self.assertEqual(obj['metadata']['namespace'], 'harbor')
            if obj['kind']=='ConfigMap':
                self.assertEqual(obj['metadata']['name'],'strata-harbor-api-cors')
                config=obj['data']['nginx.conf']
                self.assertIn('location /api/',config)
                self.assertIn('https://strata-silica.github.io',config)
                self.assertNotIn('Allow-Credentials',config)
                self.assertNotIn('Authorization:',config)
            else:
                self.assertEqual(obj['kind'],'Deployment')
                if obj['metadata']['name']=='harbor-proxy':
                    self.assertEqual(obj['spec']['replicas'],1)
                    self.assertEqual(obj['spec']['template']['spec']['volumes'],[{'name':'strata-api-cors','configMap':{'name':'strata-harbor-api-cors','items':[{'key':'nginx.conf','path':'nginx.conf'}]}}])
                else:self.assertEqual(obj['spec'], {'replicas': 1})

    def test_supplier_cannot_publish_customer_database_compatibility_contracts(self):
        from main_domain_profile import validate_contract
        for name in ('main-data-storage-ops', 'main-data-storage-pigsty-external', 'main-data-storage-cluster-bootstrap'):
            with self.subTest(release=name):
                with self.assertRaisesRegex(ValueError, 'outside the storage supplier scope'):
                    validate_contract(Path('contracts/releases/main-domain') / (name + '.yaml'))

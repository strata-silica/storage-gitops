import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'operations/customers'))
sys.path.insert(0, str(ROOT/'customers'))
import health_report  # noqa: E402
import readme_table  # noqa: E402

spec = importlib.util.spec_from_file_location('render_status', ROOT/'operations/customers/render_status.py')
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)
NOW = dt.datetime(2026, 12, 14, 12, 30, tzinfo=dt.timezone.utc)
ACCESS = ROOT/'customers/access'


def documents(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def build(overlay):
    """Minimal kustomize: resources, components and JSON6902 replace patches."""
    config = yaml.safe_load((overlay/'kustomization.yaml').read_text())
    objects = []
    for ref in config.get('resources', []) + config.get('components', []):
        target = (overlay/ref).resolve()
        if target.is_dir():
            objects += build(target)
        else:
            objects += documents(target)
    for patch in config.get('patches', []):
        matched = [o for o in objects if o['kind'] == patch['target']['kind']
                   and o['metadata']['name'] == patch['target']['name']]
        assert len(matched) == 1, patch['target']
        for op in yaml.safe_load(patch['patch']):
            assert op['op'] == 'replace'
            *parents, leaf = [int(p) if p.isdigit() else p for p in op['path'].strip('/').split('/')]
            node = matched[0]
            for key in parents:
                node = node[key]
            node[leaf] = op['value']
    return objects


class ReadmeTableTests(unittest.TestCase):
    def test_both_readmes_match_the_customer_declaration(self):
        registry = json.loads(readme_table.REGISTRY.read_text())
        invitations = readme_table.invited()
        for path in readme_table.READMES:
            text = path.read_text()
            self.assertEqual(text, readme_table.rendered(text, registry, invitations),
                             f'{path.name}: run python operations/customers/readme_table.py')

    def test_every_customer_gets_a_row_and_undeclared_components_stay_empty(self):
        registry = {'publicStatusBase': 'https://example.test/s', 'customers': [
            {'id': 'acme', 'name': 'A|cme', 'relationship': 'customer', 'products': ['rook-ceph', 'ceph-csi']},
            {'id': 'beta', 'name': 'Beta', 'relationship': 'customer', 'products': ['harbor']}]}
        rows = readme_table.table(registry, {}).splitlines()
        self.assertEqual(len(rows), 6)
        acme, beta = rows[3], rows[4]
        self.assertIn('A\\|cme', acme)
        self.assertIn('acme-rook-ceph-deployment.svg', acme)
        self.assertNotIn('acme-harbor-deployment.svg', acme)
        self.assertIn('beta-harbor-deployment.svg', beta)
        for row in (acme, beta):
            self.assertEqual(row.replace('\\|', '').count('|'), 8)
            self.assertIn('-native.svg', row)
            self.assertIn('-usage.svg', row)

    def test_qualification_labs_are_not_listed_as_customers(self):
        registry = {'publicStatusBase': 'https://example.test/s', 'customers': [
            {'id': 'lab', 'name': 'Lab', 'relationship': 'qualification-lab', 'products': ['rook-ceph']},
            {'id': 'partner', 'name': 'Partner', 'relationship': 'design-partner', 'products': ['rook-ceph']}]}
        table = readme_table.table(registry, {})
        self.assertNotIn('Lab', table)
        self.assertNotIn('Partner', table)

    def test_invited_service_without_receipt_keeps_its_cell(self):
        registry = {'publicStatusBase': 'https://example.test/s',
                    'customers': [{'id': 'acme', 'name': 'Acme', 'relationship': 'customer', 'products': ['rook-ceph']}]}
        row = readme_table.table(registry, {'acme': {'rclone-storage'}}).splitlines()[3]
        self.assertIn('acme-rclone-storage-deployment.svg', row)


class HealthReportTests(unittest.TestCase):
    def cluster(self, phase, health):
        return {'kind': 'CephCluster', 'metadata': {'name': 'secret-name', 'uid': 'u'},
                'status': {'phase': phase, 'ceph': {'health': health, 'capacity': {'bytesUsed': 1},
                           'details': {'MON_DOWN': {'message': '10.0.0.1 down'}}}}}

    def test_only_enums_and_hour_leave_memory(self):
        value = health_report.summarize(self.cluster('Ready', 'HEALTH_WARN'), 'acme', NOW)
        self.assertEqual(value['components'], {'rook-ceph': 'healthy', 'ceph': 'degraded'})
        self.assertEqual(value['observedHour'], '2026-12-14T12:00Z')
        encoded = json.dumps(value)
        for private in ('secret-name', '10.0.0.1', 'bytesUsed', 'MON_DOWN'):
            self.assertNotIn(private, encoded)

    def test_unknown_states_never_turn_green(self):
        value = health_report.summarize(self.cluster('Weird', None), 'acme', NOW)
        self.assertEqual(set(value['components'].values()), {'unknown'})
        self.assertEqual(health_report.summarize(self.cluster('Error', 'HEALTH_ERR'), 'acme', NOW)
                         ['components'], {'rook-ceph': 'unhealthy', 'ceph': 'unhealthy'})

    def test_extra_fields_and_foreign_objects_are_rejected(self):
        value = health_report.summarize(self.cluster('Ready', 'HEALTH_OK'), 'acme', NOW)
        with self.assertRaises(ValueError):
            health_report.validate({**value, 'nodes': 3})
        with self.assertRaises(ValueError):
            health_report.validate({**value, 'components': {'harbor-db': 'healthy'}})
        with self.assertRaises(ValueError):
            health_report.summarize({'kind': 'ConfigMap'}, 'acme', NOW)


class ComponentBadgeTests(unittest.TestCase):
    def test_states(self):
        fresh = {'components': {'ceph': 'healthy'}, 'observedHour': '2026-12-14T12:00Z'}
        old = {'components': {'ceph': 'healthy'}, 'observedHour': '2026-12-12T00:00Z'}
        self.assertEqual(status.component_endpoint('Acme', 'ceph', fresh, NOW, 24)['color'], 'brightgreen')
        self.assertEqual(status.component_endpoint('Acme', 'ceph', old, NOW, 24)['message'], 'stale')
        self.assertEqual(status.component_endpoint('Acme', 'ceph', None, NOW, 24)['message'],
                         'no component report')
        self.assertEqual(status.component_endpoint('Acme', 'harbor', fresh, NOW, 24)['message'],
                         'no component report')

    def test_every_readme_badge_exists_without_any_credentials(self):
        registry = json.loads(readme_table.REGISTRY.read_text())
        invitations = readme_table.invited()
        original = status.latest
        status.latest = lambda customer, token: (None, [])
        try:
            with tempfile.TemporaryDirectory() as temp:
                out = Path(temp)
                status.render(registry, out, None, NOW)
                for customer in registry['customers']:
                    for _, component, _ in readme_table.COMPONENTS:
                        badge = out/f"{customer['id']}-{component}-deployment.svg"
                        self.assertEqual(badge.exists(),
                                         component in readme_table.enabled(customer, invitations), badge.name)
                    for kind in ('native', 'usage'):
                        self.assertTrue((out/f"{customer['id']}-{kind}.svg").exists())
        finally:
            status.latest = original


class HealthMergeTests(unittest.TestCase):
    def test_fresh_customer_health_refreshes_receipt_badge_without_new_date(self):
        registry = json.loads(readme_table.REGISTRY.read_text())
        health = {'apiVersion': health_report.API_VERSION, 'customer': 're8ch',
                  'components': {'rook-ceph': 'healthy', 'ceph': 'unhealthy'},
                  'observedHour': '2026-12-14T12:00Z'}
        originals = status.latest, status.latest_report
        status.latest = lambda customer, token: (None, [])
        status.latest_report = lambda customer, token, member='report.json': (
            (health, 'https://example.test') if member == 'health.json' and customer['id'] == 're8ch' else None)
        try:
            with tempfile.TemporaryDirectory() as temp:
                out = Path(temp)
                status.render(registry, out, None, NOW)
                ceph = json.loads((out/'re8ch-ceph-deployment.json').read_text())
                rook = json.loads((out/'re8ch-rook-ceph-deployment.json').read_text())
                native = json.loads((out/'re8ch-native.json').read_text())
        finally:
            status.latest, status.latest_report = originals
        self.assertIn('health unhealthy', ceph['message'])
        self.assertEqual(ceph['color'], 'red')
        self.assertIn('deployed 2026-12-12', ceph['message'])
        self.assertIn('health healthy', rook['message'])
        self.assertEqual(native['message'], 'reporting off')

    def test_receipt_date_requires_both_ceph_halves(self):
        applied = {'execution': 'applied', 'date': '2026-12-12'}
        self.assertIsNone(status.receipt_date({'ceph-csi-drivers': applied}, 'ceph'))
        self.assertEqual(status.receipt_date({'ceph-csi-drivers': applied,
                                              'rook-ceph-cluster': {**applied, 'date': '2026-12-10'}}, 'ceph'),
                         '2026-12-10')


class AccessTemplateTests(unittest.TestCase):
    def rules(self, objects):
        return [(o, r) for o in objects if o['kind'] in {'Role', 'ClusterRole'} for r in o['rules']]

    def test_grants_are_read_only_and_name_scoped(self):
        objects = build(ACCESS/'overlays/example')
        for role, rule in self.rules(objects):
            self.assertLessEqual(set(rule['verbs']), {'get', 'list'})
            if 'list' in rule['verbs']:
                self.assertEqual(rule['resources'], ['nodes'])
            if role['kind'] == 'Role':
                self.assertEqual(rule['verbs'], ['get'])
                self.assertTrue(rule['resourceNames'])
            self.assertNotIn('secrets', rule.get('resources', []))
        self.assertNotIn('OVERLAY-SETS', json.dumps(objects))

    def test_every_binding_targets_the_single_reporting_identity(self):
        objects = build(ACCESS/'overlays/example')
        subjects = {s['name'] for o in objects if o['kind'].endswith('Binding') for s in o['subjects']}
        self.assertEqual(len(subjects), 1)

    def test_every_customer_overlay_resolves(self):
        for overlay in (ACCESS/'overlays').iterdir():
            self.assertNotIn('OVERLAY-SETS', json.dumps(build(overlay)), overlay.name)

    def test_health_only_overlay_grants_one_cephcluster_and_nothing_else(self):
        objects = build(ACCESS/'overlays/re8ch')
        rules = self.rules(objects)
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0][1], {'apiGroups': ['ceph.rook.io'], 'resources': ['cephclusters'],
                                       'resourceNames': ['rook-ceph'], 'verbs': ['get']})
        self.assertFalse([o for o in objects if o['kind'].startswith('Cluster')])


if __name__ == '__main__':
    unittest.main()

import json
import subprocess
import sys
import unittest

from scripts.storage_migration import migration
from tests.test_storage_inventory import snapshot


def request():
    rows = snapshot()
    for name, kind, parents in [('cold', 'disk', []), ('array', 'raid', ['cold']),
                                ('part', 'partition', ['array']), ('dest', 'filesystem', ['part'])]:
        row = dict(rows[1], id=name, kind=kind, parents=parents, availableBytes=100)
        if kind == 'disk':
            row['medium'] = 'hdd'
        rows.append(row)
    return dict(records=rows, source='cache', target='dest', reserveBytes=10,
                rateBytesPerSecond=8, dryRun=True)


class MigrationTest(unittest.TestCase):
    def test_boundary_and_cli(self):
        req = request()
        plan = migration(req)
        self.assertEqual((plan['reserveBytes'], plan['minimumSeconds']), (25, 10))
        self.assertFalse(plan['verified'])
        output = subprocess.check_output([sys.executable, 'scripts/storage_migration.py'],
                                         input=json.dumps(req), text=True)
        self.assertEqual(json.loads(output), plan)

    def test_policy(self):
        for change in [dict(source='database'), dict(target='root'), dict(rateBytesPerSecond=True),
                       dict(rateBytesPerSecond=0), dict(reserveBytes=26), dict(execute=True),
                       dict(dryRun=False), dict(result={})]:
            with self.assertRaises(ValueError):
                migration({**request(), **change})

    def test_backing(self):
        for i, change in [(-4, dict(medium='ssd')), (-3, dict(parents=['disk', 'cold'])),
                          (-1, dict(owner='other')), (-1, dict(availableBytes=None))]:
            req = request()
            req['records'][i].update(change)
            with self.assertRaises(ValueError):
                migration(req)

    def test_receipt(self):
        receipt = dict(source='cache', target='dest', copiedBytes=75, elapsedSeconds=10,
                       availableBytes=25, sourceSha256='a'*64, targetSha256='a'*64)
        req = dict(request(), dryRun=False, result=receipt)
        self.assertTrue(migration(req)['verified'])
        for change in [dict(target='other'), dict(copiedBytes=74), dict(elapsedSeconds=9),
                       dict(availableBytes=24), dict(availableBytes=100), dict(targetSha256='b'*64)]:
            with self.assertRaises(ValueError):
                migration(dict(req, result={**receipt, **change}))

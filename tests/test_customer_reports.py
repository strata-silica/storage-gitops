import copy
import importlib.util
import json
from pathlib import Path
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('runtime_report', ROOT/'customers/runtime_report.py')
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def record():
    declaration = {'apiVersion': 'storage.gitops.pillars.dev/runtime-report/v1',
                   'storageVersion': '0.1.0-candidate.1+0123456789ab',
                   'outcome': 'applied', 'verification': 'not_inferred',
                   'observedHour': '2026-12-05T23:00Z'}
    return {'metadata': {'uid': 'expected-record', 'private': 'never-publish'},
            'data': {'accepted-state.json': json.dumps({'acceptedDigest': 'sha256:accepted'}),
                     'runtime-report.json': json.dumps(declaration),
                     'last-receipt.json': json.dumps({'operationId': 'op-1', 'result': {
                         'operationId': 'op-1', 'outcome': 'applied',
                         'approvedDigest': 'sha256:accepted', 'finishedAt': '2026-12-05T23:45:51+00:00'}})}}


class CustomerReportTests(unittest.TestCase):
    def test_ssh_reports_cannot_mix_customer_or_installed_version(self):
        sys.path.insert(0, str(ROOT/'customers'))
        import ssh_report
        native = report.summarize(record(), 'customer-a', 'expected-record')
        # Validation fails before transport/output if either side is untrusted.
        with self.assertRaises(ValueError):
            ssh_report.validate({'runtime': native, 'usage': {}, 'access': 'shell-available'}, 'customer-a')
        with self.assertRaises(ValueError):
            ssh_report.validate({'runtime': native, 'usage': {}, 'access': 'read-only-denials-verified',
                                 'rawRecord': record()}, 'customer-a')

    def test_exact_record_summary_keeps_delivery_hour_and_omits_private_fields(self):
        public = report.summarize(record(), 'customer-a', 'expected-record')
        self.assertEqual(public['observedHour'], '2026-12-05T23:00Z')
        self.assertEqual(public['verification'], 'not_inferred')
        self.assertNotIn('private', json.dumps(public))
        self.assertNotIn('expected-record', json.dumps(public))

    def test_wrong_record_and_unaccepted_or_failed_delivery_cannot_report_success(self):
        for mutate in [lambda r: r['metadata'].update(uid='replacement-record'),
                       lambda r: r['data'].update(**{'accepted-state.json': '{}'}),
                       lambda r: r['data'].update(**{'last-receipt.json': '{}'})]:
            r = record()
            mutate(r)
            with self.assertRaises(ValueError):
                report.summarize(r, 'customer-a', 'expected-record')

    def test_collector_cannot_refresh_native_success_or_publish_extra_fields(self):
        for changes in [{'observedHour': '2026-12-06T00:00Z'}, {'namespace': 'private'},
                        {'verification': 'healthy'}]:
            r = record()
            declaration = json.loads(r['data']['runtime-report.json'])
            declaration.update(changes)
            r['data']['runtime-report.json'] = json.dumps(declaration)
            with self.assertRaises(ValueError):
                report.summarize(r, 'customer-a', 'expected-record')


if __name__ == '__main__':
    unittest.main()

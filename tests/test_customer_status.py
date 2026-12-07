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

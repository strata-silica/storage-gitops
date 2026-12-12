from pathlib import Path
import unittest
import yaml


class StatusTest(unittest.TestCase):
    def test_schedule_cannot_request_delivery(self):
        root = Path(__file__).resolve().parents[1] / ".github/workflows"
        status = (root / "customer-status.yml").read_text()
        self.assertIn("execute=false", status)
        self.assertNotIn("execute=true", status)
        self.assertNotIn("id-token:", status)
        for name, flag, writers in [
            ("storage", "!inputs.status_only", ("validate", "compile-sign")),
            (
                "ceph",
                "inputs.action != 'observe'",
                ("infra", "accept", "retire-osd-memory-ownership"),
            ),
        ]:
            jobs = yaml.safe_load((root / (name + "-static-release.yml")).read_text())[
                "jobs"
            ]
            for writer in writers:
                self.assertIn(flag, jobs[writer]["if"])
            self.assertIn("!inputs.execute", jobs["observe"]["if"])
            self.assertNotIn("shared_writer", str(jobs["observe"]))
            self.assertIn("operations/customers/status.py", str(jobs["observe"]))

    def test_warning_survives_unavailable_smoke(self):
        import sys
        from unittest.mock import patch

        sys.path.insert(
            0, str(Path(__file__).resolve().parents[1] / "operations/customers")
        )
        import status

        for native, expected in [
            ("HEALTH_OK", "unknown"),
            ("HEALTH_WARN", "degraded"),
            ("HEALTH_ERR", "degraded"),
        ]:
            report = {"readiness": {"rook-ceph-cluster": "unknown"}}
            with patch(
                "ceph_health.command",
                return_value={
                    "status": {
                        "ceph": {
                            "health": native,
                            "details": {"POOL_NO_REDUNDANCY": {}, "private text": {}},
                        }
                    }
                },
            ):
                status.native_ceph(report)
            self.assertEqual(report["ceph"]["alerts"], ["POOL_NO_REDUNDANCY"])
            self.assertEqual(report["ceph"]["readinessIncludingSmoke"], "unknown")
            self.assertEqual(report["readiness"]["rook-ceph-cluster"], expected)

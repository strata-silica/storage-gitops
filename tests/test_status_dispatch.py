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

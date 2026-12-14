import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
from harbor_operator_check import customer_readiness


class Readiness(unittest.TestCase):
    def test_private_and_scoped(self):
        def robot(namespace, actions, expires=-1):
            return dict(level="project", expires_at=expires, permissions=[
                dict(namespace=namespace, access=[
                    dict(resource="repository", action=a) for a in actions])])

        rows = [robot("other", ["pull", "push"]), robot("re8ch", ["pull", "push"], 1),
                robot("re8ch", ["pull"])]
        data = {"projects/re8ch": dict(name="re8ch", project_id=7, metadata=dict(public="false")),
                "robots?q=level%3Dproject%2Cproject_id%3D7&page=1&page_size=100": rows,
                "projects/re8ch/logs?page=1&page_size=100": []}
        result = customer_readiness(data.__getitem__)
        self.assertTrue(result["pullOnly"])
        self.assertFalse(result["buildPush"])
        data["projects/re8ch"]["metadata"]["public"] = "true"
        with self.assertRaises(RuntimeError):
            customer_readiness(data.__getitem__)

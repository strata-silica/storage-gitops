import sys
import unittest
from unittest.mock import Mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import hotcheck


class HotCheck(unittest.TestCase):
    def setUp(self):
        self.a = Mock()
        self.a.absent.side_effect = [True, True]
        self.a.read.side_effect = [1, 2]

    def check(self):
        return hotcheck.exercise(self.a, "unique")

    def test_ok(self):
        result = self.check()
        self.assertTrue(result["passed"])
        self.assertEqual(
            result["steps"],
            [
                "preflight",
                "create",
                "read",
                "update",
                "read_updated",
                "delete",
                "verify_absent",
            ],
        )

    def test_existing(self):
        self.a.absent.side_effect = [False]
        self.assertFalse(self.check()["passed"])
        self.a.create.assert_not_called()
        self.a.delete.assert_not_called()

    def test_unknown(self):
        self.a.create.side_effect = TimeoutError("private")
        result = self.check()
        self.assertEqual(result["cleanup"], "unknown")
        self.a.delete.assert_not_called()
        self.assertNotIn("private", str(result))

    def test_stale(self):
        self.a.read.side_effect = [1, 1]
        result = self.check()
        self.assertFalse(result["passed"])
        self.assertEqual(result["cleanup"], "verified")
        self.a.delete.assert_called_once()

    def test_residue(self):
        self.a.absent.side_effect = [True, False]
        result = self.check()
        self.assertFalse(result["passed"])
        self.assertEqual(result["stage"], "verify_absent")


class ArtifactGuard(unittest.TestCase):
    def test_foreign_tag_blocks_delete(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import json

        with patch.dict(
            "os.environ", HARBOR_ROBOT_USER="test", HARBOR_ROBOT_PASSWORD="fixture"
        ):
            a = hotcheck.Artifact(
                SimpleNamespace(
                    harbor_url="https://example.org", project="test", project_id=None
                ),
                "owned",
            )
        a.digests = ["sha256:" + "a" * 64]
        a.api = Mock(
            return_value=(
                200,
                {},
                json.dumps(dict(digest=a.digests[0], tags=[dict(name="foreign")])),
            )
        )
        with self.assertRaises(RuntimeError):
            a.delete()
        self.assertEqual(a.api.call_count, 1)

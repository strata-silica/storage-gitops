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

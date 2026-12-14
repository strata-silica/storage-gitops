import argparse
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import harbor_api as api


class TestHarborApi(unittest.TestCase):
    def args(self, method, path=None, **kw):
        return argparse.Namespace(
            **dict(
                dict(
                    method=method,
                    path=path,
                    context=None,
                    allow_http=False,
                    param=[],
                    query=[],
                    body_file=None,
                    confirm=False,
                    url="https://registry.example.org",
                ),
                **kw,
            )
        )

    def test_schema_and_operation_coverage(self):
        schema = api.resolve(self.args("openapi"))
        self.assertEqual(schema["host"], "registry.example.org")
        self.assertEqual(schema["schemes"], ["https"])
        ops = api.resolve(self.args("operations"))
        self.assertEqual(len(ops), 203)
        for op in ops:
            desc = api.resolve(self.args("describe", op["id"]))
            self.assertEqual(desc["method"], op["method"])
            self.assertTrue(all("in" in p for p in desc["parameters"]))

    def test_paths_and_query(self):
        args = self.args("call", "listProjects", query=["page=2", "q=name=a&b"])
        api.resolve(args)
        self.assertEqual(args.path, "/projects?page=2&q=name%3Da%26b")
        args = self.args(
            "call",
            "getRepository",
            param=["project_name=demo", "repository_name=svc/api"],
        )
        api.resolve(args)
        self.assertIn("svc%252Fapi", args.path)

    def test_confirm_delete(self):
        args = self.args("call", "DeleteRobot", param=["robot_id=3"], confirm=True)
        api.resolve(args)
        self.assertEqual((args.method, args.path), ("DELETE", "/robots/3"))

    def test_rejections(self):
        for args in [
            self.args("openapi", url="http://example.org"),
            self.args("openapi", url="https://user@example.org"),
            self.args("call", "DeleteRobot", param=["robot_id=3"]),
            self.args("call", "CreateRobot", confirm=True),
            self.args("call", "RefreshSec", confirm=True),
            self.args("call", "getHealth", query=["bad=1"]),
            self.args("call", "GetRobotByID", param=["robot_id=../test"]),
            self.args("call", "GetRobotByID", param=["robot_id=%2f"]),
            self.args("call", "GetRobotByID", param=["robot_id=1", "robot_id=2"]),
        ]:
            with self.assertRaises(ValueError):
                api.resolve(args)

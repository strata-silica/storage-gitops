import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/interfaces"))
import harbor_access as h


class Access(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve()
        origin = "https://registry.example.org"
        sink = dict(
            registry=origin, project="demo", plan="pull", directory=str(self.path)
        )
        env = patch.dict(
            os.environ,
            STORAGE_HARBOR_URL=origin,
            STORAGE_HARBOR_USER="fixture",
            STORAGE_HARBOR_PASSWORD="fixture",
            STORAGE_HARBOR_SINKS=json.dumps({"runtime": sink}),
        )
        env.start()
        self.addCleanup(env.stop)
        self.args = dict(
            project="demo", name="client", days=2, sink="runtime", plan="pull"
        )

    @patch.object(h, "exchange")
    def test_delivery_is_private_and_not_replayed(self, request):
        request.side_effect = [
            (200, {}, b'{"name":"demo","metadata":{"public":"false"}}'),
            (201, {}, b'{"id":7,"name":"robot","secret":"fixture-only"}'),
        ]
        status, result = h.request("robot create", self.args)
        self.assertEqual(status, 200)
        self.assertNotIn("fixture-only", json.dumps(result))
        self.assertEqual((self.path / "config.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("push", request.call_args.args[3].decode())
        self.assertEqual(h.request("robot create", self.args)[0], 409)
        self.assertEqual(request.call_count, 2)

    @patch.object(h, "exchange")
    def test_reject_mismatched_target_before_mutation(self, request):
        for fields in (
            {"plan": "build-push"},
            {"days": 0},
            {"sink": "../x"},
            {"project": "other"},
            {"password": "bad"},
            {"days": True},
            {"url": "http://other"},
        ):
            self.assertEqual(h.request("robot create", {**self.args, **fields})[0], 400)
        self.assertEqual(
            h.request("member revoke", dict(project="demo", id=2, confirm=False))[0],
            400,
        )
        request.assert_not_called()

    @patch.object(h, "exchange")
    def test_foreign_robot_rejected(self, request):
        request.return_value = (
            200,
            {},
            b'{"level":"project","permissions":[{"kind":"project","namespace":"other"}]}',
        )
        self.assertEqual(
            h.request("robot revoke", dict(project="demo", id=7, confirm=True))[0], 400
        )
        self.assertEqual(request.call_count, 1)

    @patch.object(h, "exchange")
    def test_member_grant(self, request):
        request.return_value = (201, {}, b"")
        self.assertEqual(
            h.request("member grant", dict(project="demo", user=5, role="developer"))[
                0
            ],
            200,
        )
        self.assertEqual(
            json.loads(request.call_args.args[3]),
            dict(role_id=2, member_user=dict(user_id=5)),
        )

    def test_operation_coverage(self):
        spec = json.loads((ROOT / "api/console/openapi.json").read_bytes())
        for op, args in h.OPS.items():
            path = h.PREFIX + op.replace(" ", "/")
            body = spec["paths"][path]["post"]["requestBody"]["content"][
                "application/json"
            ]["schema"]
            self.assertEqual(set(args.split()), set(body["properties"]))
            self.assertFalse(body["additionalProperties"])

    def test_cleanup_preview_apply_and_drift(self):
        import io
        import hashlib
        from contextlib import redirect_stdout

        origin = "https://registry.example.org"
        plan = dict(
            registry=origin, project="demo", owner="owner", protected=[1], disabled=[2]
        )

        def run(plan, mode):
            raw = json.dumps(plan).encode()
            args = ["robot", "cleanup"]
            if mode:
                args += ["--apply-sha256", hashlib.sha256(raw).hexdigest()]
            out = io.StringIO()
            with (
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))),
                redirect_stdout(out),
            ):
                code = h.main(args)
            return code, json.loads(out.getvalue())

        project = dict(name="demo", metadata=dict(public=False))
        active = dict(
            id=1,
            description="owner",
            disable=False,
            level="project",
            permissions=[dict(kind="project", namespace="demo")],
        )
        old = dict(active, id=2, disable=True)
        with patch.object(h, "operator_client") as client:
            call = client.return_value = (origin, unittest.mock.Mock())
            api = call[1]
            api.side_effect = [project, active, old]
            self.assertEqual(run(plan, False)[1]["eligible"], 1)
            self.assertTrue(all(c.args[0] == "GET" for c in api.call_args_list))
            for drift in (
                dict(old, disable=False),
                dict(old, description="foreign"),
                dict(old, id=3),
                dict(old, permissions=[]),
            ):
                api.side_effect = [project, active, old, drift]
                self.assertEqual(run(plan, True)[0], 1)
            self.assertEqual(run(dict(plan, disabled=[1]), True)[0], 1)
            self.assertTrue(all(c.args[0] == "GET" for c in api.call_args_list))
            api.side_effect = [
                project,
                active,
                old,
                old,
                {},
                h.InterfaceError(404, "gone"),
            ]
            self.assertEqual(run(plan, True)[1]["deleted"], 1)
            self.assertEqual(api.call_args_list[-2].args, ("DELETE", "robots/2"))
            api.side_effect = [project, active, h.InterfaceError(404, "gone")]
            self.assertEqual(run(plan, True)[1]["absent"], 1)

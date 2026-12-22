import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call as invoked, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/interfaces"))
import harbor_access as h  # noqa: E402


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
            (
                200,
                {},
                json.dumps(
                    dict(
                        id=7,
                        name="robot",
                        level="project",
                        disable=False,
                        permissions=[
                            dict(
                                kind="project",
                                namespace="demo",
                                access=h.scopes("pull"),
                            )
                        ],
                    )
                ).encode(),
            ),
            (200, {}, b"[]"),
        ]
        status, result = h.request("robot create", self.args)
        self.assertEqual(status, 200)
        self.assertNotIn("fixture-only", json.dumps(result))
        self.assertEqual((self.path / "config.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("push", request.call_args_list[1].args[3].decode())
        self.assertNotEqual(
            request.call_args.args[4], request.call_args_list[0].args[4]
        )
        self.assertEqual(h.request("robot create", self.args)[0], 409)
        self.assertEqual(request.call_count, 4)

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
        request.side_effect = [
            (201, {}, b""),
            (200, {}, b'[{"entity_type":"u","entity_id":5,"role_id":2}]'),
        ]
        self.assertEqual(
            h.request("member grant", dict(project="demo", user=5, role="developer"))[
                0
            ],
            200,
        )
        self.assertEqual(
            json.loads(request.call_args_list[0].args[3]),
            dict(role_id=2, member_user=dict(user_id=5)),
        )

    @patch.object(h, "exchange")
    def test_oidc_does_not_create_a_local_password(self, request):
        request.return_value = (200, {}, b'{"auth_mode":"oidc_auth"}')
        with patch.dict(os.environ, STORAGE_HARBOR_URL=h.REGISTRY):
            code, data = h.request(
                "account create",
                dict(name="bob", email="bob@example.org", sink="runtime"),
            )
        self.assertEqual(code, 409)
        self.assertEqual(data["password"], h.HUB)
        request.assert_called_once_with(
            h.REGISTRY, "/api/v2.0/systeminfo", "GET", None, {}
        )

    @patch.object(h, "exchange")
    def test_personal_never_uses_provider(self, request):
        with patch.dict(
            os.environ,
            STORAGE_HARBOR_URL=h.REGISTRY,
            STORAGE_HARBOR_CALLER="personal",
            HARBOR_PERSONAL_USER="bob",
            HARBOR_CLI_SECRET="",
        ):
            self.assertEqual(h.request("project list", {})[0], 503)
            request.assert_not_called()
            os.environ["HARBOR_CLI_SECRET"] = "test"
            request.return_value = (
                200,
                {},
                b'{"username":"bob","user_id":5,"sysadmin_flag":true}',
            )
            self.assertEqual(h.request("project create", {"project": "demo"})[0], 403)
            self.assertEqual(request.call_count, 1)
            request.side_effect = [
                (200, {}, b'{"username":"bob","user_id":5,"sysadmin_flag":false}'),
                (201, {}, b""),
                (200, {}, b'{"name":"demo","metadata":{"public":"false"}}'),
            ]
            self.assertTrue(
                h.request("project create", {"project": "demo"})[1]["private"]
            )

    @patch.object(h, "exchange")
    def test_no_success_on_missing_membership(self, request):
        request.side_effect = [(201, {}, b""), (200, {}, b"[]")]
        self.assertEqual(
            h.request("member grant", dict(project="demo", user=5, role="developer"))[
                0
            ],
            502,
        )
        self.assertEqual(request.call_count, 2)

    def test_metadata_grants_are_not_delete_permissions(self):
        access = {(a["resource"], a["action"]) for a in h.scopes("build-push")}
        self.assertIn(("artifact", "list"), access)
        self.assertNotIn(("artifact", "delete"), access)
        self.assertTrue(all(a["action"] in ("pull", "list") for a in h.scopes("pull")))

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
            call = client.return_value = (origin, Mock())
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


class ProviderProject(unittest.TestCase):
    binding = "d8f66e3b-343f-435d-a02c-f632b4b00435"
    project = "binding-" + binding.replace("-", "")
    args = dict(binding=binding, repository="demo-image")
    user = dict(user_id=7, sysadmin_flag=True)
    private = dict(name=project, owner_id=7, metadata={"public": "false"})

    def test_ensure(self):
        self.assertNotIn("project ensure", h.OPS)
        for create in [[], [None], [h.InterfaceError(409, "race")]]:
            with (
                self.subTest(create=create),
                patch.object(h, "operator_client") as client,
            ):
                call = Mock()
                client.return_value = ("https://registry.example.org", call)
                steps = [h.InterfaceError(404, "missing"), *create] if create else []
                call.side_effect = [self.user, *steps, self.private]
                self.assertEqual(
                    h.request("project ensure", self.args),
                    (
                        200,
                        {
                            "project": self.project,
                            "repository": "demo-image",
                            "private": True,
                        },
                    ),
                )
                expected = [invoked("GET", "users/current")]
                read = invoked("GET", "projects/" + self.project)
                if create:
                    expected += [
                        read,
                        invoked(
                            "POST",
                            "projects",
                            {
                                "project_name": self.project,
                                "metadata": {"public": "false"},
                            },
                        ),
                    ]
                self.assertEqual(call.call_args_list, expected + [read])

    @patch.object(h, "operator_client")
    def test_reject_mismatch(self, client):
        call = Mock()
        client.return_value = ("https://registry.example.org", call)
        for change in (
            dict(owner_id=8),
            dict(metadata={}),
            dict(metadata={"public": True}),
            dict(name="other"),
            dict(registry_id=1),
            dict(deleted=True),
        ):
            call.side_effect = [self.user, dict(self.private, **change)]
            self.assertEqual(h.request("project ensure", self.args)[0], 409)
        call.side_effect = [dict(self.user, sysadmin_flag=False)]
        self.assertEqual(h.request("project ensure", self.args)[0], 403)
        call.side_effect = [self.user, h.InterfaceError(401, "unauthorized")]
        self.assertEqual(h.request("project ensure", self.args)[0], 401)

    @patch.object(h, "operator_client")
    def test_invalid_target(self, client):
        for change in (
            dict(binding="re8ch"),
            dict(repository="../other"),
            dict(repository="a/b"),
        ):
            self.assertEqual(
                h.request("project ensure", dict(self.args, **change))[0], 400
            )
        client.assert_not_called()

class ProjectRobotQuery(unittest.TestCase):
    def test_harbor_project_keywords_are_case_sensitive(self):
        api = Mock(side_effect=[dict(name="example", project_id=31), []])
        with patch.object(h, "operator_client", return_value=("https://registry.example.org", api)):
            h.execute("robot list", dict(project="example", page=1))
        api.assert_called_with("GET", "robots?q=Level%3Dproject%2CProjectID%3D31&page=1&page_size=100")


class RobotTools(unittest.TestCase):
    def test_explicit_project_tools_only(self):
        def permissions(plan):
            return {(x["resource"], x["action"]) for x in h.scopes(plan)}
        extra = {("sbom", "create"), ("sbom", "read"), ("tag", "create"),
                 ("tag", "list"), ("tag", "delete"), ("log", "list")}
        self.assertFalse(extra & permissions("build-push"))
        self.assertEqual(permissions("build-tools"), permissions("build-push") | extra)
        self.assertNotIn(("artifact", "delete"), permissions("build-tools"))

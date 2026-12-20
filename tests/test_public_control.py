from http.client import HTTPConnection
import json
from pathlib import Path
from threading import Thread
from unittest import TestCase, mock
from uuid import uuid4
from operations.public_control import server as s

ROOT = Path(__file__).resolve().parents[1]


class Public(TestCase):
    def test_every_method_is_protected(self):
        spec, routes = s.contract(
            *[
                json.loads((ROOT / f"api/{k}/openapi.json").read_text())
                for k in ("console", "app")
            ]
        )
        self.assertEqual(len(routes), 61)
        self.assertNotIn("/v1/tasks", spec["paths"])
        self.assertNotIn("/v1/tasks/{id}", spec["paths"])
        self.assertNotIn("TaskReceipt", spec["components"]["schemas"])
        with s.Server(("127.0.0.1", 0), s.Handler) as srv:
            srv.routes = routes
            srv.doc = spec
            thread = Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                for path, methods in spec["paths"].items():
                    for method, op in methods.items():
                        self.assertNotIn("security", op)
                        client = HTTPConnection(*srv.server_address, timeout=3)
                        client.request(
                            method.upper(),
                            path.replace("{id}", "id").replace("{run_id}", "123"),
                        )
                        self.assertEqual(client.getresponse().status, 401, path)
                        client.close()
            finally:
                srv.shutdown()
                thread.join()

    @mock.patch.object(s, "ORG", "test")
    @mock.patch.object(s, "read")
    def test_authority(self, read):
        user = str(uuid4())
        bearer = "Bearer " + "x" * 20

        def context(org="test", role="admin", subject=user):
            read.side_effect = [
                {"identity": {"subject": user}},
                {
                    "activeTenantRef": org,
                    "userId": subject,
                    "memberships": [
                        {"tenantRef": org, "status": "active", "role": role}
                    ],
                },
                {"status": "healthy"},
            ]

        for args in [
            {"role": "member"},
            {"org": "admin"},
            {"org": "other"},
            {"subject": str(uuid4())},
        ]:
            context(**args)
            self.assertEqual(s.control("getOperatorCapabilities", bearer)[0], 403)
        for op, status in [
            ("harborAccessRobotRotate", 403),
            ("storage_volume_create", 503),
            ("getOperatorCapabilities", 200),
            ("storage_registry_health", 200),
        ]:
            context()
            self.assertEqual(s.control(op, bearer)[0], status)
        self.assertEqual(
            read.call_args.args, ("registry.re8ch.com", "/api/v2.0/health")
        )
        read.side_effect = PermissionError()
        self.assertEqual(s.control("getOperatorCapabilities", bearer)[0], 401)

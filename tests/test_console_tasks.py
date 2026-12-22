import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/interfaces"))
import console
import console_tasks as tasks

OP = "storage_volume_create"
PARAMS = {"pool": "demo", "name": "private-data", "size": "2Gi"}
KEY = "test-key-390"


class Tasks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bridge = Mock()
        self.slots = threading.BoundedSemaphore(1)
        self.store = tasks.TaskStore(self.bridge, self.root, self.slots)

    def wait(self):
        self.assertTrue(self.slots.acquire(timeout=3))
        self.slots.release()

    def test_preview_freezes_prices_and_keeps_private_inventory_out(self):
        from tests.test_storage_migration import request
        op = "storage_migration_review"
        prices = {op: {"success": 7}}
        store = tasks.TaskStore(self.bridge, self.root, self.slots, prices)
        body = request()
        code, task = store.submit(op, body, KEY)
        self.assertEqual(code, 202)
        self.wait()
        prices[op]["success"] = 2
        code, result = store.submit(op, body, KEY)
        self.assertEqual(code, 200)
        self.assertEqual(result["quote"]["rules"]["success"], 7)
        self.assertEqual(result["state"], "preview")
        self.assertEqual(result["migration"]["copyBytes"], 75)
        self.assertNotIn("records", json.dumps(result))
        self.assertEqual(store.submit(op, dict(body, reserveBytes=88), KEY)[0], 409)
        self.bridge.native.assert_not_called()
        self.bridge.command.assert_not_called()

    def test_duplicate_clients_conflict_capacity_and_recovery(self):
        entered, release = threading.Event(), threading.Event()

        def native(*args):
            entered.set()
            release.wait(3)
            return 202, {}, b'{"secret":"sensitive"}'

        self.bridge.native.side_effect = native
        other = tasks.TaskStore(self.bridge, self.root, self.slots)
        try:
            code, task = self.store.submit(OP, PARAMS, KEY)
            self.assertEqual(code, 202)
            self.assertTrue(entered.wait(2))
            self.assertEqual(
                other.submit(OP, dict(reversed(list(PARAMS.items()))), KEY)[1]["state"],
                "running",
            )
            self.assertEqual(other.submit(OP, dict(PARAMS, name="other"), KEY)[0], 409)
            self.assertEqual(other.submit(OP, PARAMS, KEY + "-more")[0], 429)
        finally:
            release.set()
        self.wait()
        code, final = other.submit(OP, PARAMS, KEY)
        self.assertEqual(
            (code, final["state"], final["nativeStatus"]), (200, "submitted", 202)
        )
        self.assertNotIn("requestSHA256", final)
        path = self.root / (task["id"] + ".json")
        raw = path.read_text()
        for private in (KEY, "private-data", "sensitive"):
            self.assertNotIn(private, raw)
        path.write_text(raw.replace("submitted", "running"))
        self.assertEqual(other.submit(OP, PARAMS, KEY)[1]["state"], "unknown")
        self.bridge.native.assert_called_once()

    def test_receipt_path_requires_exact_lowercase_digest(self):
        for value in ("../report", "a" * 63, "A" * 64, "a " * 32, "/" + "a" * 63):
            with self.assertRaises(ValueError):
                self.store.status(value)
        self.assertEqual(self.store.status("0" * 64)[0], 404)

    def test_transfer_and_failure_states(self):
        _, task = self.store.submit(
            "storage_transfer_backup", {"source": "a:dir", "destination": "b:dir"}, KEY
        )
        self.wait()
        self.assertEqual(self.store.status(task["id"])[1]["state"], "verified")
        self.assertEqual(
            [c.args[0]["command"] for c in self.bridge.command.call_args_list],
            ["copy", "check"],
        )
        for status, expected in [(403, "failed"), (503, "unknown"), (None, "unknown")]:
            self.bridge.native.side_effect = (
                TimeoutError("private") if status is None else None
            )
            self.bridge.native.return_value = status, {}, b""
            _, task = self.store.submit(OP, PARAMS, KEY + str(status))
            self.wait()
            self.assertEqual(self.store.status(task["id"])[1]["state"], expected)

    def test_session_contract_and_rejection_before_execution(self):
        server = console.ThreadingHTTPServer(
            ("127.0.0.1", 0), console.handler(self.bridge, "session", self.root)
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        origin = "http://127.0.0.1:" + str(server.server_port)
        headers = {
            "Content-Type": "application/json",
            "Cookie": "storage_session_" + str(server.server_port) + "=session",
            "Idempotency-Key": KEY,
        }

        def post(operation=OP, params=PARAMS, auth=headers):
            data = json.dumps({"operationId": operation, "parameters": params}).encode()
            return urlopen(Request(origin + "/v1/tasks", data, auth), timeout=3)

        for operation, params, auth, code in [
            (OP, PARAMS, {}, 403),
            (OP, PARAMS, dict(headers, Origin="https://wrong.invalid"), 403),
            (
                OP,
                PARAMS,
                {k: v for k, v in headers.items() if k != "Idempotency-Key"},
                400,
            ),
            ("command", {}, headers, 400),
            (OP, dict(PARAMS, size="999999999999Ti"), headers, 400),
            (OP, dict(PARAMS, token="bad"), headers, 400),
            (
                "storage_transfer_copy",
                {"source": "a:x", "destination": "a:x/y"},
                headers,
                400,
            ),
        ]:
            with self.assertRaises(HTTPError) as error:
                post(operation, params, auth)
            self.assertEqual(error.exception.code, code)
        self.bridge.native.assert_not_called()
        self.bridge.command.assert_not_called()
        self.bridge.native.return_value = 200, {}, b"{}"
        with post() as response:
            self.assertEqual(response.status, 202)
            task = json.load(response)
        with urlopen(
            Request(origin + task["statusURL"], headers=headers), timeout=3
        ) as response:
            self.assertEqual(json.load(response)["id"], task["id"])
        with post() as response:
            self.assertEqual(response.status, 200)
        self.bridge.native.assert_called_once()
        spec = json.loads((ROOT / "api/console/openapi.json").read_text())
        schema = spec["paths"]["/v1/tasks"]["post"]["requestBody"]["content"][
            "application/json"
        ]["schema"]
        self.assertEqual(
            set(schema["properties"]["operationId"]["enum"]), set(tasks.OPERATIONS)
        )

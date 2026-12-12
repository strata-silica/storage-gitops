import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import app_runtime as app
import check_history as journal


class Grants(unittest.TestCase):
    def setUp(self):
        self.pod = Mock()
        self.pod.name = "demo/test/redis"
        self.pod.identity = ("uid", "redis=true:0")
        self.pod.redis.return_value = (
            "used_memory:123\nused_memory_rss:456\nmaxmemory:0"
        )
        self.b = app.Broker(self.pod, "redis", ["inspect", "purge"], 300)

    def grant(self, **extra):
        return self.b.call(
            self.b.secret,
            "POST",
            "/v1/app/grant",
            dict(scopes=["inspect"], ttl=15) | extra,
        )["token"]

    def test_scope_binding_and_revoke(self):
        token = self.grant()
        self.assertEqual(
            self.b.call(token, "GET", "/v1/app/inspect", None)["used_memory"], 123
        )
        for method, path in [
            ("POST", "purge"),
            ("DELETE", "grant"),
            ("POST", "grant"),
            ("GET", "../inspect"),
        ]:
            with self.assertRaises(app.Failure):
                self.b.call(token, method, "/v1/app/" + path, None)
        self.assertRaises(app.Failure, self.grant, scopes=["unload"])
        self.assertRaises(app.Failure, self.grant, ttl=0)
        self.assertRaises(app.Failure, self.grant, pod="other")
        self.b.call(self.b.secret, "DELETE", "/v1/app/grant", None)
        self.assertRaises(
            app.Failure, self.b.call, token, "GET", "/v1/app/inspect", None
        )

    def test_rotation_expiry_and_pod_change(self):
        old = self.grant()
        token = self.grant()
        self.assertRaises(app.Failure, self.b.call, old, "GET", "/v1/app/inspect", None)
        with patch.object(app.time, "monotonic", return_value=self.b.grant[2] + 1):
            self.assertRaises(
                app.Failure, self.b.call, token, "GET", "/v1/app/inspect", None
            )
        self.pod.verify.side_effect = app.Failure("changed")
        self.assertRaises(
            app.Failure, self.b.call, token, "GET", "/v1/app/inspect", None
        )
        self.pod.redis.assert_not_called()

    def test_busy_or_warm_gpu(self):
        g = app.Comfy(self.pod)
        self.pod.comfy.return_value = {"exec_info": {"queue_remaining": 1}}
        self.assertRaises(app.Failure, g.hot)
        self.assertEqual(self.pod.comfy.call_count, 1)
        self.pod.comfy.return_value = {"exec_info": {"queue_remaining": 0}}
        g.inspect = lambda: dict(torch_vram_total=1, vram_free=2**34)
        self.assertRaises(app.Failure, g.hot)
        self.assertRaises(
            app.Failure, app.Broker, self.pod, "comfyui", ["hot-check"], 120
        )

    def test_grantfile(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "access"
            app.save(path, dict(port=1))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertRaises(FileExistsError, app.save, path, {})


class Journal(unittest.TestCase):
    def test_integrity(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, XDG_STATE_HOME=d),
        ):
            r = journal.Run("comfyui", {"endpoint": "private.example"})
            p = journal.folder() / (r.record["id"] + ".json")
            self.assertNotIn("private.example", p.read_text())
            self.assertEqual(journal.load(p)["state"], "incomplete")
            r.finish(dict(passed=True, cleanup="verified"))
            self.assertTrue(journal.load(p)["authenticated"])
            self.assertFalse(journal.load(p)["reusable"])
            p.write_text(p.read_text().replace("comfyui", "redis"))
            self.assertRaises(ValueError, journal.load, p)

    def test_failed_cleanup(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.dict(os.environ, XDG_STATE_HOME=d),
        ):
            r = journal.Run("redis", {})
            r.finish(dict(passed=True, cleanup="pending"))
            self.assertEqual(r.record["state"], "failed")
            self.assertNotIn("hmac", r.record)

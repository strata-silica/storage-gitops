import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/interfaces"))
import console
import resources as api


class Resources(unittest.TestCase):
    def test_contract_and_dispatch(self):
        published = json.loads((ROOT / "api/console/openapi.json").read_text())["paths"]
        for path, definition in api.contracts().items():
            self.assertEqual(definition, published[path])
            op = api.ROUTES[path]
            b = Mock()
            digest = "sha256:" + "a" * 64
            b.native.return_value = (
                200,
                {},
                json.dumps({"sbom_overview": {"sbom_digest": digest}}).encode(),
            )
            values = {
                k: dict(
                    size="2Gi",
                    source="a:src",
                    destination="b:dst",
                    offset="0",
                    repository="nested/repo",
                ).get(k, "demo")
                for k in api.OPS[op][2].split()
            }
            if "get" in definition:
                status, result = api.http(
                    b, path, "GET", {k: [v] for k, v in values.items()}, None
                )
            else:
                status, result = api.http(b, path, "POST", {}, json.dumps(values))
            self.assertIn(status, [200, 202])
            if op == "volume create":
                self.assertEqual(
                    json.loads(b.native.call_args.args[3]),
                    dict(pool_name="demo", name="demo", size=2147483648),
                )
            if op == "artifact sbom":
                self.assertIn(
                    "nested%252Frepo/artifacts/" + digest + "/additions/sbom",
                    b.native.call_args.args[1],
                )
            if op == "artifact scan":
                self.assertEqual(
                    json.loads(b.native.call_args.args[3]),
                    {"scan_type": "vulnerability"},
                )
            b.control.assert_not_called()

    def test_reject_unsafe(self):
        b = Mock()
        for dst in ["a:src/nested", "a:src", "a:../etc", "-flag:x", "a:/", "a:a%2Fb"]:
            with self.assertRaises(ValueError):
                api.run(b, "transfer restore", dict(source="a:src", destination=dst))
        with self.assertRaises(ValueError):
            api.run(b, "bucket create", dict(name="x", owner="demo", extra=True))
        with self.assertRaises(ValueError):
            api.http(b, "/v1/registry/create", "GET", {}, None)
        self.assertFalse(b.mock_calls)

    def test_ceph_media_types(self):
        paths = json.loads((ROOT / "api/ceph/openapi.json").read_text())["paths"]
        for op, path in [
            ("volume list", "/api/block/image"),
            ("bucket list", "/api/rgw/bucket"),
            ("volume create", "/api/block/image"),
            ("bucket create", "/api/rgw/bucket"),
        ]:
            b = Mock()
            b.native.return_value = (200, {}, b"[]")
            api.run(
                b,
                op,
                {
                    k: {"size": "8Mi", "offset": "0"}.get(k, "demo")
                    for k in api.OPS[op][2].split()
                },
            )
            _, _, method, _, headers = b.native.call_args.args
            responses = paths[path][method.lower()]["responses"]
            self.assertTrue(
                any(
                    headers["Accept"] in v.get("content", {})
                    for k, v in responses.items()
                    if k.startswith("2")
                ),
                op,
            )

    def test_denied(self):
        b = Mock()
        b.native.return_value = (403, {}, b"private")
        status, value = api.run(b, "registry create", dict(project="demo"))
        self.assertEqual(status, 403)
        self.assertNotIn("private", str(value))
        self.assertEqual(b.native.call_count, 1)

    @unittest.skipUnless(shutil.which("rclone"), "requires native Rclone")
    def test_transfer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src/file").write_bytes(b"bytes")

            class Local(console.Bridge):
                def kubectl(self, namespace, argv, **kwargs):
                    if argv[-1] == "listremotes":
                        return b"test:\n"
                    tail = argv[argv.index("/etc/rclone/rclone.conf") + 1 :]
                    return subprocess.check_output(
                        [
                            "rclone",
                            "--config",
                            "/dev/null",
                            "--retries=1",
                            *[v.removeprefix("test:") for v in tail],
                        ],
                        cwd=root,
                        stderr=subprocess.PIPE,
                    )

            b = Local(None)
            pair = dict(source="test:src", destination="test:dst")
            api.run(b, "transfer plan", pair)
            self.assertFalse((root / "dst/file").exists())
            api.run(b, "transfer backup", pair)
            api.run(
                b,
                "transfer restore",
                dict(source="test:dst", destination="test:restore"),
            )
            self.assertEqual((root / "restore/file").read_bytes(), b"bytes")
            (root / "dst/file").write_bytes(b"conflict")
            with self.assertRaises(subprocess.CalledProcessError):
                api.run(b, "transfer copy", pair)
            self.assertEqual((root / "dst/file").read_bytes(), b"conflict")
            self.assertEqual((root / "src/file").read_bytes(), b"bytes")

import base64
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import buffers
import hotcheck


class Tests(unittest.TestCase):
    def test_buffer(self):
        s = buffers.Store("ram")
        s.request("create", "original", 8)
        data = base64.b64encode(b"b\x00x").decode()
        s.request("write", "original", offset=2, base64_data=data)
        s.request("copy", "clone", source="original")
        self.assertEqual(s.request("read", "clone", 3, 2)["base64_data"], data)
        self.assertEqual(s.read("original", 0, 8), b"\x00\x00b\x00x\x00\x00\x00")
        s.request("delete", "original")
        self.assertRaises(KeyError, s.read, "original", 0, 1)
        self.assertEqual(s.request("list"), {"clone": 8})
        s.close()
        self.assertFalse(s.items)

    def test_reject(self):
        s = buffers.Store("ram")
        s.create("x", 8)
        for pos, n in [(-1, 1), (7, 2), (0, 0), (0, True), (1.2, 2)]:
            self.assertRaises(ValueError, s.read, "x", pos, n)
        self.assertRaises(ValueError, s.create, "x", 1)
        self.assertRaises(ValueError, s.create, "y", buffers.MAX_BYTES)
        self.assertRaises(ValueError, buffers.Store, "opencl:-1")
        with patch.object(buffers, "OpenCL", side_effect=RuntimeError):
            self.assertRaises(RuntimeError, buffers.Store, "opencl:0")
        self.assertRaises(TypeError, s.request, op="read", address=100)

    def test_ram_hot(self):
        s = buffers.Store("ram")
        self.assertTrue(hotcheck.exercise(buffers.Probe(s, "t"), "t")["passed"])
        self.assertEqual(s.items, {})

    def test_bucket(self):
        from types import SimpleNamespace

        entries = {}

        def run(self, cmd, *args, data=None):
            if cmd == "backend":
                return json.dumps(dict(Name="store", Root="mybucket")).encode()
            if cmd == "listremotes":
                return b"store: s3\n"
            if cmd == "lsf":
                path = (
                    args[0]
                    + ("/" if not args[0].endswith(":") else "")
                    + args[2].lstrip("/")
                )
                return b"present" if path in entries else b""
            elif cmd == "cat":
                return entries[args[0]]
            elif cmd == "copyto":
                entries[args[1]] = entries[args[0]]
            elif cmd == "rcat":
                entries[args[0]] = data
            elif cmd == "deletefile":
                del entries[args[0]]
            else:
                raise AssertionError(cmd)

        with patch.object(hotcheck.Bucket, "run", run):
            args = SimpleNamespace(context="demo", remote="store", bucket="mybucket")
            b = hotcheck.Bucket(args, "test")
            self.assertEqual(b.obj, "store:mybucket/test.bin")
            self.assertTrue(hotcheck.exercise(b, "test")["passed"])
            self.assertFalse(entries)
            self.assertEqual(len(b.receipts), 2)
            args.bucket = "different"
            self.assertRaises(RuntimeError, hotcheck.Bucket, args, "x")

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
from s3_reader import match


class Reader(unittest.TestCase):
    def setUp(self):
        self.spec = dict(
            name="fixture",
            uid="id",
            tenant="demo",
            namespace="demo-app",
            account="reader",
            owner="123456789012",
            bucket="sample-bucket",
            epoch=2,
            service="demo/app",
        )
        self.user = "system:serviceaccount:demo-app:reader"
        self.grant = dict(
            serviceRef="demo/app",
            grants=dict(
                data=dict(
                    tenant="demo",
                    principal="reader",
                    provider="aws",
                    providerAccount="123456789012",
                    resource="arn:aws:s3:::sample-bucket/pilot/fixture",
                    epoch=2,
                    operations=["s3:GetObject"],
                    active=True,
                )
            ),
            expiresAt="2099-01-01T00:00:00Z",
        )
        self.meta = dict(
            name="fixture",
            namespace="demo-app",
            uid="id",
            labels={"tenancy.re8ch.com/tenant": "demo"},
        )

    def evaluate(self):
        cm = dict(
            immutable=True, metadata=self.meta, data=dict(grant=json.dumps(self.grant))
        )
        return match(cm, self.spec, self.user)

    def test_object(self):
        self.assertEqual(self.evaluate()["operation"], "s3:GetObject")

    def test_substitution(self):
        for key, value in (
            ("uid", "another"),
            ("tenant", "other"),
            ("account", "other"),
            ("epoch", 1),
            ("namespace", "other"),
            ("bucket", "other"),
            ("owner", "111111111111"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.setUp()
                self.spec[key] = value
                self.evaluate()

    def test_expired(self):
        self.grant["expiresAt"] = "2020-01-01T00:00:00Z"
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_deleting(self):
        self.meta["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_live_snapshot_decisions(self):
        scope = dict(self.grant["grants"]["data"])
        del scope["active"]
        scope["operation"] = scope.pop("operations")[0]
        request = dict(
            serviceRef="demo/app",
            requires=[dict(name="data", protocol="s3")],
            attachments=dict(data=scope),
        )
        valid = json.dumps(self.grant)
        cases = [(valid, True)]
        for old, new in [
            ('"demo"', '"other"'),
            ('"reader"', '"other"'),
            ('"aws"', '"gcp"'),
            ('"123456789012"', '"123456789013"'),
            ("pilot/fixture", "pilot/other"),
            ('"epoch": 2', '"epoch": 1'),
            ("true", "false"),
            ("s3:GetObject", "s3:DeleteObject"),
            ("2099-", "2020-"),
            ("00Z", "00"),
            ('"active": true', '"active": false, "active": true'),
        ]:
            self.assertIn(old, valid)
            cases.append((valid.replace(old, new), False))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            cli = Path(__file__).resolve().parents[1] / "operations/interfaces/storagectl.py"
            for raw, expected in cases:
                with self.subTest(snapshot=raw):
                    path.write_text(raw)
                    result = subprocess.run(
                        [sys.executable, cli, "plan", "--attach-only", path],
                        input=json.dumps(request), capture_output=True, text=True, timeout=10,
                    )
                    cm = dict(immutable=True, metadata=self.meta, data=dict(grant=raw))
                    if expected:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(
                            json.loads(result.stdout)["matches"], [match(cm, self.spec, self.user)]
                        )
                    else:
                        self.assertEqual(result.returncode, 2)
                        self.assertFalse(result.stdout)
                        with self.assertRaises(ValueError):
                            match(cm, self.spec, self.user)

    def test_live_expiry_required(self):
        del self.grant["expiresAt"]
        with self.assertRaises(ValueError):
            self.evaluate()

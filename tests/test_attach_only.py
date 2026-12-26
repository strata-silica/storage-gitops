import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

INTERFACES = Path(__file__).resolve().parents[1] / "operations/interfaces"
sys.path.insert(0, str(INTERFACES))
import resources


class AttachOnly(unittest.TestCase):
    def setUp(self):
        self.scope = dict(tenant="demo", principal="reader", provider="aws",
                          providerAccount="123456789012", resource="arn:aws:s3:::demo-bucket/file",
                          epoch=3, operation="s3:GetObject")
        self.grant = dict(self.scope, active=True)
        self.grant["operations"] = [self.grant.pop("operation")]
        self.request = dict(serviceRef="demo/app", requires=[dict(name="data", protocol="s3")],
                            attachments=dict(data=self.scope))
        self.snapshot = dict(serviceRef="demo/app", grants=dict(data=self.grant))

    def test_cli_cannot_fall_back_to_create(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "grants.json"
            path.write_text(json.dumps(self.snapshot))
            cmd = [sys.executable, INTERFACES / "storagectl.py", "plan"]
            def run(*args):
                return subprocess.run([*cmd, *args], input=json.dumps(self.request),
                                      text=True, capture_output=True)
            result = json.loads(run("--attach-only", path).stdout)
            self.assertEqual(result, dict(serviceRef="demo/app", activated=False,
                                          retainOnDetach=True, matches=[dict(self.scope, name="data")]))
            self.assertEqual(run().returncode, 2)
            self.assertEqual(run("--attach-only", path, "--bindings", path).returncode, 2)
            path.write_text('{"grants":{},"grants":{}}')
            self.assertEqual(run("--attach-only", path).returncode, 2)

    def test_mismatch_and_revocation(self):
        for change in (dict(tenant="other"), dict(principal="other"), dict(provider="gcp"),
                       dict(providerAccount="098765432100"), dict(resource=self.scope["resource"]+"2"),
                       dict(epoch=2), dict(epoch=True), dict(active=False), dict(active=1),
                       dict(operations=[]), dict(operations=["s3:GetObject", "s3:DeleteObject"])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                resources.match_attachments(self.request, dict(self.snapshot, grants=dict(data=dict(self.grant, **change))))

    def test_even_matching_unapproved_requests_are_rejected(self):
        for change in (dict(operation="s3:DeleteObject"), dict(operation="s3:CreateBucket"),
                       dict(provider="ceph"), dict(resource="arn:aws:s3:::demo-bucket/*"),
                       dict(providerAccount="*"), dict(epoch=0)):
            scope = dict(self.scope, **change)
            grant = dict(scope, active=True)
            grant["operations"] = [grant.pop("operation")]
            with self.subTest(change=change), self.assertRaises(ValueError):
                resources.match_attachments(dict(self.request, attachments=dict(data=scope)),
                                            dict(self.snapshot, grants=dict(data=grant)))

    def test_no_partial_match(self):
        for invalid in (dict(attachments={}), dict(serviceRef="another"),
                        dict(requires=[dict(name="data", protocol="posix")]),
                        dict(requires=[dict(name="data", protocol="s3", capacity="1Gi")]),
                        dict(requires=self.request["requires"]+[dict(name="other", protocol="s3")])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resources.match_attachments(dict(self.request, **invalid), self.snapshot)

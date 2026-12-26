import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import relay


class Denied(Exception):
    def __init__(self, status, code):
        self.response = dict(
            ResponseMetadata=dict(HTTPStatusCode=status), Error=dict(Code=code)
        )


class Relay(unittest.TestCase):
    def setUp(self):
        self.content = b"x" * 227
        self.key = "pilot/strata-250/" + "1" * 32 + "/favicon.svg"
        self.gcs = dict(
            provider="gcp",
            owner="demo-project",
            bucket="demo-gcs",
            key="favicon.svg",
            generation="123",
            stsRegion="africa-south1",
            audience="//iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/pool/providers/test",
        )
        self.r2 = dict(
            provider="cloudflare", owner="a" * 32, bucket="demo-r2", key=self.key
        )
        self.aws = dict(
            provider="aws", owner="123456789012", bucket="demo-aws", key=self.key
        )
        self.spec = dict(
            source=self.gcs,
            destination=self.r2,
            service="demo/app",
            tenant="demo",
            namespace="demo-app",
            name="relay",
            account="reader",
            accountUID="id",
            uid="binding",
            epoch=1,
            expiry="2099-01-01T00:00:00Z",
            size=227,
            digest=hashlib.sha256(self.content).hexdigest(),
        )
        self.leg2 = dict(self.spec, source=self.r2, destination=self.aws)
        self.user = dict(username="system:serviceaccount:demo-app:reader")
        self.client = Mock()
        self.client.put_object.return_value = dict(
            ResponseMetadata=dict(HTTPStatusCode=200)
        )

    def binding(self, spec, **change):
        return dict(
            immutable=True,
            metadata=dict(
                uid="binding",
                name="relay",
                namespace="demo-app",
                labels={"tenancy.re8ch.com/tenant": "demo"},
            ),
            data=dict(grant=json.dumps(dict(relay.grant(spec), **change))),
        )

    def run_phase(self, spec, phase, grants=None, data=None):
        with (
            patch.object(relay, "subject", return_value=(self.user, "path")),
            patch.object(
                relay, "kube", side_effect=grants or [self.binding(spec)] * 3
            ) as get,
            patch.object(relay, "client", return_value=self.client),
            patch.object(
                relay, "gcs_read", return_value=data or self.content
            ) as download,
            patch.dict(sys.modules, {"botocore.exceptions": Mock(ClientError=Denied)}),
        ):
            relay.run(spec, phase)
            self.assertEqual(get.call_count, 2 if phase == "verify" else 3)
            if spec == self.spec and phase != "verify":
                self.assertTrue(
                    download.call_args.args[1].endswith("?alt=media&generation=123")
                )
            else:
                download.assert_not_called()

    def test_scoped_legs(self):
        self.run_phase(self.spec, "copy")
        self.client.put_object.assert_called_once_with(
            Bucket="demo-r2", Key=self.key, Body=self.content, IfNoneMatch="*"
        )
        self.client.get_object.return_value = dict(
            Body=io.BytesIO(self.content), ContentLength=227
        )
        self.run_phase(self.leg2, "copy")
        self.client.get_object.assert_called_once_with(Bucket="demo-r2", Key=self.key)
        self.client.put_object.assert_called_with(
            Bucket="demo-aws",
            Key=self.key,
            Body=self.content,
            IfNoneMatch="*",
            ExpectedBucketOwner=self.aws["owner"],
        )

    def test_verify_is_destination_only(self):
        self.client.get_object.return_value = dict(
            Body=io.BytesIO(self.content), ContentLength=227
        )
        self.run_phase(self.leg2, "verify")
        self.client.get_object.assert_called_once_with(
            Bucket="demo-aws", Key=self.key, ExpectedBucketOwner=self.aws["owner"]
        )
        self.client.put_object.assert_not_called()

    def test_positive_replay_requires_precondition_failure(self):
        self.client.put_object.side_effect = Denied(412, "PreconditionFailed")
        self.run_phase(self.spec, "replay")
        with self.assertRaises(ValueError):
            self.run_phase(self.spec, "copy")
        for denial in (None, Denied(412, "Other"), Denied(403, "PreconditionFailed")):
            self.client.put_object.side_effect = denial
            with self.assertRaises(ValueError):
                self.run_phase(self.spec, "replay")
        for attempt in self.client.put_object.call_args_list:
            self.assertEqual(attempt.kwargs["IfNoneMatch"], "*")

    def test_fail_before_write(self):
        for change in (
            dict(tenant="other"),
            dict(epoch=True),
            dict(active=False),
            dict(expiresAt="2020-01-01T00:00:00Z"),
            dict(digest="a" * 64),
            dict(destination=dict(self.r2, owner="b" * 32)),
            dict(source=dict(self.gcs, generation="2")),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_phase(
                    self.spec,
                    "copy",
                    [self.binding(self.spec), self.binding(self.spec, **change)],
                )
        with self.assertRaises(PermissionError):
            self.run_phase(
                self.spec, "copy", [self.binding(self.spec), PermissionError()]
            )
        for content in (b"x" * 228, b"x" * 226, b"y" * 227):
            with self.assertRaises(ValueError):
                self.run_phase(self.spec, "copy", data=content)
        self.client.put_object.assert_not_called()

    def test_render_identity_separation(self):
        for spec, phase, r2, aws, identities in (
            (self.spec, "copy", "r2-write", None, ["identity", "cloudflare"]),
            (self.spec, "verify", "r2-read", None, ["cloudflare"]),
            (self.leg2, "replay", "r2-read", "aws-write", ["cloudflare", "aws"]),
            (self.leg2, "verify", None, "aws-read", ["aws"]),
        ):
            pod = relay.job(spec, phase, "code", r2, aws)["spec"]["template"]["spec"]
            self.assertEqual([v["name"] for v in pod["volumes"][2:]], identities)
            self.assertEqual(
                [v["name"] for v in pod["initContainers"][0]["volumeMounts"]],
                ["code", "scratch"],
            )
            self.assertEqual(pod["restartPolicy"], "Never")
        with self.assertRaises(ValueError):
            relay.job(self.leg2, "copy", "code", "same", "same")

    def test_deny_other_paths(self):
        for change in (
            dict(source=self.aws),
            dict(destination=self.aws),
            dict(source=dict(self.gcs, generation="1?test")),
            dict(size=228),
            dict(destination=dict(self.r2, key="production/file")),
        ):
            with self.assertRaises(ValueError):
                relay.grant(dict(self.spec, **change))

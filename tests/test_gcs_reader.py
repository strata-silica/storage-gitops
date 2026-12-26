import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import s3_job
import s3_reader as reader


class FederatedRead(unittest.TestCase):
    def setUp(self):
        self.spec = dict(
            name="demo",
            namespace="demo-app",
            tenant="demo",
            service="demo/app",
            account="reader",
            accountUID="reader-id",
            uid="binding-id",
            epoch=1,
            provider="gcp",
            owner="demo-project",
            bucket="demo-bucket",
            key="dir/a",
            size=3,
            digest=hashlib.sha256(b"abc").hexdigest(),
            audience="//iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/pool/providers/test",
        )
        self.user = dict(
            uid="reader-id", username="system:serviceaccount:demo-app:reader"
        )
        self.grant = dict(
            tenant="demo",
            principal="reader",
            provider="gcp",
            providerAccount="demo-project",
            resource="gs://demo-bucket/dir/a",
            epoch=1,
            active=True,
            operations=["storage.objects.get"],
        )

    def binding(self):
        return dict(
            immutable=True,
            metadata=dict(
                uid="binding-id",
                name="demo",
                namespace="demo-app",
                labels={"tenancy.re8ch.com/tenant": "demo"},
            ),
            data=dict(
                grant=json.dumps(
                    dict(
                        serviceRef="demo/app",
                        grants=dict(data=self.grant),
                        expiresAt="2099-01-01T00:00:00Z",
                    )
                )
            ),
        )

    def test_exact_scope(self):
        for change in (
            dict(providerAccount="other-project"),
            dict(resource="gs://demo-bucket/dir/b"),
            dict(operations=["s3:GetObject"]),
            dict(active=False),
        ):
            with (
                self.subTest(change=change),
                patch.dict(self.grant, change),
                self.assertRaises(ValueError),
            ):
                reader.match(self.binding(), self.spec, self.user["username"])

    def test_projection(self):
        def pod(phase):
            return s3_job.job(self.spec, phase, "code", None)["spec"]["template"][
                "spec"
            ]

        for phase in ("read", "gcs-revoked"):
            job = pod(phase)
            self.assertFalse(job["initContainers"])
            self.assertFalse(any("secret" in v for v in job["volumes"]))
            projection = job["volumes"][-1]["projected"]["sources"]
            self.assertEqual(
                projection,
                [
                    dict(
                        serviceAccountToken=dict(
                            audience="https:" + self.spec["audience"],
                            path="token",
                            expirationSeconds=600,
                        )
                    )
                ],
            )
        self.assertFalse(
            any(v["name"] == "identity" for v in pod("tenant-revoked")["volumes"])
        )
        with self.assertRaises(ValueError):
            pod("aws-revoked")
        with patch.dict(self.spec, audience="//other"), self.assertRaises(ValueError):
            pod("read")

    def execute(
        self,
        phase="read",
        status=200,
        content=b"abc",
        sts_status=200,
        after=None,
        host="sts.googleapis.com",
    ):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        sa = Path(directory.name)
        (sa / "namespace").write_text("demo-app")
        calls = [
            dict(status=dict(userInfo=self.user)),
            PermissionError() if phase == "tenant-revoked" else self.binding(),
            after or self.binding(),
        ]
        self.probe, self.sts, self.media = Mock(), Mock(), Mock()
        self.probe.getresponse.return_value.status = 401
        self.sts.getresponse.return_value.status = sts_status
        self.sts.getresponse.return_value.read.return_value = json.dumps(
            dict(token_type="Bearer", access_token="opaque", error="sensitive")
        )
        self.media.getresponse.return_value.status = status
        self.media.getresponse.return_value.read.return_value = content
        with (
            patch.object(reader, "SA", sa),
            patch.object(reader, "kube", side_effect=calls),
            patch.object(reader, "Path") as projected,
            patch(
                "http.client.HTTPSConnection",
                side_effect=[self.probe, self.sts, self.media],
            ) as https,
        ):
            projected.return_value.read_text.return_value = "jwt"
            reader.run(self.spec, phase)
            hosts = [call.args[0] for call in https.call_args_list]
            expected = ["storage.googleapis.com"]
            if phase != "tenant-revoked":
                expected.extend([host, "storage.googleapis.com"])
            self.assertEqual(hosts, expected)

    def test_regional_sts(self):
        for region in ("africa-south1", "europe-west1", "asia-east1"):
            with self.subTest(region=region), patch.dict(self.spec, stsRegion=region):
                self.execute(host=f"sts.{region}.rep.googleapis.com")
                self.assertEqual(
                    self.sts.request.call_args.args[:2], ("POST", "/v1/token")
                )
        for invalid in ("other", "africa-south1.example.com", None, []):
            with (
                self.subTest(region=invalid),
                patch("http.client.HTTPSConnection") as https,
            ):
                with self.assertRaises(ValueError):
                    reader.federate(dict(self.spec, stsRegion=invalid))
                https.assert_not_called()

    def test_federated_read(self):
        self.execute()
        method, endpoint, body, _ = self.sts.request.call_args.args
        self.assertEqual((method, endpoint), ("POST", "/v1/token"))
        fields = parse_qs(body)
        self.assertEqual(fields["audience"], [self.spec["audience"]])
        self.assertEqual(
            fields["scope"], ["https://www.googleapis.com/auth/devstorage.read_only"]
        )
        self.assertEqual(fields["subject_token"], ["jwt"])
        self.media.request.assert_called_once_with(
            "GET",
            "/download/storage/v1/b/demo-bucket/o/dir%2Fa?alt=media",
            headers={"Authorization": "Bearer opaque", "Cache-Control": "no-cache"},
        )
        with self.assertRaises(ValueError):
            self.execute(content=b"bad")
        with self.assertRaises(PermissionError):
            self.execute(after=PermissionError())

    def test_plain_media_denial_needs_metadata_confirmation(self):
        media, metadata = Mock(), Mock()
        denied = media.getresponse.return_value
        denied.status = 403
        denied.read.return_value = b"private text"
        denied.getheader.return_value = "trace"
        response = metadata.getresponse.return_value
        response.status = 403
        response.read.return_value = (
            b'{"error":{"code":403,"errors":[{"reason":"forbidden"}]}}'
        )

        def verify():
            with (
                patch.object(reader, "federate", return_value="opaque"),
                patch("http.client.HTTPSConnection", side_effect=[media, metadata]),
            ):
                reader.gcs_read(
                    self.spec,
                    "/download/storage/v1/b/demo-bucket/o/dir%2Fa?alt=media",
                    "gcs-revoked",
                )

        with patch("sys.stdout", new_callable=io.StringIO) as log:
            verify()
        self.assertNotIn("private text", log.getvalue())
        self.assertNotIn("opaque", log.getvalue())
        metadata.request.assert_called_once_with(
            "GET",
            "/storage/v1/b/demo-bucket/o/dir%2Fa?fields=size",
            headers=media.request.call_args.kwargs["headers"],
        )
        denied.getheader.assert_called_once_with("x-guploader-uploadid")
        for status in (200, 401, 404, 500):
            response.status = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                verify()
        response.status = 403
        for error in (
            b"denied",
            b'{"error":{"code":403,"errors":[{"reason":"rateLimitExceeded"}]}}',
        ):
            response.read.return_value = error
            with self.assertRaises(ValueError):
                verify()
        denied.getheader.return_value = None
        metadata.reset_mock()
        with self.assertRaises(ValueError):
            verify()
        metadata.request.assert_not_called()

    def test_revocation(self):
        self.execute("tenant-revoked")
        self.sts.request.assert_not_called()
        forbidden = b'{"error":{"code":403,"errors":[{"reason":"forbidden"}]}}'
        self.execute("gcs-revoked", 403, forbidden)
        for status in (200, 401, 404, 500):
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.execute("gcs-revoked", status, forbidden)
        with self.assertRaises(ValueError):
            self.execute(
                "gcs-revoked",
                403,
                forbidden.replace(b"forbidden", b"rateLimitExceeded"),
            )
        with (
            patch("sys.stdout", new_callable=io.StringIO) as log,
            self.assertRaises(ValueError),
        ):
            self.execute("gcs-revoked", 403, forbidden, sts_status=403)
        self.media.request.assert_not_called()
        self.assertNotIn("sensitive", log.getvalue())
        self.assertNotIn("opaque", log.getvalue())

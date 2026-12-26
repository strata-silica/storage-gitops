import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import s3_job
import s3_reader as reader


class ClientError(Exception):
    def __init__(self, code, status=403):
        self.response = dict(
            Error=dict(Code=code), ResponseMetadata=dict(HTTPStatusCode=status)
        )


class R2(unittest.TestCase):
    def setUp(self):
        self.spec = dict(
            provider="cloudflare",
            owner="a" * 32,
            bucket="sample-bucket",
            key="test/a",
            name="demo",
            namespace="demo-app",
            account="reader",
            accountUID="reader-id",
            tenant="tenant",
            epoch=1,
            service="demo/app",
            uid="binding-id",
            size=3,
            digest=hashlib.sha256(b"abc").hexdigest(),
        )
        self.user = dict(
            uid="reader-id", username="system:serviceaccount:demo-app:reader"
        )
        self.grant = dict(
            tenant="tenant",
            principal="reader",
            provider="cloudflare",
            providerAccount="a" * 32,
            resource="r2://sample-bucket/test/a",
            epoch=1,
            active=True,
            operations=["s3:GetObject"],
        )

    def binding(self):
        return dict(
            immutable=True,
            metadata=dict(
                uid="binding-id",
                name="demo",
                namespace="demo-app",
                labels={"tenancy.re8ch.com/tenant": "tenant"},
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

    def test_exact_account_and_key(self):
        for change in (
            dict(providerAccount="f" * 32),
            dict(provider="aws"),
            dict(resource="r2://sample-bucket/test/b"),
            dict(active=False),
        ):
            with (
                self.subTest(change=change),
                patch.dict(self.grant, change),
                self.assertRaises(ValueError),
            ):
                reader.match(self.binding(), self.spec, self.user["username"])

    def test_isolated_jobs(self):
        def render(phase):
            return s3_job.job(self.spec, phase, "code", "identity")["spec"]["template"][
                "spec"
            ]

        with self.assertRaises(ValueError):
            render("aws-revoked")
        tenant = render("tenant-revoked")
        self.assertFalse(tenant["initContainers"])
        self.assertFalse(any("secret" in v for v in tenant["volumes"]))
        for phase in ("read", "r2-revoked"):
            pod = render(phase)
            init = pod["initContainers"][0]
            self.assertNotIn("rolesanywhere", init["args"][0])
            self.assertNotIn("identity", [v["name"] for v in init["volumeMounts"]])
            self.assertTrue(pod["securityContext"]["runAsNonRoot"])

    def execute(self, phase, result, after=None):
        with tempfile.TemporaryDirectory() as directory:
            sa = Path(directory)
            (sa / "namespace").write_text("demo-app")
            calls = [
                dict(status=dict(userInfo=self.user)),
                self.binding(),
                after or self.binding(),
            ]
            client = Mock()
            client.get_object.side_effect = [result]
            with (
                patch.object(reader, "SA", sa),
                patch.object(reader, "kube", side_effect=calls),
                patch("http.client.HTTPSConnection") as https,
                patch.object(reader, "r2_client", return_value=client),
                patch.dict(
                    sys.modules, {"botocore.exceptions": Mock(ClientError=ClientError)}
                ),
            ):
                response = https.return_value.getresponse.return_value
                response.status = 400
                response.getheader.return_value = "trace"
                reader.run(self.spec, phase)
                https.assert_called_once_with(
                    "a" * 32 + ".r2.cloudflarestorage.com", timeout=12
                )
                client.get_object.assert_called_once_with(
                    Bucket="sample-bucket", Key="test/a"
                )

    def test_read_and_recheck(self):
        self.execute("read", dict(Body=io.BytesIO(b"abc")))
        with self.assertRaises(ValueError):
            self.execute("read", dict(Body=io.BytesIO(b"bad")))
        with self.assertRaises(PermissionError):
            self.execute("read", dict(Body=io.BytesIO(b"abc")), PermissionError())

    def test_diagnostic_allowlist(self):
        error = ClientError("Unexpected-Private-Text", "private")
        error.response["Error"]["Message"] = "Secret"
        with patch("sys.stdout", new_callable=io.StringIO) as log:
            with self.assertRaises(ClientError):
                self.execute("r2-revoked", error)
        self.assertEqual(log.getvalue().splitlines()[-1], "R2 GetObject 0 Other")
        self.assertNotIn("Secret", log.getvalue())
        self.assertNotIn("private", log.getvalue().lower())

    def test_provider_denial(self):
        self.execute("r2-revoked", ClientError("Unauthorized", 401))
        with self.assertRaises(ClientError):
            self.execute("read", ClientError("Unauthorized", 401))
        for code in ("AccessDenied", "InvalidAccessKeyId", "InvalidToken"):
            self.execute("r2-revoked", ClientError(code))
        for error in (
            ClientError("AccessDenied", 500),
            ClientError("Unauthorized", 403),
            ClientError("InvalidAccessKeyId", 400),
            ClientError("ExpiredToken", 403),
            ClientError("Other", 401),
            ClientError("SignatureDoesNotMatch"),
        ):
            with self.assertRaises(ClientError):
                self.execute("r2-revoked", error)
        with self.assertRaises(ValueError):
            self.execute("r2-revoked", dict(Body=io.BytesIO(b"abc")))

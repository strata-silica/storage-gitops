from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
from workload_reader import workload_inputs as inputs

CONTENT = b"binary\x00config\xff"
AUTH = "Bearer " + "t" * 32
BINDING = "binding://acme/provider/" + "b" * 32
RUNTIME = dict(
    tenant="acme",
    workload="demo/api",
    phase="runtime",
    operation="read",
    revision="sha256:" + "c" * 64,
    audience="workload-executor",
    templateSha256="a" * 64,
    resourceRef=BINDING,
    version="r1",
    target="config/app",
    kind="file",
    sizeBytes=len(CONTENT),
    sha256=hashlib.sha256(CONTENT).hexdigest(),
)
BUILD = dict(
    RUNTIME,
    phase="build",
    audience="harbor-supply-chain-worker",
    kind="config",
    source="https://github.com/acme/demo.git",
    revision="a" * 40,
    dockerfile="Dockerfile",
    target="assets/app.json",
)


class Tests(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root = Path(base.name)
        self.file = self.root / "acme" / ("b" * 32) / "r1"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(CONTENT)

    def test_scope(self):
        for change in [
            dict(tenant="else"),
            dict(version=".."),
            dict(version="./r1"),
            dict(operation="write"),
            dict(target="../x"),
            dict(kind="secret"),
            dict(audience="harbor-supply-chain-worker"),
            dict(sizeBytes=True),
            dict(sizeBytes=inputs.MAX_FILE + 1),
            dict(key="credentials"),
            dict(resourceRef="binding://acme/provider/../../r1"),
            dict(templateSha256="no"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                inputs.read_version(self.root, dict(RUNTIME, **change), AUTH)
        with self.assertRaises(ValueError):
            inputs.unique([("k", 1), ("k", 2)])
        with self.assertRaises(ValueError):
            inputs.Server(self.root, 0, host="0.0.0.0")

    @patch("workload_reader.workload_inputs.authorize")
    def test_substitution(self, authorize):
        for change in [
            dict(sizeBytes=1),
            dict(sha256="0" * 64),
            dict(version="r2"),
            dict(version="R1"),
            dict(resourceRef="binding://acme/provider/" + "c" * 32),
        ]:
            with (
                self.subTest(change=change),
                self.assertRaises((inputs.Denied, OSError)),
            ):
                inputs.read_version(self.root, dict(RUNTIME, **change), AUTH)
        self.file.unlink()
        self.file.symlink_to(self.root / "other")
        with self.assertRaises(OSError):
            inputs.read_version(self.root, RUNTIME, AUTH)
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaises(inputs.Denied):
            inputs.read_version(self.root, RUNTIME, AUTH)
        self.file.unlink()
        self.file.parent.rmdir()
        self.file.parent.symlink_to(self.root)
        with self.assertRaises(OSError):
            inputs.read_version(self.root, RUNTIME, AUTH)

    def test_decision(self):
        with patch(
            "workload_reader.workload_inputs.http.client.HTTPSConnection"
        ) as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            now = datetime.now(timezone.utc)
            good = dict(
                allowed=True,
                bindingRef=BINDING,
                expiresAt=(now + timedelta(seconds=20)).isoformat(),
            )
            response.read.return_value = json.dumps(good).encode()
            inputs.authorize(AUTH, BUILD)
            connect.assert_called_with("auth.re8ch.com", timeout=5)
            method, path, raw, headers = connect.return_value.request.call_args.args
            self.assertEqual(
                (method, path, json.loads(raw), headers["Authorization"]),
                ("POST", inputs.DECISION, BUILD, AUTH),
            )
            for drift in [
                dict(allowed=1),
                dict(bindingRef="other"),
                dict(expiresAt=now.isoformat()),
            ]:
                response.read.return_value = json.dumps(dict(good, **drift)).encode()
                with self.assertRaises(inputs.Denied):
                    inputs.authorize(AUTH, BUILD)
            response.status = 302
            with self.assertRaises(OSError):
                inputs.authorize(AUTH, BUILD)

    def test_tls_consumer(self):
        key = self.root / "key"
        cert = self.root / "cert"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=IP:127.0.0.1",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            check=True,
            capture_output=True,
        )
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        client = ssl.create_default_context(cafile=str(cert))
        with (
            inputs.Server(self.root, 0, lambda: tls) as server,
            patch("workload_reader.workload_inputs.authorize") as auth,
        ):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def read(scope, bearer=AUTH):
                conn = http.client.HTTPSConnection(
                    *server.server_address, context=client, timeout=3
                )
                try:
                    conn.request(
                        "POST",
                        inputs.PATH,
                        json.dumps(scope),
                        {"Content-Type": "application/json", "Authorization": bearer},
                    )
                    result = conn.getresponse()
                    return result.status, result.read()
                finally:
                    conn.close()

            try:
                self.assertEqual(read(RUNTIME, ""), (401, b""))
                for scope in (BUILD, RUNTIME):
                    self.assertEqual(read(scope), (200, CONTENT))
                    auth.assert_called_with(AUTH, scope)
                self.assertEqual(auth.call_count, 4)
                auth.side_effect = [None, inputs.Denied()]
                self.assertEqual(read(BUILD), (403, b""))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(self.file.read_bytes(), CONTENT)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])


class ChartTests(unittest.TestCase):
    def test_private_attachment(self):
        import shutil
        import yaml

        if not shutil.which("helm"):
            self.skipTest("helm unavailable")
        chart = Path(inputs.__file__).parent

        def render(values):
            return subprocess.run(
                [
                    "helm",
                    "template",
                    "workload-inputs",
                    str(chart),
                    "--namespace",
                    "storage-fabric",
                    "-f",
                    "-",
                ],
                input=json.dumps(values),
                capture_output=True,
                text=True,
            )

        binding = dict(tenant="acme", bindingID="b" * 32, claimName="tenant-config")
        enabled = dict(
            enabled=True,
            tlsSecret="workload-inputs-reader-tls",
            bindings=[binding],
            consumers=[
                dict(namespace="builders", name="builder"),
                dict(namespace="runtime", name="executor"),
            ],
        )
        self.assertFalse(render({}).stdout.strip())
        for change in [
            dict(bindings=[]),
            dict(bindings=[binding, binding]),
            dict(consumers=[]),
            dict(tlsSecret="../x"),
            dict(bindings=[dict(binding, tenant="../x")]),
        ]:
            self.assertNotEqual(render(dict(enabled, **change)).returncode, 0)
        run = render(enabled)
        self.assertEqual(run.returncode, 0, run.stderr)
        docs = {doc["kind"]: doc for doc in yaml.safe_load_all(run.stdout)}
        self.assertEqual(
            set(docs), {"Deployment", "ConfigMap", "Service", "NetworkPolicy"}
        )
        self.assertEqual(docs["Service"]["spec"]["type"], "ClusterIP")
        self.assertEqual(len(docs["NetworkPolicy"]["spec"]["ingress"][0]["from"]), 2)
        pod = docs["Deployment"]["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertTrue(pod["volumes"][-1]["persistentVolumeClaim"]["readOnly"])
        container = pod["containers"][0]
        self.assertTrue(all(mount["readOnly"] for mount in container["volumeMounts"]))
        self.assertEqual(
            container["volumeMounts"][-1]["mountPath"], "/attachments/acme/" + "b" * 32
        )
        image, sha = container["image"].split("@")
        self.assertEqual(image, "docker.io/library/python:3.13-slim")
        self.assertEqual(
            sha,
            "sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f",
        )
        self.assertEqual(
            docs["ConfigMap"]["data"]["workload_inputs.py"],
            Path(inputs.__file__).read_text(),
        )

    def test_customer_fixture(self):
        import shutil
        import yaml

        chart = Path(inputs.__file__).parent
        fixture = chart.parents[2] / "customers/re8ch/workload-inputs"
        docs = {doc["kind"]: doc for doc in yaml.safe_load_all(
            (fixture / "bootstrap.yaml").read_text()
        )}
        values = yaml.safe_load((fixture / "values.yaml").read_text())
        cert = docs["Certificate"]["spec"]
        self.assertEqual(cert["secretName"], values["tlsSecret"])
        self.assertEqual(cert["dnsNames"], ["workload-inputs-reader.service.re8ch.com"])
        seed = docs["Job"]["spec"]["template"]["spec"]
        self.assertFalse(seed["automountServiceAccountToken"])
        claim = docs["PersistentVolumeClaim"]["metadata"]["name"]
        self.assertEqual(seed["volumes"][0]["persistentVolumeClaim"]["claimName"], claim)
        self.assertEqual(values["bindings"][0]["claimName"], claim)
        with tempfile.TemporaryDirectory() as tmp:
            code = seed["containers"][0]["args"][0].replace('"/fixture"', repr(tmp))
            cmd = [sys.executable, "-I", "-B", "-c", code]
            subprocess.run(cmd, check=True)
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            data = (Path(tmp) / "v1").read_bytes()
            self.assertEqual(len(data), 23)
            self.assertEqual(hashlib.sha256(data).hexdigest(),
                             "110e9b0ab4a39db1613cd7dff205c240a4ed55467e5b4f021a775ca2437bfa35")
        if not shutil.which("helm"):
            return
        rendered = subprocess.check_output([
            "helm", "template", "workload-inputs", str(chart), "-n", "storage-fabric",
            "-f", str(fixture / "values.yaml")
        ])
        policy = next(d for d in yaml.safe_load_all(rendered) if d["kind"] == "NetworkPolicy")
        peers = policy["spec"]["ingress"][0]["from"]
        self.assertEqual([p["podSelector"]["matchLabels"] for p in peers], [
            {"app": "harbor-supply-chain"},
            {"app.kubernetes.io/name": "workload-executor"},
        ])
        for peer in peers:
            self.assertEqual(peer["namespaceSelector"]["matchLabels"],
                             {"kubernetes.io/metadata.name": "tenant-infrastructure"})

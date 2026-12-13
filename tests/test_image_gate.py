import unittest
import sys
import json
from unittest.mock import patch
from pathlib import Path
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import image_gate as gate


class Images(unittest.TestCase):
    def test_inventory(self):
        for name, digest in gate.inventory().items():
            self.assertEqual(gate.resolve(name), gate.ORIGIN + "@" + digest)
        with self.assertRaises(ValueError):
            gate.resolve("unapproved.example/image:latest")
        with self.assertRaises(ValueError):
            gate.destination("https://user@invalid")

    def test_dynamic(self):
        obj = {
            "spec": {"initContainers": [{"image": "amazon/aws-cli:2.17.60"}]},
            "data": {"plugin": "quay.io/cephcsi/cephcsi:v3.17.0"},
        }
        gate.rewrite(obj, "cache.example.org")
        for value in (obj["spec"]["initContainers"][0]["image"], obj["data"]["plugin"]):
            self.assertTrue(
                value.startswith(
                    "cache.example.org/strata-silica/storage-gitops-runtime@sha256:"
                )
            )

    def test_fail_closed(self):
        with patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 1, "", "unauthorized: diagnostic"
            ),
        ):
            self.assertEqual(gate.probe("x", ["crictl"]), "authorization")
        with patch.object(
            subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(dict(status=dict(repoDigests=[]))), ""
            ),
        ):
            self.assertEqual(gate.probe("x", ["crictl"]), "integrity")

    def test_exact_target_and_no_reuse(self):
        import runtime_probe

        a = runtime_probe.challenge("first", "a" * 40)
        result = {
            "challenge": a,
            "states": dict.fromkeys(gate.inventory().values(), "passed"),
        }
        self.assertTrue(runtime_probe.check(result, a))
        for target in ["first", "other"]:
            with self.assertRaises(ValueError):
                runtime_probe.check(result, runtime_probe.challenge(target, "a" * 40))
        result["states"].popitem()
        with self.assertRaises(ValueError):
            runtime_probe.check(result, a)

    def test_missing_target_stops_writers(self):
        import os
        import runtime_probe

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(runtime_probe.main(), 1)
        for name in ["ceph-static-release", "storage-static-release"]:
            s = (gate.ROOT / ".github/workflows" / (name + ".yml")).read_text()
            self.assertLess(
                s.index("runtime_probe.py"), s.index("refresh_kubeconfig.py")
            )
            self.assertLess(s.index("verify.sh"), s.index("runtime_probe.py"))

    def test_harbor_and_init_references(self):
        import yaml

        for file in (gate.ROOT / "clusters/re8ch/components/harbor").glob("*.yaml"):
            for obj in yaml.safe_load_all(file.read_text()):
                if not obj:
                    continue
                pod = obj.get("spec", {}).get("template", {}).get("spec", {})
                for container in pod.get("containers", []) + pod.get(
                    "initContainers", []
                ):
                    self.assertEqual(
                        container["image"], gate.resolve(container["image"])
                    )

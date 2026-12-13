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

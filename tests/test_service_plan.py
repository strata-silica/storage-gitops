import json
from pathlib import Path
import subprocess
import sys
import unittest

INTERFACES = Path(__file__).resolve().parents[1] / "operations/interfaces"
sys.path.insert(0, str(INTERFACES))
import resources


class ServicePlan(unittest.TestCase):
    def test_cli(self):
        needs = [
            dict(name="upload", protocol="s3", capacity="4Gi"),
            dict(name="images", protocol="oci"),
            dict(name="cache", protocol="block", capacity="1Gi"),
            dict(name="assets", protocol="posix", shared=True),
        ]
        data = dict(serviceRef="demo", requires=needs)
        command = [sys.executable, INTERFACES / "storagectl.py", "plan"]
        run = subprocess.run(command, text=True, input=json.dumps(data), capture_output=True, check=True)
        result = json.loads(run.stdout)
        needs.reverse()
        self.assertEqual(result, resources.plan_service(data))
        plans = result["plans"]
        self.assertEqual([p["operation"] for p in plans], [
            "filesystem create-share", "volume create", "registry create", "bucket create"])
        self.assertEqual(plans[1]["capacityBytes"], 2**30)
        self.assertTrue(plans[3]["requiresQuotaBinding"])
        for plan in plans:
            args = dict.fromkeys(plan["requiresBinding"], "fixture")
            resources.validate(plan["operation"], dict(args, **plan["arguments"]))
        bad = '{"serviceRef":"test","requires":[],"requires":[]}'
        self.assertEqual(subprocess.run(command, input=bad, text=True, capture_output=True).returncode, 2)

    def test_catalog_reference_is_not_a_resource_path(self):
        need = dict(name="files", protocol="s3")
        ref = "acme/search.v1"
        result = resources.plan_service(dict(serviceRef=ref, requires=[need]))
        self.assertEqual(result["serviceRef"], ref)
        self.assertNotIn(ref, json.dumps(result["plans"]))
        self.assertIn("name", result["plans"][0]["requiresBinding"])
        for invalid in ("ab", "Acme/search.v1", "/search", "acme%2Fsearch", "a" * 129):
            with self.subTest(ref=invalid), self.assertRaises(ValueError):
                resources.plan_service(dict(serviceRef=invalid, requires=[need]))
        for name in (ref, "../files", "acme%2Ffiles", "files\\bad"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                resources.plan_service(dict(serviceRef=ref, requires=[dict(need, name=name)]))

    def test_conflicts(self):
        entry = dict(name="data", protocol="block")
        for change in (dict(shared=True), dict(port=443), dict(existing="db"),
                       dict(protocol="https"), dict(capacity="0"), dict(capacity="999999999Ti")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                resources.plan_service(dict(serviceRef="test", requires=[dict(entry, **change)]))
        with self.assertRaises(ValueError):
            resources.plan_service(dict(serviceRef="test", requires=[entry, dict(entry, protocol="s3")]))
        self.assertEqual(resources.plan_service(dict(serviceRef="test", requires=[]))["plans"], [])

    def test_binding(self):
        need = dict(name="data", protocol="block", capacity="1Gi")
        service = dict(serviceRef="demo", requires=[need])
        volume = dict(pool="tenant", name="data")
        bindings = dict(serviceRef="demo", resources=dict(data=volume))
        plan, = resources.bind_service(service, bindings)["plans"]
        self.assertEqual(plan["arguments"], dict(volume, size="1Gi"))
        self.assertEqual(plan["requiresBinding"], [])
        for invalid in (dict(bindings, serviceRef="other"), dict(bindings, resources={}),
                        dict(bindings, resources=dict(data=dict(volume, size="2Gi"))),
                        dict(bindings, resources=dict(data=dict(volume, pool="../")))):
            with self.assertRaises(ValueError):
                resources.bind_service(service, invalid)
        need["protocol"] = "s3"
        with self.assertRaisesRegex(ValueError, "quota"):
            resources.bind_service(service, bindings)

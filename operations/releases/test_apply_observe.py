import datetime as dt
import json
import subprocess
import sys
import uuid
import unittest
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ssa_executor as executor
from unified_bundle import canonical, compile_bundle, digest
NOW = dt.datetime(2026, 10, 23, tzinfo=dt.timezone.utc)

def contract(inventory=None, deletion=None):
    inventory = inventory or ["apps/Deployment/demo/demo"]
    return {
        "apiVersion": "delivery.re8ch.com/v1alpha1", "kind": "ReleaseContract",
        "metadata": {"name": "demo"},
        "spec": {
            "target": {"cluster": "re8ch", "namespace": "demo"},
            "source": {"renderer": "kustomize", "revision": "a" * 40},
            "provenance": {
                "repository": "re8ch/delivery-products-gitops", "workflow": ".github/workflows/static-release.yml",
                "ref": "refs/heads/main", "environment": "production",
                "audience": "https://kube-api.re8ch.com/release-executor",
                "signer": "https://github.com/re8ch/delivery-products-gitops/.github/workflows/static-release.yml@refs/heads/main",
                "issuer": "https://token.actions.githubusercontent.com",
            },
            "authorization": {"fieldManager": "re8ch-release/demo", "resources": ["apps/Deployment"], "objectNames": ["demo"]},
            "inventory": {"digest": digest(canonical(inventory))},
            "lifecycle": {"prune": True, "healthTimeoutSeconds": 1, "protectedKinds": [], "deletionAllowlist": deletion or []},
        },
    }

def rendered(name="demo"):
    return f"""apiVersion: apps/v1
kind: Deployment
metadata: {{name: {name}, namespace: demo}}
spec:
  replicas: 1
  template:
    spec:
      containers:
      - {{name: demo, image: 'registry.example/demo@sha256:{'a' * 64}'}}
""".encode()

def prepare(tmp_path, sequence=1, operation_id=None, previous=None):
    value = contract()
    archive, manifest = compile_bundle(value, rendered())
    bundle_path = tmp_path / "bundle.tar.gz"
    bundle_path.write_bytes(archive)
    operation = {
        "apiVersion": "delivery.re8ch.com/release-operation/v1alpha1",
        "operationId": operation_id or str(uuid.uuid4()), "sequence": sequence,
        "action": "reconcile", "idempotencyKey": "0123456789abcdef",
        "releaseId": "demo", "target": "re8ch/demo", "contractDigest": digest(canonical(value)),
        "bundle": {"reference": "oci://registry.example/releases/demo", "digest": digest(archive),
                   "payloadDigest": digest(archive),
                   "signer": "https://github.com/re8ch/delivery-products-gitops/.github/workflows/static-release.yml@refs/heads/main",
                   "issuer": "https://token.actions.githubusercontent.com"},
        "inventoryDigest": manifest["inventoryDigest"],
        "github": {"repository": "re8ch/delivery-products-gitops", "workflow": ".github/workflows/static-release.yml",
                   "ref": "refs/heads/main", "commit": "b" * 40, "runId": "123", "environment": "production",
                   "audience": "https://kube-api.re8ch.com/release-executor"},
        "issuedAt": (NOW - dt.timedelta(minutes=1)).isoformat(),
        "expiresAt": (NOW + dt.timedelta(minutes=10)).isoformat(), "nonce": "0123456789abcdef",
    }
    if previous:
        operation["previousApprovedDigest"] = previous
    return value, operation, bundle_path

class Runner:
    def __init__(self, conflict=False, live=None, pulled_bundle=None):
        self.calls = []
        self.conflict = conflict
        self.live = live
        self.pulled_bundle = pulled_bundle

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs.get("input")))
        if self.conflict and "--dry-run=server" in argv and "--force-conflicts" not in argv:
            return subprocess.CompletedProcess(argv, 1, "", "field manager conflict")
        if argv[:2] == ["kubectl", "get"]:
            body = self.live or {"metadata": {"generation": 2}, "spec": {"replicas": 1},
                                 "status": {"observedGeneration": 2, "availableReplicas": 1, "updatedReplicas": 1, "replicas": 1}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")
        if argv[:3] == ["flux", "pull", "artifact"] and self.pulled_bundle:
            Path(argv[argv.index("--output") + 1], "release.bundle").write_bytes(self.pulled_bundle)
        return subprocess.CompletedProcess(argv, 0, "ok", "")
class ApplyObserveTest(unittest.TestCase):
    def test_published_readiness_failure_restores_previous_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            value, operation, path = prepare(root)
            ex = executor.Executor(runner=Runner(), now=lambda: NOW)
            ex.apply_only = True
            ex.require_readiness = True
            ex.reconcile(value, operation, path, root/'state', verify_signature=False)
            previous = operation['bundle']['digest']
            value, operation, path = prepare(root, sequence=2, previous=previous)
            archive, _ = compile_bundle(value, rendered().replace(b'a'*64, b'b'*64))
            path.write_bytes(archive)
            operation['bundle'].update(digest=digest(archive), payloadDigest=digest(archive))
            observations = iter([(False, 'new rollout failed'), (True, 'previous rollout ready')])
            ex.wait_healthy = lambda *args: next(observations)
            result = ex.reconcile(value, operation, path, root/'state', verify_signature=False)
            self.assertEqual(result['outcome'], 'rolled-back')
            self.assertEqual(result['rollbackDigest'], previous)
            self.assertEqual(executor.Store(root/'state', 'demo').state()['acceptedDigest'], previous)

    def test_old_available_replica_does_not_prove_new_rollout(self):
        live={"metadata":{"generation":2},"spec":{"replicas":1},
              "status":{"observedGeneration":2,"availableReplicas":1,"updatedReplicas":0,"replicas":1}}
        ex=executor.Executor(runner=Runner(live=live))
        ref={"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"demo","namespace":"demo"}}
        self.assertFalse(ex.healthy(ref)[0])
        live['status'].update(updatedReplicas=1,replicas=2)
        self.assertFalse(ex.healthy(ref)[0])
        live['status']['replicas']=1
        self.assertTrue(ex.healthy(ref)[0])

    def test_apply_records_acceptance_without_claiming_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            value, operation, path = prepare(root)
            ex = executor.Executor(runner=Runner(), now=lambda: NOW)
            ex.apply_only = True
            def reject_health(*args):
                raise AssertionError('SSA must not call runtime health')
            ex.wait_healthy = reject_health
            result = ex.reconcile(value, operation, path, root/'state', verify_signature=False)
            self.assertEqual(result['outcome'], 'applied')
            self.assertEqual(result['health']['status'], 'unknown')
            state = executor.Store(root/'state', operation['releaseId']).state()
            self.assertEqual(state['acceptedDigest'], operation['bundle']['digest'])
            self.assertNotIn('healthyDigest', state)

    def test_ssa_conflict_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            value, operation, path = prepare(root)
            ex = executor.Executor(runner=Runner(conflict=True), now=lambda: NOW)
            ex.apply_only = True
            with self.assertRaises(executor.Rejected):
                ex.reconcile(value, operation, path, root/'state', verify_signature=False)

class DryRunOnlyTest(unittest.TestCase):
    def test_admission_only_does_not_apply_or_accept_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value, operation, path = prepare(root)
            runner = Runner()
            ex = executor.Executor(runner=runner, now=lambda: NOW)
            ex.dry_run_only = True
            ex.wait_healthy = lambda *args: self.fail('dry-run cannot accept health')
            result = ex.reconcile(value, operation, path, root/'state', verify_signature=False)
            self.assertEqual(result['outcome'], 'dry-run')
            self.assertEqual(result['health']['status'], 'unknown')
            kubectl = [argv for argv, _ in runner.calls if argv[0] == 'kubectl']
            self.assertTrue(kubectl)
            self.assertTrue(all('--dry-run=server' in argv for argv in kubectl))
            self.assertIsNone(executor.Store(root/'state', 'demo').state())
            self.assertIsNone(executor.Store(root/'state', 'demo').result(operation['operationId']))

    def test_observation_rejects_state_actions_and_force(self):
        for action, force in [('reset', []), ('suspend', []), ('rollback', []), ('force-reconcile', []), ('reconcile', ['apps/Deployment/demo/demo'])]:
            with self.subTest(action=action), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); value, operation, path = prepare(root)
                operation['action'] = action
                if force: operation['forceConflictObjects'] = force
                runner = Runner(); ex = executor.Executor(runner=runner, now=lambda: NOW); ex.dry_run_only = True
                with self.assertRaises(executor.Rejected): ex.reconcile(value, operation, path, root/'state', verify_signature=False)
                self.assertEqual(runner.calls, [])

    def test_cached_terminal_results_do_not_replace_fresh_admission(self):
        for cached_outcome in ('healthy', 'failed'):
            with self.subTest(cached_outcome=cached_outcome), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary); value, operation, path = prepare(root)
                if cached_outcome == 'healthy':
                    initial = executor.Executor(runner=Runner(), now=lambda: NOW)
                    result = initial.reconcile(value, operation, path, root/'state', verify_signature=False)
                else:
                    result = executor.cli_failure_result(operation, NOW.isoformat(), 'Rejected', 'server-side-dry-run', 'field-conflict')
                store = executor.Store(root/'state', 'demo'); store.save_result(result)
                before_state = store.state(); before_result = store.result(operation['operationId'])
                runner = Runner(); ex = executor.Executor(runner=runner, now=lambda: NOW); ex.dry_run_only = True
                proof = ex.reconcile(value, operation, path, root/'state')
                self.assertEqual(proof['outcome'], 'dry-run')
                self.assertEqual(proof['health']['status'], 'unknown')
                self.assertTrue(any(argv[0] == 'cosign' for argv,_ in runner.calls))
                self.assertTrue(any('--dry-run=server' in argv for argv,_ in runner.calls))
                self.assertFalse(any(argv[0] == 'kubectl' and 'apply' in argv and '--dry-run=server' not in argv for argv,_ in runner.calls))
                self.assertEqual(store.state(), before_state)
                self.assertEqual(store.result(operation['operationId']), before_result)
                ex.runner = Runner(conflict=True)
                with self.assertRaises(executor.Rejected):
                    ex.reconcile(value, operation, path, root/'state')

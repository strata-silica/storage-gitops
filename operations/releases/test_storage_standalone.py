import copy
import datetime as dt
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from storage import API, CustomerExecutor, fence, live_inventory, materialize, state_digest
from ssa_executor import Executor, Rejected, Store
from test_apply_observe import contract, rendered, NOW, Runner
from unified_bundle import canonical, compile_bundle, digest, validate_schema


def portable():
    value = contract()
    value.update(apiVersion=API, kind='StorageInstallation')
    value['spec']['target'].update(cluster='customer-a', apiServer='https://localhost:6443', kubeSystemUID='uid-a')
    value['spec']['source'].update(renderer='helm', chart='demo', version='1', releaseName='demo', chartDigest='sha256:'+'a'*64)
    value['spec']['provenance'] = {'publicKeyDigest': 'sha256:'+'b'*64}
    value['spec']['artifact'] = {'repository': 'oci://localhost:15000/customer/demo'}
    value['spec']['authorization']['fieldManager'] = 'storage-gitops/demo'
    value['spec']['lifecycle']['prune'] = False
    return value


class StandaloneTest(unittest.TestCase):
    def test_helm_namespace_defaults_never_rewrite_explicit_or_guess_custom_scope(self):
        from storage import helm_documents
        output = helm_documents('apiVersion: v1\nkind: ServiceAccount\nmetadata: {name: reader}\n', 'customer')
        self.assertEqual(output[0]['metadata']['namespace'], 'customer')
        explicit = helm_documents('apiVersion: v1\nkind: ServiceAccount\nmetadata: {name: reader, namespace: another}\n', 'customer')
        self.assertEqual(explicit[0]['metadata']['namespace'], 'another')
        with self.assertRaises(Rejected):
            helm_documents('apiVersion: example.test/v1\nkind: Unrecognized\nmetadata: {name: resource}\n', 'customer')
        cluster = helm_documents('apiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRole\nmetadata: {name: reader}\n', 'customer')
        self.assertNotIn('namespace', cluster[0]['metadata'])

    def test_native_contract_does_not_require_github_or_re8ch_manager(self):
        validate_schema(portable(), 'release-contract.schema.json')
        legacy = contract()
        legacy['spec']['authorization']['fieldManager'] = 'storage-gitops/demo'
        with self.assertRaises(Exception):
            validate_schema(legacy, 'release-contract.schema.json')

    def test_native_apply_uses_shared_executor_without_oidc_or_health_claim(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value = portable()
            bundle, metadata = compile_bundle(value, rendered())
            path = root/'release.bundle'
            path.write_bytes(bundle)
            op = materialize(value, {**metadata, 'payloadDigest': digest(bundle)},
                             'oci://localhost:15000/customer/demo@sha256:'+'c'*64, None)
            self.assertNotIn('github', op)
            ex = CustomerExecutor(value, 'customer-a', None, None, path)
            runner = Runner()
            ex.runner = runner
            with patch.dict('os.environ', {'EXECUTOR_AUDIENCE': 'invalid-platform-env',
                                         'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'ignored'}):
                self.assertIsNone(ex.actions_kube_token())
                result = ex.reconcile(value, op, path, root/'state', verify_signature=False)
            self.assertEqual(result['outcome'], 'applied')
            self.assertEqual(result['health']['status'], 'unknown')
            self.assertTrue(all(call[0][1:3] == ['--context', 'customer-a']
                                for call in runner.calls if call[0][0] == 'kubectl'))
            self.assertEqual(Store(root/'state', 'demo').state()['acceptedDigest'], 'sha256:'+'c'*64)

    def test_repository_trust_and_operation_policy_cannot_be_changed(self):
        value = portable()
        op = materialize(value, {'payloadDigest': 'sha256:'+'c'*64, 'inventoryDigest': value['spec']['inventory']['digest']},
                         'oci://localhost:15000/customer/demo@sha256:'+'d'*64, None)
        ex = CustomerExecutor(value, 'customer-a', None, None, None)
        for field, wrong in [('reference', 'oci://attacker.example/demo'), ('signer', 'sha256:'+'e'*64), ('issuer', 'untrusted')]:
            changed = copy.deepcopy(op)
            changed['bundle'][field] = wrong
            with self.assertRaises(Rejected):
                ex.validate_provenance(value, changed, None)
        op['action'] = 'force-reconcile'
        with self.assertRaises(Exception):
            validate_schema(op, 'release-operation.schema.json')
        with self.assertRaises(Rejected):
            ex.rollback()

    def test_portable_policy_never_accepts_customer_contract_migration(self):
        value = portable()
        ex = CustomerExecutor(value, 'customer-a', None, None, None)
        with patch('ssa_executor.accepted_contract_migration', side_effect=AssertionError('customer policy')):
            self.assertFalse(ex.accepted_contract_migration('sha256:'+'a'*64, {}, {}, {}))
        with patch('ssa_executor.replay_provenance', side_effect=AssertionError('customer policy')):
            self.assertIsNone(ex.replay_provenance(value))
        with patch('ssa_executor.is_runtime_operation', side_effect=AssertionError('customer policy')):
            self.assertFalse(ex.is_runtime_operation(value, {}))

    def test_target_identity_checked_before_mutation(self):
        ex = CustomerExecutor(portable(), 'customer-a', None, None, None)
        def command(argv, *args):
            return subprocess.CompletedProcess(argv, 0, 'https://localhost:6443' if 'config' in argv else 'wrong-uid', '')
        ex.command = command
        with self.assertRaisesRegex(Rejected, 'cluster UID'):
            ex.target()

    def test_detached_signature_and_key_pin_reject_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            key, public, signature, bundle = (root/name for name in ('key.pem', 'public.pem', 'release.sig', 'release.bundle'))
            subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:2048','-out',str(key)], check=True, capture_output=True)
            subprocess.run(['openssl','pkey','-in',str(key),'-pubout','-out',str(public)], check=True, capture_output=True)
            bundle.write_bytes(b'approved immutable bundle')
            subprocess.run(['openssl','dgst','-sha256','-sign',str(key),'-out',str(signature),str(bundle)], check=True)
            value = portable()
            value['spec']['provenance']['publicKeyDigest'] = digest(public.read_bytes())
            ex = CustomerExecutor(value, 'customer-a', public, signature, bundle)
            ex.verify_signature({})
            bundle.write_bytes(b'changed bundle')
            with self.assertRaises(Rejected):
                ex.verify_signature({})
            value['spec']['provenance']['publicKeyDigest'] = 'sha256:'+'f'*64
            with self.assertRaisesRegex(Rejected, 'public key'):
                ex.verify_signature({})

    def test_interrupted_writer_remains_fenced(self):
        ex = CustomerExecutor(portable(), 'customer-a', None, None, None)
        lease = {'metadata': {'uid':'lease-uid','resourceVersion':'1'}, 'spec': {'holderIdentity':'op-a'}}
        calls = []
        ex.read = lambda *args: lease if calls else None
        ex.command = lambda argv, *args: calls.append(argv)
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with fence(ex, 'op-a'):
                raise RuntimeError('interrupted')
        self.assertEqual(len(calls), 1)
        with self.assertRaisesRegex(Rejected, 'occupied'):
            with fence(ex, 'op-b'):
                pass

    def test_state_version_and_uid_invalidate_plan(self):
        original = {'metadata': {'uid': 'a', 'resourceVersion': '1'}, 'data': {}}
        for field in ('uid', 'resourceVersion'):
            changed = copy.deepcopy(original)
            changed['metadata'][field] += 'changed'
            self.assertNotEqual(state_digest(original), state_digest(changed))

    def test_resource_receipt_unwraps_kubernetes_list_and_checks_identity(self):
        ex = CustomerExecutor(portable(), 'customer-a', None, None, None)
        obj = {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'demo','namespace':'demo'}}
        live = {**obj, 'metadata':{**obj['metadata'],'uid':'native-uid','resourceVersion':'42'}}
        ex.command = lambda *args: subprocess.CompletedProcess([],0,json.dumps({'kind':'List','items':[live]}),'')
        self.assertEqual(live_inventory(ex,[obj])[0]['uid'],'native-uid')
        live['metadata']['name'] = 'different-object'
        with self.assertRaisesRegex(Rejected, 'identity mismatch'):
            live_inventory(ex,[obj])


if __name__ == '__main__':
    unittest.main()

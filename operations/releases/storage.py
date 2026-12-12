#!/usr/bin/env python3
"""Customer-owned storage delivery. No RE8CH, GitHub or service-backend runtime."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import uuid

import yaml

from ssa_executor import Executor, Rejected, Store, atomic_json, cli_failure_result, load_archive, utc_now
from unified_bundle import CLUSTER_SCOPED, api_group, canonical, compile_bundle, digest, object_identity, validate_schema

API = 'storage.gitops.pillars.dev/v1alpha1'
PRODUCT_VERSION = '0.1.0-candidate.1'


def product_version():
    # Bind the executed delivery code, not a reporting workflow's current HEAD.
    root = Path(__file__).resolve().parents[2]
    manifest = root / 'operations/releases/standalone-files.json'
    paths = [root / name for name in json.loads(manifest.read_text())
             if name.endswith(('.py', '.json'))]
    paths.append(manifest)
    source = hashlib.sha256()
    for path in paths:
        source.update(path.relative_to(root).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return PRODUCT_VERSION + '+' + source.hexdigest()[:12]


def run(argv, **kwargs):
    return subprocess.run(argv, text=True, capture_output=True, check=False, timeout=120, **kwargs)


def checked(argv, **kwargs):
    result = run(argv, **kwargs)
    if result.returncode:
        # Credentials can appear in third-party tool errors. Keep receipts value-free.
        raise Rejected(f'{argv[0]} failed (exit {result.returncode})')
    return result.stdout


def installation(path):
    value = yaml.safe_load(path.read_text())
    if value.get('apiVersion') != API or value.get('kind') != 'StorageInstallation':
        raise Rejected('expected StorageInstallation')
    validate_schema(value, 'storage-installation.schema.json')
    if value['spec']['lifecycle']['prune']:
        raise Rejected('standalone delivery never prunes storage')
    return value


def helm_documents(rendered, namespace):
    """Apply Helm's release namespace to known namespaced objects only.

    Explicit namespaces are never rewritten. Custom scope must be supplied by a
    CRD in this chart; unknown omitted scope fails closed rather than guessed.
    """
    documents = [item for item in yaml.safe_load_all(rendered) if item]
    namespaced = {
        ('core', kind) for kind in ('ServiceAccount', 'Service', 'ConfigMap', 'Secret',
          'PersistentVolumeClaim', 'Pod', 'ResourceQuota', 'LimitRange', 'Endpoints')}
    namespaced |= {('apps', kind) for kind in ('Deployment', 'StatefulSet', 'DaemonSet', 'ReplicaSet')}
    namespaced |= {('batch', kind) for kind in ('Job', 'CronJob')}
    namespaced |= {('rbac.authorization.k8s.io', kind) for kind in ('Role', 'RoleBinding')}
    for item in documents:
        if item.get('kind') == 'CustomResourceDefinition' and item.get('spec', {}).get('scope') == 'Namespaced':
            namespaced.add((item['spec']['group'], item['spec']['names']['kind']))
    for item in documents:
        metadata = item.setdefault('metadata', {})
        if metadata.get('namespace') or item['kind'] in CLUSTER_SCOPED:
            continue
        if (api_group(item['apiVersion']), item['kind']) not in namespaced:
            raise Rejected('omitted namespace requires a known namespaced resource or chart CRD')
        metadata['namespace'] = namespace
    return documents


def state_name(value):
    return 'storage-state-' + digest(value['metadata']['name'].encode())[7:31]


def lock_name(value):
    return state_name(value).replace('storage-state-', 'storage-lock-')


class CustomerExecutor(Executor):
    def __init__(self, value, context, public_key, signature, bundle):
        super().__init__()
        self.value, self.context = value, context
        self.public_key, self.signature, self.bundle = public_key, signature, bundle
        self.apply_only = True

    def replay_provenance(self, contract):
        return None

    def is_runtime_operation(self, contract, operation):
        return False

    def accepted_contract_migration(self, contract_digest, manifest, operation, state):
        return False

    def actions_kube_token(self):
        # Authentication is owned by the selected customer kube context/exec plugin.
        return None

    def command(self, argv, stdin=None, timeout=60):
        if argv[0] == 'kubectl':
            argv = [argv[0], '--context', self.context, *argv[1:]]
        try:
            return super().command(argv, stdin, timeout)
        except Rejected:
            raise Rejected(f'command rejected during {self.failure_stage} ({self.failure_detail})') from None

    def target(self):
        target = self.value['spec']['target']
        server = self.command(['kubectl', 'config', 'view', '--minify', '-o',
                               'jsonpath={.clusters[0].cluster.server}']).stdout.strip()
        if server != target['apiServer']:
            raise Rejected('target API server differs from reviewed installation')
        uid = self.command(['kubectl', 'get', 'namespace', 'kube-system', '-o',
                            'jsonpath={.metadata.uid}']).stdout.strip()
        if uid != target['kubeSystemUID']:
            raise Rejected('target cluster UID differs from reviewed installation')
        self.command(['kubectl', 'get', 'namespace', target['namespace'], '-o', 'name'])
        return {'cluster': target['cluster'], 'kubeSystemUID': uid, 'apiServer': server}

    def read(self, kind, name):
        namespace = self.value['spec']['target']['namespace']
        output = self.command(['kubectl', 'get', kind, name, '-n', namespace,
                               '--ignore-not-found', '-o', 'json']).stdout
        return json.loads(output) if output.strip() else None

    def validate_provenance(self, contract, operation, state):
        if contract.get('apiVersion') != API or operation.get('apiVersion') != API:
            raise Rejected('customer executor accepts only portable storage contracts')
        spec = contract['spec']
        bundle = operation['bundle']
        if bundle['reference'] != spec['artifact']['repository']:
            raise Rejected('artifact repository differs from reviewed installation')
        if (bundle['signer'] != spec['provenance']['publicKeyDigest']
                or bundle['issuer'] != 'customer-key'):
            raise Rejected('artifact trust policy differs from reviewed installation')
        return False

    def verify_signature(self, operation):
        trusted = self.value['spec']['provenance']['publicKeyDigest']
        if digest(self.public_key.read_bytes()) != trusted:
            raise Rejected('public key differs from reviewed trust policy')
        self.command(['openssl', 'dgst', '-sha256', '-verify', str(self.public_key),
                      '-signature', str(self.signature), str(self.bundle)])

    def rollback(self, *args, **kwargs):
        raise Rejected('storage changes require reviewed recovery; automatic rollback is disabled')


def read_state(ex):
    cm = ex.read('configmap', state_name(ex.value))
    data = (cm or {}).get('data', {})
    return cm, json.loads(data['accepted-state.json']) if data.get('accepted-state.json') else None


def state_digest(cm):
    # Include identity/version so delete/recreate and concurrent changes invalidate a plan.
    return digest(canonical(cm))


@contextlib.contextmanager
def fence(ex, holder):
    namespace = ex.value['spec']['target']['namespace']
    name = lock_name(ex.value)
    current = ex.read('lease.coordination.k8s.io', name)
    if current:
        if current.get('spec', {}).get('holderIdentity'):
            raise Rejected('release writer occupied; interrupted writes require reviewed recovery')
        claim = {'metadata': {'resourceVersion': current['metadata']['resourceVersion']},
                 'spec': {'holderIdentity': holder}}
        ex.command(['kubectl', 'patch', 'lease.coordination.k8s.io', name, '-n', namespace,
                    '--type=merge', '-p', json.dumps(claim)])
    else:
        lease = {'apiVersion': 'coordination.k8s.io/v1', 'kind': 'Lease',
                 'metadata': {'name': name, 'namespace': namespace},
                 'spec': {'holderIdentity': holder}}
        ex.command(['kubectl', 'create', '-f', '-'], json.dumps(lease))
    claimed = ex.read('lease.coordination.k8s.io', name)
    if claimed['spec'].get('holderIdentity') != holder:
        raise Rejected('release writer ownership changed')
    # Deliberately retain ownership on exceptions: the write outcome may be unknown.
    yield
    current = ex.read('lease.coordination.k8s.io', name)
    if (current['metadata']['uid'] != claimed['metadata']['uid']
            or current['spec'].get('holderIdentity') != holder):
        raise Rejected('release writer ownership changed; reviewed recovery required')
    patch = {'metadata': {'resourceVersion': current['metadata']['resourceVersion']},
             'spec': {'holderIdentity': None}}
    ex.command(['kubectl', 'patch', 'lease.coordination.k8s.io', name, '-n', namespace,
                '--type=merge', '-p', json.dumps(patch)])


def persist(ex, original, root, result, receipt):
    name = state_name(ex.value)
    namespace = ex.value['spec']['target']['namespace']
    accepted = Store(root, ex.value['metadata']['name']).state()
    data = dict((original or {}).get('data', {}))
    if accepted:
        data['accepted-state.json'] = canonical(accepted).decode()
    data['last-result.json'] = canonical(result).decode()
    data['last-receipt.json'] = canonical(receipt).decode()
    if result.get('outcome') == 'applied':
        # Failed writes/observations never refresh the last successful delivery.
        finished = dt.datetime.fromisoformat(result['finishedAt'].replace('Z', '+00:00'))
        declaration = {'apiVersion': 'storage.gitops.pillars.dev/runtime-report/v1',
                       'storageVersion': product_version(), 'outcome': 'applied',
                       'verification': 'not_inferred',
                       'observedHour': finished.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:00Z')}
        data['runtime-report.json'] = canonical(declaration).decode()
    if original:
        patch = {'metadata': {'resourceVersion': original['metadata']['resourceVersion']}, 'data': data}
        ex.command(['kubectl', 'patch', 'configmap', name, '-n', namespace,
                    '--type=merge', '-p', json.dumps(patch)])
    else:
        cm = {'apiVersion': 'v1', 'kind': 'ConfigMap',
              'metadata': {'name': name, 'namespace': namespace}, 'data': data}
        ex.command(['kubectl', 'create', '-f', '-'], json.dumps(cm))


def hydrate(root, value, state):
    if state:
        atomic_json(root / 'state' / (value['metadata']['name'] + '.json'), state)


def live_inventory(ex, objects):
    resources = []
    for obj in objects:
        ref = {'apiVersion': obj['apiVersion'], 'kind': obj['kind'],
               'metadata': {'name': obj['metadata']['name']}}
        if obj['metadata'].get('namespace'):
            ref['metadata']['namespace'] = obj['metadata']['namespace']
        live = json.loads(ex.command(['kubectl', 'get', '-f', '-', '-o', 'json'], json.dumps(ref)).stdout)
        if live.get('kind') == 'List':
            if len(live.get('items', [])) != 1:
                raise Rejected('resource read-back did not return exactly one object')
            live = live['items'][0]
        if (live.get('apiVersion') != ref['apiVersion'] or live.get('kind') != ref['kind']
                or live['metadata'].get('name') != ref['metadata']['name']
                or live['metadata'].get('namespace') != ref['metadata'].get('namespace')):
            raise Rejected('resource read-back identity mismatch')
        resources.append({'apiVersion': live['apiVersion'], 'kind': live['kind'],
                          'name': live['metadata']['name'], 'namespace': live['metadata'].get('namespace'),
                          'uid': live['metadata']['uid'], 'resourceVersion': live['metadata']['resourceVersion'],
                          'generation': live['metadata'].get('generation')})
    return resources


def status(args):
    value = installation(args.installation)
    ex = CustomerExecutor(value, args.context, None, None, None)
    target = ex.target()
    cm, accepted = read_state(ex)
    data = (cm or {}).get('data', {})
    lease = ex.read('lease.coordination.k8s.io', lock_name(value))
    result = {'apiVersion': API, 'kind': 'StorageStatus', 'target': target,
              'accepted': accepted, 'lastReceipt': json.loads(data['last-receipt.json']) if data.get('last-receipt.json') else None,
              'writer': (lease or {}).get('spec', {}).get('holderIdentity'),
              'health': 'not-observed'}
    atomic_json(args.output, result)
    print(json.dumps(result))


def materialize(value, metadata, reference, state):
    repository, artifact_digest = reference.removeprefix('oci://').rsplit('@', 1)
    now = utc_now()
    operation = {
        'apiVersion': API, 'kind': 'StorageOperation', 'operationId': str(uuid.uuid4()),
        'sequence': state['sequence'] + 1 if state else 1,
        'action': 'reconcile', 'idempotencyKey': uuid.uuid4().hex,
        'releaseId': value['metadata']['name'],
        'target': value['spec']['target']['cluster'] + '/' + value['spec']['target']['namespace'],
        'contractDigest': digest(canonical(value)),
        'bundle': {'reference': 'oci://' + repository, 'digest': artifact_digest,
                   'payloadDigest': metadata['payloadDigest'],
                   'signer': value['spec']['provenance']['publicKeyDigest'], 'issuer': 'customer-key'},
        'inventoryDigest': metadata['inventoryDigest'],
        'issuedAt': now.isoformat(), 'expiresAt': (now + dt.timedelta(minutes=20)).isoformat(),
        'nonce': uuid.uuid4().hex,
    }
    if state:
        operation['previousApprovedDigest'] = state['appliedDigest']
    validate_schema(operation, 'storage-operation.schema.json')
    return operation


def initialize(args):
    if args.output.exists():
        raise Rejected('installation output already exists; preserve reviewed intent')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    values = []
    argv = ['helm', 'template', args.release, str(args.chart), '--namespace', args.namespace, '--include-crds']
    for path in args.values:
        resolved = path.resolve()
        if not resolved.is_relative_to(args.output.parent.resolve()):
            raise Rejected('keep values under the installation output directory')
        values.append({'path': str(resolved.relative_to(args.output.parent.resolve())),
                       'digest': digest(resolved.read_bytes())})
        argv.extend(['--values', str(resolved)])
    documents = helm_documents(checked(argv), args.namespace)
    rendered = yaml.safe_dump_all(documents, sort_keys=False).encode()
    identities = sorted(object_identity(item) for item in documents)
    chart = yaml.safe_load(checked(['helm', 'show', 'chart', str(args.chart)]))
    kubectl = ['kubectl', '--context', args.context]
    uid = checked([*kubectl, 'get', 'namespace', 'kube-system', '-o', 'jsonpath={.metadata.uid}']).strip()
    server = checked([*kubectl, 'config', 'view', '--minify', '-o', 'jsonpath={.clusters[0].cluster.server}']).strip()
    value = {'apiVersion': API, 'kind': 'StorageInstallation', 'metadata': {'name': args.release},
             'spec': {'target': {'cluster': args.cluster, 'namespace': args.namespace,
                                 'kubeSystemUID': uid, 'apiServer': server},
                      'source': {'renderer': 'helm', 'revision': digest(args.chart.read_bytes()),
                                 'chart': chart['name'], 'version': str(chart['version']),
                                 'releaseName': args.release, 'chartDigest': digest(args.chart.read_bytes()),
                                 'values': values},
                      'provenance': {'publicKeyDigest': digest(args.public_key.read_bytes())},
                      'artifact': {'repository': args.artifact_repository},
                      'authorization': {'fieldManager': 'storage-gitops/' + args.release,
                                        'resources': sorted({item.split('/')[0]+'/'+item.split('/')[1] for item in identities}),
                                        'objectNames': sorted({item['metadata']['name'] for item in documents}),
                                        'allowClusterScoped': any(item.split('/')[2] == '_' for item in identities)},
                      'inventory': {'digest': digest(canonical(identities))},
                      'lifecycle': {'prune': False, 'healthTimeoutSeconds': 60,
                                    'protectedKinds': ['Namespace', 'CustomResourceDefinition', 'PersistentVolume',
                                                       'PersistentVolumeClaim', 'StorageClass', 'CephCluster',
                                                       'CephBlockPool', 'CephFilesystem']}}}
    # Validate source and resource bounds before writing even a proposed contract.
    compile_bundle(value, rendered)
    atomic_json(args.output, value)
    print(json.dumps({'outcome': 'proposed', 'contractDigest': digest(canonical(value)),
                      'objects': len(documents), 'reviewRequired': True}))


def build(args):
    value = installation(args.installation)
    spec = value['spec']
    if digest(args.chart.read_bytes()) != spec['source']['chartDigest']:
        raise Rejected('chart digest mismatch')
    argv = ['helm', 'template', spec['source']['releaseName'], str(args.chart),
            '--namespace', spec['target']['namespace'], '--include-crds']
    for item in spec['source'].get('values', []):
        path = (args.installation.parent / item['path']).resolve()
        if not path.is_relative_to(args.installation.parent.resolve()):
            raise Rejected('values must remain under installation directory')
        if digest(path.read_bytes()) != item['digest']:
            raise Rejected('values digest mismatch')
        argv.extend(['--values', str(path)])
    rendered = yaml.safe_dump_all(helm_documents(checked(argv), spec['target']['namespace']), sort_keys=False).encode()
    bundle, metadata = compile_bundle(value, rendered)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'release.bundle').write_bytes(bundle)
    atomic_json(args.output / 'bundle-metadata.json', {**metadata, 'payloadDigest': digest(bundle)})
    print(json.dumps({'outcome': 'built', 'payloadDigest': digest(bundle),
                      'inventoryDigest': metadata['inventoryDigest'], 'objects': len(metadata['inventory'])}))


def publish(args):
    value = installation(args.installation)
    bundle = args.directory / 'release.bundle'
    metadata, _ = load_archive(bundle)
    if metadata['contractDigest'] != digest(canonical(value)):
        raise Rejected('bundle is bound to another installation')
    public_key = checked(['openssl', 'pkey', '-in', str(args.signing_key), '-pubout']).encode()
    if digest(public_key) != value['spec']['provenance']['publicKeyDigest']:
        raise Rejected('signing key differs from reviewed trust policy')
    checked(['openssl', 'dgst', '-sha256', '-sign', str(args.signing_key),
             '-out', str(args.directory / 'release.sig'), str(bundle)])
    repository = value['spec']['artifact']['repository'].removeprefix('oci://')
    argv = ['oras', 'push', repository + ':' + args.tag,
            '--artifact-type', 'application/vnd.storage.gitops.bundle.v1',
            'release.bundle:application/vnd.storage.gitops.bundle.v1+gzip',
            'release.sig:application/vnd.storage.gitops.signature',
            'bundle-metadata.json:application/json', '--format', 'json']
    if args.plain_http:
        argv.append('--plain-http')
    result = json.loads(checked(argv, cwd=args.directory))
    print(json.dumps({'reference': 'oci://' + repository + '@' + result['digest']}))


def delivery(args):
    value = installation(args.installation)
    # Pin both the OCI repository and immutable manifest digest before pulling anything.
    prefix = value['spec']['artifact']['repository'] + '@sha256:'
    if not args.reference.startswith(prefix) or len(args.reference[len(prefix):]) != 64:
        raise Rejected('reference must be an immutable digest in the reviewed repository')
    if any(c not in '0123456789abcdef' for c in args.reference[len(prefix):]):
        raise Rejected('invalid artifact digest')
    with tempfile.TemporaryDirectory(prefix='storage-delivery-') as temporary:
        root = Path(temporary)
        argv = ['oras', 'pull', args.reference.removeprefix('oci://'), '--output', str(root)]
        if args.plain_http:
            argv.append('--plain-http')
        checked(argv)
        bundle, signature = root / 'release.bundle', root / 'release.sig'
        manifest, objects = load_archive(bundle)
        ex = CustomerExecutor(value, args.context, args.public_key, signature, bundle)
        target = ex.target()
        cm, state = read_state(ex)
        hydrate(root, value, state)
        if args.command == 'plan':
            metadata = {**manifest, 'payloadDigest': digest(bundle.read_bytes())}
            operation = materialize(value, metadata, args.reference, state)
            ex.dry_run_only = True
            result = ex.reconcile(value, operation, bundle, root)
            plan = {'apiVersion': API, 'kind': 'StoragePlan', 'target': target,
                    'baseStateDigest': state_digest(cm), 'operation': operation,
                    'objects': objects, 'admission': result}
            atomic_json(args.output, plan)
            print(json.dumps({'outcome': 'planned', 'planDigest': digest(canonical(plan)),
                              'objects': len(objects), 'expiresAt': operation['expiresAt']}))
        elif args.command == 'apply':
            plan = json.loads(args.plan.read_text())
            if args.approve != digest(canonical(plan)):
                raise Rejected('approval differs from exact plan digest')
            if plan['target'] != target:
                raise Rejected('plan target differs from current target')
            if plan.get('objects') != objects:
                raise Rejected('plan objects differ from signed artifact')
            operation = plan['operation']
            if operation['bundle']['reference'] + '@' + operation['bundle']['digest'] != args.reference:
                raise Rejected('plan artifact differs from requested artifact')
            # Verify signature, expiry, contract and sequence before acquiring a writer.
            ex.validate(value, operation, bundle, Store(root, value['metadata']['name']))
            ex.verify_signature(operation)
            if plan['baseStateDigest'] != state_digest(cm):
                raise Rejected('release state changed after planning')
            with fence(ex, operation['operationId']):
                current, _ = read_state(ex)
                if state_digest(current) != plan['baseStateDigest']:
                    raise Rejected('release state changed while acquiring writer')
                failure = None
                try:
                    result = ex.reconcile(value, operation, bundle, root)
                except Exception as error:
                    failure = error
                    result = cli_failure_result(operation, operation['issuedAt'], type(error).__name__,
                                                ex.failure_stage, ex.failure_detail)
                receipt = {'apiVersion': API, 'kind': 'StorageReceipt', 'target': target,
                           'artifact': args.reference, 'planDigest': args.approve,
                           'operationId': operation['operationId'], 'result': result,
                           'resources': live_inventory(ex, objects) if result['outcome'] == 'applied' else [],
                           'stateRef': {'namespace': value['spec']['target']['namespace'], 'name': state_name(value)}}
                persist(ex, current, root, result, receipt)
                atomic_json(args.output, receipt)
                if failure:
                    raise Rejected('apply failed; durable receipt retained and writer fenced') from failure
                if result['outcome'] != 'applied':
                    raise Rejected('apply incomplete; durable result retained and writer fenced')
            atomic_json(args.output, receipt)
            print(json.dumps(receipt))
        else:
            ex.validate_provenance(value, materialize(value, {**manifest, 'payloadDigest': digest(bundle.read_bytes())},
                                                     args.reference, state), state)
            if manifest['contractDigest'] != digest(canonical(value)):
                raise Rejected('observation bundle is bound to another installation')
            ex.verify_signature({})
            healthy, reason = ex.wait_healthy(objects, 0, value['spec']['lifecycle'].get('healthChecks'))
            result = {'apiVersion': API, 'kind': 'StorageObservation', 'target': target,
                      'artifact': args.reference, 'observedAt': utc_now().isoformat(),
                      'health': {'status': 'healthy' if healthy else 'degraded', 'reason': reason},
                      'resources': live_inventory(ex, objects),
                      'functionalProbe': 'not-run'}
            atomic_json(args.output, result)
            print(json.dumps(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    i = commands.add_parser('init', help='Propose portable installation intent; never writes to the cluster')
    i.add_argument('--chart', type=Path, required=True)
    i.add_argument('--values', type=Path, action='append', default=[])
    i.add_argument('--release', required=True)
    i.add_argument('--namespace', required=True)
    i.add_argument('--cluster', required=True)
    i.add_argument('--context', required=True)
    i.add_argument('--public-key', type=Path, required=True)
    i.add_argument('--artifact-repository', required=True)
    i.add_argument('--output', type=Path, required=True)
    b = commands.add_parser('build')
    b.add_argument('--installation', type=Path, required=True)
    b.add_argument('--chart', type=Path, required=True)
    b.add_argument('--output', type=Path, required=True)
    p = commands.add_parser('publish')
    p.add_argument('--installation', type=Path, required=True)
    p.add_argument('--directory', type=Path, required=True)
    p.add_argument('--signing-key', type=Path, required=True)
    p.add_argument('--tag', required=True)
    p.add_argument('--plain-http', action='store_true', help='Explicit local lab registry transport only')
    s = commands.add_parser('status')
    s.add_argument('--installation', type=Path, required=True)
    s.add_argument('--context', required=True)
    s.add_argument('--output', type=Path, required=True)
    for command in ('plan', 'apply', 'observe'):
        sub = commands.add_parser(command)
        sub.add_argument('--installation', type=Path, required=True)
        sub.add_argument('--context', required=True)
        sub.add_argument('--reference', required=True)
        sub.add_argument('--public-key', type=Path, required=True)
        sub.add_argument('--output', type=Path, required=True)
        sub.add_argument('--plain-http', action='store_true')
        if command == 'apply':
            sub.add_argument('--plan', type=Path, required=True)
            sub.add_argument('--approve', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'init': initialize(args)
        elif args.command == 'build': build(args)
        elif args.command == 'publish': publish(args)
        elif args.command == 'status': status(args)
        else: delivery(args)
        return 0
    except Exception as error:
        print(json.dumps({'outcome': 'failed', 'errorType': type(error).__name__,
                          'reason': str(error) if isinstance(error, Rejected) else 'delivery failed; inspect local inputs'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

#!/usr/bin/env python3
"""Publish only scoped, real supplier SSA receipts; health remains independent."""
import argparse
import datetime as dt
import json
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
REPO = 'strata-silica/storage-gitops'
REGISTRY = ROOT/'customers/deployments.json'
PRODUCERS = {
    '.github/workflows/ceph-static-release.yml': {
        'rook-ceph': 'rook-ceph', 'ceph-csi-drivers': 'ceph-csi-drivers',
        'rook-ceph-cluster': 'rook-ceph-cluster'},
    '.github/workflows/storage-static-release.yml': {
        'main-data-storage-harbor': 'harbor',
        'main-data-storage-cloud-disk': 'cloud-disk',
        'main-data-storage-toolhive-system': 'cloud-disk-mcp'},
}


def verify_state(result, configmap):
    state = json.loads(configmap.get('data', {}).get('accepted-state.json', '{}'))
    if (result.get('outcome') != 'applied'
            or state.get('releaseId') != result.get('releaseId')
            or state.get('lastOperationId') != result.get('operationId')
            or state.get('acceptedDigest') != result.get('approvedDigest')
            or state.get('appliedDigest') != result.get('approvedDigest')):
        raise ValueError('durable cluster state does not match applied result')
    return {**result, 'acceptedDigest': state['acceptedDigest']}


def summarize(run, result, observation):
    if (run.get('path') not in PRODUCERS
            or run.get('head_branch') != 'main' or run.get('event') != 'workflow_dispatch'
            or run.get('status') != 'completed'
            or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha', ''))):
        raise ValueError('not a completed supplier deployment workflow')
    release = result.get('releaseId')
    if release not in PRODUCERS[run['path']]:
        raise ValueError('receipt release is outside supplier scope')
    if result.get('outcome') != 'applied' or not re.fullmatch('sha256:[0-9a-f]{64}', result.get('approvedDigest', '')):
        raise ValueError('receipt does not prove actual SSA application')
    if result.get('acceptedDigest') != result['approvedDigest']:
        raise ValueError('receipt does not prove durable artifact acceptance')
    health = 'unknown'
    if observation and observation.get('release', observation.get('releaseId')) == release:
        health = observation.get('health', {}).get('status', 'unknown')
    if run['path'] == '.github/workflows/storage-static-release.yml' and observation:
        if observation.get('digest') != result['approvedDigest']:
            health = 'unknown'
        if release == 'main-data-storage-toolhive-system' and health == 'healthy':
            proof = observation.get('readinessEvidence', {})
            if (proof.get('kind') != 'MCPServer' or not proof.get('generation')
                    or proof.get('observedGeneration') != proof.get('generation')
                    or proof.get('acceptedImageMatches') is not True
                    or proof.get('readyReplicas', 0) < 1):
                health = 'unknown'
    if health not in {'healthy', 'degraded', 'unknown'}:
        raise ValueError('invalid scoped observation')
    return {'service': PRODUCERS[run['path']][release], 'sourceRevision': run['head_sha'],
            'run': f'https://github.com/{REPO}/actions/runs/{run["id"]}',
            'artifactDigest': result['acceptedDigest'], 'execution': 'applied',
            'date': result['finishedAt'][:10],
            'health': {'status': health, 'date': (observation or {}).get('observedAt', '')[:10] or None},
            'functionalAcceptance': 'not-inferred'}


def badge(customer, service, receipt):
    if not receipt:
        message, color = 'awaiting supplier deployment receipt', 'lightgrey'
    else:
        message = 'deployed '+receipt['date']+' · health '+receipt['health']['status']
        color = 'blue' if receipt['health']['status'] == 'healthy' else 'yellow'
    return {'schemaVersion': 1, 'label': customer+' '+service,
            'message': message, 'color': color, 'cacheSeconds': 1800}


def combined_ceph_badge(customer, services):
    receipts = [services.get(name) for name in ('ceph-csi-drivers', 'rook-ceph-cluster')]
    if not all(r and r.get('execution') == 'applied' for r in receipts):
        return badge(customer, 'ceph', None)
    states = [r['health']['status'] for r in receipts]
    state = 'degraded' if 'degraded' in states else 'healthy' if all(s == 'healthy' for s in states) else 'unknown'
    # The older component date bounds the combined claim; never refresh old proof.
    value = {'date': min(r['date'] for r in receipts), 'health': {'status': state}}
    return badge(customer, 'ceph', value)


def collect(run_id):
    run = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/runs/{run_id}'], text=True))
    with tempfile.TemporaryDirectory(prefix='supplier-receipt-') as temp:
        root = Path(temp)
        if run.get('path') == '.github/workflows/ceph-static-release.yml':
            artifacts = [('accept', f'ceph-accept-{run_id}'), ('runtime', f'ceph-runtime-{run_id}')]
            observation_file = root/'runtime/ceph-health.json'
        elif run.get('path') == '.github/workflows/storage-static-release.yml':
            artifacts = [('accept', f'main-domain-release-result-{run_id}')]
            observation_file = root/'accept/observation.json'
        else:
            raise ValueError('untrusted receipt workflow')
        for kind, name in artifacts:
            subprocess.run(['gh','run','download',str(run_id),'--repo',REPO,
                            '--name',name,'--dir',str(root/kind)],
                           check=True, capture_output=True, text=True, timeout=60)
        result = json.loads((root/'accept/deployment-receipt.json').read_text())
        observation = json.loads(observation_file.read_text()) if observation_file.exists() else None
        return summarize(run, result, observation)


def render(out, token=None):
    data = json.loads(REGISTRY.read_text())
    # Reuse the existing Pages schedule and native Actions artifacts, without
    # customer API credentials, a resident controller or Git write-back.
    if token:
        try:
            runs = []
            for workflow in ('ceph-static-release.yml', 'storage-static-release.yml'):
                runs.extend(json.loads(subprocess.check_output(['gh', 'api',
                    f'repos/{REPO}/actions/workflows/{workflow}/runs?branch=main&status=completed&per_page=30'],
                    text=True, timeout=30))['workflow_runs'])
            runs.sort(key=lambda run: run['created_at'], reverse=True)
            found = set()
            for run in runs:
                try:
                    receipt = collect(run['id'])
                except (subprocess.SubprocessError, OSError, ValueError, KeyError):
                    continue
                service = receipt['service']
                if service in found:
                    continue
                found.add(service)
                for customer in data['customers']:
                    # This adapter's exact reviewed workflow targets RE8CH.
                    # Other customers require their own bound producer contract.
                    if customer['id'] == 're8ch' and service in customer['services']:
                        customer['services'][service] = receipt
                if found >= {service for producer in PRODUCERS.values() for service in producer.values()}:
                    break
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            pass  # Preserve only dated evidence; never turn lookup failure green.
    for customer in data['customers']:
        (out/(customer['id']+'-ceph-deployment.json')).write_text(
            json.dumps(combined_ceph_badge(customer['name'], customer['services']), indent=2)+'\n')
        for service, receipt in customer['services'].items():
            if receipt:
                if receipt['execution'] != 'applied' or not receipt['run'].startswith('https://github.com/'+REPO+'/actions/runs/'):
                    raise ValueError('unproven customer deployment')
                dt.date.fromisoformat(receipt['date'])
            (out/(customer['id']+'-'+service+'-deployment.json')).write_text(
                json.dumps(badge(customer['name'], service, receipt), indent=2)+'\n')
    (out/'deployments.json').write_text(json.dumps(data, indent=2)+'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-state', action='store_true')
    parser.add_argument('--result', type=Path)
    parser.add_argument('--state', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--run', type=int)
    parser.add_argument('--customer')
    args = parser.parse_args()
    if args.verify_state:
        value = verify_state(json.loads(args.result.read_text()), json.loads(args.state.read_text()))
        args.output.write_text(json.dumps(value, sort_keys=True)+'\n')
        return
    if not args.run or not args.customer:
        parser.error('--run and --customer are required for registration')
    data = json.loads(REGISTRY.read_text())
    customer = next(v for v in data['customers'] if v['id'] == args.customer)
    receipt = collect(args.run)
    if receipt['service'] not in customer['services']:
        raise ValueError('customer did not invite this service')
    customer['services'][receipt['service']] = receipt
    REGISTRY.write_text(json.dumps(data, indent=2)+'\n')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()

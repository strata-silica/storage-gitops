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
    if (run.get('path') != '.github/workflows/ceph-static-release.yml'
            or run.get('head_branch') != 'main' or run.get('event') != 'workflow_dispatch'
            or run.get('status') != 'completed'
            or not re.fullmatch('[0-9a-f]{40}', run.get('head_sha', ''))):
        raise ValueError('not a completed supplier deployment workflow')
    release = result.get('releaseId')
    if release not in {'rook-ceph', 'ceph-csi-drivers', 'rook-ceph-cluster'}:
        raise ValueError('receipt release is outside supplier scope')
    if result.get('outcome') != 'applied' or not re.fullmatch('sha256:[0-9a-f]{64}', result.get('approvedDigest', '')):
        raise ValueError('receipt does not prove actual SSA application')
    if result.get('acceptedDigest') != result['approvedDigest']:
        raise ValueError('receipt does not prove durable artifact acceptance')
    health = 'unknown'
    if observation and observation.get('release') == release:
        health = observation.get('health', {}).get('status', 'unknown')
    if health not in {'healthy', 'degraded', 'unknown'}:
        raise ValueError('invalid scoped observation')
    return {'service': release, 'sourceRevision': run['head_sha'],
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


def render(out):
    data = json.loads(REGISTRY.read_text())
    for customer in data['customers']:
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
    run = json.loads(subprocess.check_output(['gh', 'api', f'repos/{REPO}/actions/runs/{args.run}'], text=True))
    with tempfile.TemporaryDirectory(prefix='supplier-receipt-') as temp:
        root = Path(temp)
        subprocess.run(['gh','run','download',str(args.run),'--repo',REPO,
                        '--name',f'ceph-accept-{args.run}','--dir',str(root/'accepted')],check=True)
        subprocess.run(['gh','run','download',str(args.run),'--repo',REPO,
                        '--name',f'ceph-runtime-{args.run}','--dir',str(root/'runtime')],check=True)
        result = json.loads((root/'accepted/deployment-receipt.json').read_text())
        observation_file = root/'runtime/ceph-health.json'
        observation = json.loads(observation_file.read_text()) if observation_file.exists() else None
        receipt = summarize(run, result, observation)
    if receipt['service'] not in customer['services']:
        raise ValueError('customer did not invite this service')
    customer['services'][receipt['service']] = receipt
    REGISTRY.write_text(json.dumps(data, indent=2)+'\n')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()

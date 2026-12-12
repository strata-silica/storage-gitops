"""Select reviewed supplier workflows; no Kubernetes authority lives here."""
import argparse
import json
from pathlib import Path
import re
import yaml

ROOT = Path(__file__).resolve().parents[2]


def plan(config, customer='all'):
    if config.get('owner') != 'strata-silica/storage-gitops':
        raise ValueError('supplier ownership required')
    result, seen = [], set()
    customers = config['customers']
    if customer != 'all' and customer not in {c['id'] for c in customers}:
        raise ValueError('customer has no reviewed supplier invitation')
    clusters=[c.get("clusterRef") for c in customers]
    if None in clusters or len(set(clusters))!=len(clusters):
        raise ValueError("each customer must have an explicit distinct cluster binding")
    for c in customers:
        if not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}',c['id']) or not c.get('invitation'):
            raise ValueError('invalid invitation')
        if customer not in ('all',c['id']): continue
        for r in c['releases']:
            key=(c['id'],r['id'])
            if key in seen: raise ValueError('duplicate customer release')
            seen.add(key)
            inputs=r['inputs']
            if r['workflow']=='storage-static-release.yml':
                if (inputs.get('mode')!='reconcile' or inputs.get('execute')!='true'
                    or set(inputs)!={'mode','execute','contract'}
                    or inputs['contract']!='contracts/releases/main-domain/'+r['id']+'.yaml'):
                    raise ValueError('static reconcile must reuse accepted state')
            elif r['workflow']=='ceph-static-release.yml':
                if inputs!={'release':r['id'],'action':'reconcile','execute':'true'}:
                    raise ValueError('Ceph reconcile must use its reviewed promoted digest')
            else: raise ValueError('unreviewed supplier workflow')
            contract_path=inputs['contract'] if r['workflow']=='storage-static-release.yml' else 'contracts/releases/ceph/'+r['id']+'.yaml'
            contract=yaml.safe_load((ROOT/contract_path).read_text())
            if contract['spec']['target'].get('cluster')!=c['clusterRef']:
                raise ValueError('workflow target differs from invited customer binding')
            result.append({'customer':c['id'],'release':r['id'],'workflow':r['workflow'],
                           'inputs':json.dumps(inputs,separators=(',',':'))})
    if not result: raise ValueError('empty supplier installation')
    return {'include':result}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--customer',default='all');a=p.parse_args()
    print(json.dumps(plan(json.loads((ROOT/'customers/reconcile.json').read_text()),a.customer),separators=(',',':')))

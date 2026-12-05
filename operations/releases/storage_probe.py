#!/usr/bin/env python3
"""Opt-in real PVC persistence probe using only a new, uniquely named namespace.

Checks same-node Pod replacement, Delete reclamation and Retain preservation.
This is not a cross-node, disk quota, secure erase, snapshot or HA test.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import time
import uuid


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--context', required=True)
    p.add_argument('--storage-class', required=True)
    p.add_argument('--image', required=True, help='Pinned small POSIX test image')
    p.add_argument('--local-lab-root', type=Path, required=True,
                   help='Explicit local path used to verify this probe volume removal on its node')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    if '@sha256:' not in args.image:
        p.error('probe image must be immutable')
    result = {'kind': 'StorageFunctionalProbe', 'apiVersion': 'storage.gitops.pillars.dev/v1alpha1',
              'startedAt': dt.datetime.now(dt.timezone.utc).isoformat(), 'storageClass': args.storage_class,
              'scope': 'same-node-local-path', 'tests': [],
              'notVerified': ['Ceph', 'cross-node-remount', 'node-failure', 'HA', 'snapshot', 'backup',
                              'physical-capacity-enforcement', 'secure-erase']}

    def command(argv, obj=None):
        r = subprocess.run(['kubectl', '--context', args.context, *argv],
                           input=json.dumps(obj) if obj else None, capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise RuntimeError('kubectl probe operation failed: '+argv[0])
        return r.stdout

    def get(kind, name, namespace=None):
        argv = ['get', kind, name, '-o', 'json']
        if namespace:
            argv += ['-n', namespace]
        return json.loads(command(argv))

    def wait(check):
        deadline = time.monotonic()+90
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(1)
        raise RuntimeError('probe condition timed out')

    def ref(obj):
        m = obj['metadata']
        return {key: m.get(key) for key in ('name', 'namespace', 'uid', 'resourceVersion')}

    try:
        source_class = get('storageclass', args.storage_class)
        if source_class['reclaimPolicy'] != 'Delete':
            raise RuntimeError('primary probe requires an explicit Delete storage class')
        result['expansion'] = {'advertised': source_class.get('allowVolumeExpansion', False), 'tested': False}
        for policy in ('Delete', 'Retain'):
            ns = 'storage-probe-'+uuid.uuid4().hex[:12]
            storage_class = args.storage_class
            if policy == 'Retain':
                storage_class = ns+'-retain'
                fixture = {key: source_class[key] for key in ('apiVersion','kind','provisioner','volumeBindingMode')}
                fixture.update(metadata={'name': storage_class, 'labels': {'storage.gitops.pillars.dev/probe': ns}},
                               reclaimPolicy='Retain', parameters=source_class.get('parameters', {}))
                command(['create','-f','-'], fixture)
            command(['create','-f','-'], {'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns,
                    'labels':{'storage.gitops.pillars.dev/probe':ns}}})
            command(['create','-f','-'], {'apiVersion':'v1','kind':'ResourceQuota','metadata':{'name':'scratch','namespace':ns},
                    'spec':{'hard':{'requests.storage':'64Mi','persistentvolumeclaims':'1'}}})
            command(['create','-f','-'], {'apiVersion':'v1','kind':'PersistentVolumeClaim',
                    'metadata':{'name':'marker','namespace':ns},
                    'spec':{'accessModes':['ReadWriteOnce'],'storageClassName':storage_class,
                            'resources':{'requests':{'storage':'16Mi'}}}})
            marker = secrets.token_hex(32)
            expected = hashlib.sha256(marker.encode()).hexdigest()
            script = ('set -eu; if [ "$MODE" = WRITE ]; then test ! -e /data/marker; '
                      'printf %s "$MARKER" > /data/marker; sync; fi; '
                      'test "$(sha256sum /data/marker | cut -d\" \" -f1)" = "$EXPECTED_SHA"; '
                      'exec sleep 86400')
            deploy = {'apiVersion':'apps/v1','kind':'Deployment','metadata':{'name':'marker','namespace':ns},
                      'spec':{'replicas':1,'selector':{'matchLabels':{'app':'storage-marker'}},
                              'template':{'metadata':{'labels':{'app':'storage-marker'}},
                                          'spec':{'containers':[{'name':'marker','image':args.image,
                                                                'command':['sh','-c',script],
                                                                'env':[{'name':'MODE','value':'WRITE'},
                                                                       {'name':'MARKER','value':marker},
                                                                       {'name':'EXPECTED_SHA','value':expected}],
                                                                'resources':{'requests':{'cpu':'1m','memory':'4Mi'},
                                                                             'limits':{'memory':'24Mi'}},
                                                                'volumeMounts':[{'name':'data','mountPath':'/data'}]}],
                                                  'terminationGracePeriodSeconds':1,
                                                  'volumes':[{'name':'data','persistentVolumeClaim':{'claimName':'marker'}}]}}}}
            command(['create','-f','-'],deploy)
            command(['rollout','status','deployment/marker','-n',ns,'--timeout=90s'])
            pods = json.loads(command(['get','pods','-n',ns,'-l','app=storage-marker','-o','json']))['items']
            first = pods[0]
            pvc = get('pvc','marker',ns); pv = get('pv',pvc['spec']['volumeName'])
            volume_path = Path((pv['spec'].get('hostPath') or pv['spec'].get('local'))['path'])
            if (not volume_path.resolve().is_relative_to(args.local_lab_root.resolve())
                    or volume_path.resolve() == args.local_lab_root.resolve()
                    or pvc['metadata']['uid'] not in volume_path.name):
                raise RuntimeError('probe volume path is outside explicit lab root')
            if not (volume_path/'marker').exists():
                raise RuntimeError('run the local-path probe on the actual storage node')
            command(['scale','deployment/marker','-n',ns,'--replicas=0'])
            wait(lambda: not json.loads(command(['get','pods','-n',ns,'-l','app=storage-marker','-o','json']))['items'])
            # Replacement template has neither the original marker nor a write code path selected.
            env = deploy['spec']['template']['spec']['containers'][0]['env']
            env[:] = [{'name':'MODE','value':'VERIFY_ONLY'}, {'name':'EXPECTED_SHA','value':expected}]
            command(['patch','deployment','marker','-n',ns,'--type=merge','-p',json.dumps({'spec':{
                    'replicas':1,'template':deploy['spec']['template']}})])
            command(['rollout','status','deployment/marker','-n',ns,'--timeout=90s'])
            second = json.loads(command(['get','pods','-n',ns,'-l','app=storage-marker','-o','json']))['items'][0]
            if first['metadata']['uid'] == second['metadata']['uid'] or first['spec']['nodeName'] != second['spec']['nodeName']:
                raise RuntimeError('replacement must be a new Pod on the same local storage node')
            actual = command(['exec','-n',ns,second['metadata']['name'],'--','sha256sum','/data/marker']).split()[0]
            if actual != expected:
                raise RuntimeError('persistent marker SHA mismatch')
            if policy == 'Delete' and result['expansion']['advertised']:
                command(['patch','pvc','marker','-n',ns,'--type=merge','-p',
                         json.dumps({'spec':{'resources':{'requests':{'storage':'32Mi'}}}})])
                deadline = time.monotonic()+15
                capacity = None
                while time.monotonic() < deadline:
                    capacity = get('pvc','marker',ns).get('status',{}).get('capacity',{}).get('storage')
                    if capacity == '32Mi':
                        break
                    time.sleep(1)
                result['expansion'].update(tested=True, requestAccepted=True, requestedCapacity='32Mi',
                                           observedCapacity=capacity,
                                           outcome='api-capacity-updated' if capacity=='32Mi' else 'not-converged-within-15s',
                                           physicalCapacityVerified=False)
                if capacity != '32Mi':
                    result['notVerified'].append('expansion-convergence')
            command(['scale','deployment/marker','-n',ns,'--replicas=0'])
            wait(lambda: not json.loads(command(['get','pods','-n',ns,'-l','app=storage-marker','-o','json']))['items'])
            command(['delete','pvc','marker','-n',ns,'--wait=true','--timeout=60s'])
            wait(lambda: get('resourcequota','scratch',ns).get('status',{}).get('used',{}).get('requests.storage') == '0')
            if policy == 'Delete':
                wait(lambda: not command(['get','pv',pv['metadata']['name'],'--ignore-not-found','-o','name']).strip())
                wait(lambda: not volume_path.exists())
                reclamation = 'PVC/PV and helper-managed probe directory removed; not secure erase'
            else:
                wait(lambda: get('pv',pv['metadata']['name']).get('status',{}).get('phase') == 'Released')
                if hashlib.sha256((volume_path/'marker').read_bytes()).hexdigest() != expected:
                    raise RuntimeError('Retain did not preserve original marker')
                reclamation = 'PVC removed; PV Released and original marker retained'
            row = {'policy':policy,'namespace':ns,'pvc':ref(pvc),'pv':ref(pv),
                   'firstPod':ref(first),'replacementPod':ref(second),'node':second['spec']['nodeName'],
                   'markerSHA256':expected,'verifiedWithoutRewrite':True,'quotaReleased':True,
                   'reclamation':reclamation}
            command(['delete','namespace',ns,'--wait=true','--timeout=60s'])
            if policy == 'Retain':
                # Explicit cleanup of this probe's own random scratch volume, after proving Retain.
                import shutil
                shutil.rmtree(volume_path)
                command(['delete','pv',pv['metadata']['name'],'--wait=true','--timeout=60s'])
                command(['delete','storageclass',storage_class])
                row['cleanup'] = 'explicit scratch data/PV/fixture StorageClass cleanup after Retain verification'
            row['namespaceDeleted'] = True
            result['tests'].append(row)
        result['outcome'] = 'passed'
    except Exception as error:
        result.update(outcome='failed', errorType=type(error).__name__, reason=str(error))
    result['finishedAt'] = dt.datetime.now(dt.timezone.utc).isoformat()
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result))
    return 0 if result['outcome']=='passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())

"""One exact, default-closed retired Helm ownership transition; never apply spec."""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import os
import re
import sys
from pathlib import Path
import yaml
from ssa_executor import Executor, Rejected, load_archive
from writer_fence import optional_hold

POLICY = Path(__file__).with_name('osd_memory_ownership_policy.json')
CONTRACT = Path(__file__).parents[2] / 'contracts/releases/ceph/rook-ceph-cluster.yaml'
MANAGER = 're8ch-release/rook-ceph-cluster'
KEY = 'osd-memory-ownership-retirement.json'
CM = 'ssa-state-rook-ceph-cluster'
NAMESPACE = 'rook-ceph'
REFERENCE = 'registry.re8ch.com/functions-shared/ceph-release-rook-ceph-cluster'
SIGNER = 'https://github.com/strata-silica/storage-gitops/.github/workflows/ceph-shadow-compile.yml@refs/heads/main'
WORKFLOW = 'strata-silica/storage-gitops/.github/workflows/ceph-static-release.yml@refs/heads/main'
LEAVES = ('f:requests', 'f:limits')


def compact(v):
    return json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def sha(v):
    return hashlib.sha256(compact(v).encode()).hexdigest()


def check(value, message):
    if not value:
        raise Rejected(message)


def guard_source(command):
    check(os.environ.get('GITHUB_REPOSITORY') == 'strata-silica/storage-gitops' and
          os.environ.get('GITHUB_REF') == 'refs/heads/main' and
          os.environ.get('GITHUB_WORKFLOW_REF') == WORKFLOW and
          os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch' and
          os.environ.get('EXECUTOR_AUDIENCE') == 'https://kube-api.re8ch.com/release-executor-ceph-runtime',
          'unexpected retirement execution context')
    source = os.environ.get('GITHUB_SHA', '')
    check(re.fullmatch('[a-f0-9]{40}', source) and
          command(['git', 'rev-parse', 'HEAD']).stdout.strip() == source,
          'retirement source differs from reviewed main execution')
    return source


def verify_bundle(command, directory, policy):
    # Pin both certificate identity and the actual building source, never promotion SHA.
    command(['cosign', 'verify', '--certificate-identity', SIGNER,
             '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com',
             '--certificate-github-workflow-sha', policy['bundleBuildSource'],
             REFERENCE + '@' + policy['bundleDigest']], timeout=120)
    manifest, objects = load_archive(directory / 'release.bundle')
    from unified_bundle import canonical, digest
    check(digest((directory / 'release.bundle').read_bytes()) == policy['payloadDigest'],
          'approved bundle payload bytes changed')
    for key in ('contractDigest', 'renderedDigest'):
        check(manifest.get(key) == policy[key], 'approved bundle binding changed')
    check(digest(canonical(yaml.safe_load(CONTRACT.read_text()))) == policy['contractDigest'],
          'reviewed contract changed')
    matches = [o for o in objects if o.get('apiVersion') == 'ceph.rook.io/v1' and
               o.get('kind') == 'CephCluster' and o.get('metadata', {}).get('name') == 'rook-ceph' and
               o['metadata'].get('namespace') == NAMESPACE]
    check(len(matches) == 1 and matches[0]['spec']['resources']['osd']['requests']['memory'] == '4Gi' and
          matches[0]['spec']['resources']['osd']['limits']['memory'] == '5Gi',
          'approved OSD budget missing')


def expected_retirement(live, policy):
    check(live.get('apiVersion') == 'ceph.rook.io/v1' and live.get('kind') == 'CephCluster' and
          live.get('metadata', {}).get('name') == 'rook-ceph' and live['metadata'].get('namespace') == NAMESPACE,
          'unexpected retirement object')
    meta = live['metadata']
    check(hashlib.sha256(meta['uid'].encode()).hexdigest() == policy['objectUIDSha256'] and
          isinstance(meta.get('resourceVersion'), str) and bool(meta['resourceVersion']) and
          sha(live['spec']) == policy['originalSpecSha256'], 'retirement UID or original spec changed')
    entries = meta.get('managedFields', [])
    matches = [i for i,e in enumerate(entries) if e.get('manager') == 'helm' and e.get('operation') == 'Update']
    check(len(matches) == 1, 'expected one legacy Helm Update entry')
    index = matches[0]; entry = entries[index]
    check(entry.get('apiVersion') == 'ceph.rook.io/v1' and entry.get('fieldsType') == 'FieldsV1' and
          sha(entry) == policy['legacyEntrySha256'], 'legacy ownership snapshot changed')
    owners = [e for e in entries if e.get('manager') == MANAGER and e.get('operation') == 'Apply' and
              e.get('apiVersion') == 'ceph.rook.io/v1' and not e.get('subresource')]
    check(len(owners) == 1, 'expected existing release Apply ownership')
    after = copy.deepcopy(entries)
    for branch in LEAVES:
        check(owners[0]['fieldsV1']['f:spec']['f:resources']['f:osd'][branch]['f:memory'] == {},
              'existing release does not own memory leaf')
        parent = after[index]['fieldsV1']['f:spec']['f:resources']['f:osd'][branch]
        check(parent.get('f:memory') == {}, 'legacy memory leaf missing')
        del parent['f:memory']
        # Exactly these two modified parent paths may normalize sole-parent ownership.
        if parent == {'.': {}}:
            parent.clear()
    patch = [{'op':'test','path':'/metadata/uid','value':meta['uid']},
             {'op':'test','path':'/metadata/resourceVersion','value':meta['resourceVersion']},
             {'op':'test','path':'/spec','value':live['spec']},
             {'op':'test','path':'/metadata/managedFields','value':entries}]
    patch += [{'op':'remove','path':f'/metadata/managedFields/{index}/fieldsV1/f:spec/f:resources/f:osd/{branch}/f:memory'}
              for branch in LEAVES]
    return patch, after


def identity(live):
    metadata = {k:v for k,v in live['metadata'].items()
                if k not in {'resourceVersion','generation','managedFields'}}
    return {'uidSha256': hashlib.sha256(live['metadata']['uid'].encode()).hexdigest(),
            'specSha256': sha(live['spec']), 'metadataSha256':sha(metadata), 'ownersSha256': sha(live['metadata'].get('managedFields', []))}


def verify_retired(live, policy):
    """Readback must prove the fixed old entry lost exactly these two leaves."""
    check(identity(live)['uidSha256'] == policy['objectUIDSha256'] and
          sha(live['spec']) == policy['originalSpecSha256'], 'retired object identity changed')
    entries=live['metadata']['managedFields']
    legacy=[e for e in entries if e.get('manager')=='helm' and e.get('operation')=='Update']
    release=[e for e in entries if e.get('manager')==MANAGER and e.get('operation')=='Apply' and
             e.get('apiVersion')=='ceph.rook.io/v1' and not e.get('subresource')]
    check(len(legacy)==len(release)==1, 'retirement owners changed')
    reconstructed=copy.deepcopy(legacy[0])
    for branch in LEAVES:
        parent=reconstructed['fieldsV1']['f:spec']['f:resources']['f:osd'][branch]
        check('f:memory' not in parent and
              release[0]['fieldsV1']['f:spec']['f:resources']['f:osd'][branch]['f:memory']=={},
              'retirement leaf ownership not transferred')
        # The original reviewed Helm parents have explicit parent ownership.
        parent['f:memory']={};parent['.']={}
    check(sha(reconstructed)==policy['legacyEntrySha256'], 'retired legacy entry exceeds approved subtraction')


def validate_journal(value, binding, policy):
    check(isinstance(value,dict) and set(value)=={'binding','before','after','phase','snapshotResourceVersion'} and
          value['binding']==binding and value['phase'] in {'pending','unknown','complete'} and
          isinstance(value['snapshotResourceVersion'],str) and value['snapshotResourceVersion'].isdigit(),
          'existing retirement belongs to a different reviewed source or protocol')
    for key in ('before','after'):
        fingerprint=value[key]
        check(isinstance(fingerprint,dict) and set(fingerprint)=={'uidSha256','specSha256','metadataSha256','ownersSha256'} and
              all(isinstance(v,str) and re.fullmatch('[a-f0-9]{64}',v) for v in fingerprint.values()) and
              fingerprint['uidSha256']==policy['objectUIDSha256'] and
              fingerprint['specSha256']==policy['originalSpecSha256'], 'invalid retirement snapshot identity')
    check(value['before']['metadataSha256']==value['after']['metadataSha256'] and
          value['before']['ownersSha256']!=value['after']['ownersSha256'], 'journal does not describe ownership-only change')


class Retirement:
    def __init__(self, command, policy):
        self.command, self.policy = command, policy

    def read(self, resource, name):
        return json.loads(self.command(['kubectl','get',resource,name,'-n',NAMESPACE,
                                       '--show-managed-fields=true','-o','json']).stdout)

    def persist(self, cm, journal):
        data = cm.get('data') or {}
        patch = [{'op':'test','path':'/metadata/uid','value':cm['metadata']['uid']},
                 {'op':'test','path':'/metadata/resourceVersion','value':cm['metadata']['resourceVersion']}]
        if 'data' not in cm or cm['data'] is None:
            patch += [{'op':'add','path':'/data','value':{KEY:compact(journal)}}]
        else:
            patch += [{'op':'add','path':'/data/'+KEY,'value':compact(journal)}]
        self.command(['kubectl','patch','configmap',CM,'-n',NAMESPACE,'--type=json',
                      '--field-manager='+MANAGER,'-p',compact(patch),'-o','json'])
        current = self.read('configmap', CM)
        check(current.get('data', {}).get(KEY) == compact(journal), 'journal readback differs')
        check({k:v for k,v in current.get('data', {}).items() if k != KEY} ==
              {k:v for k,v in data.items() if k != KEY}, 'unrelated release state changed')
        return current

    def patch(self, patch, dry_run):
        args = ['kubectl','patch','cephcluster','rook-ceph','-n',NAMESPACE,'--type=json',
                '--field-manager='+MANAGER,'-p',compact(patch),'-o','json','--show-managed-fields=true']
        if dry_run:
            args.append('--dry-run=server')
        return json.loads(self.command(args).stdout)

    def run(self, *, execute=False, source):
        check(not execute or self.policy['executionApproved'] is True, 'production ownership exception is not approved')
        live = self.read('cephcluster', 'rook-ceph')
        cm = self.read('configmap', CM)
        bound = {'policySha256':sha(self.policy), 'bundleDigest':self.policy['bundleDigest'],
                 'sourceSHA':source, 'protocol':'exact-osd-memory-retirement-v1'}
        existing = json.loads(cm.get('data', {}).get(KEY, 'null'))
        if existing is not None:
            validate_journal(existing, bound, self.policy)
            current = identity(live)
            if current == existing['after']:
                verify_retired(live, self.policy)
                check(existing.get('phase') in {'pending','unknown','complete'}, 'invalid retirement journal phase')
                if not execute:
                    tests = [{'op':'test','path':'/metadata/uid','value':live['metadata']['uid']},
                             {'op':'test','path':'/metadata/resourceVersion','value':live['metadata']['resourceVersion']},
                             {'op':'test','path':'/spec','value':live['spec']},
                             {'op':'test','path':'/metadata/managedFields','value':live['metadata']['managedFields']}]
                    check(identity(self.patch(tests, True)) == current,
                          'completed retirement preview changed object')
                    return {'outcome':'dry-run','health':'unknown','application':'none'}
                if execute and existing['phase'] != 'complete':
                    self.persist(cm, {**existing,'phase':'complete'})
                return {'outcome':'retired', 'health':'unknown', 'application':'metadata-only'}
            check(existing.get('phase') in {'pending','unknown'} and current == existing['before'],
                  'retirement outcome requires review')
            check(not execute, 'retirement before-state requires review; unknown requests are never replayed')
        patch, owners = expected_retirement(live, self.policy)
        projected = self.patch(patch, True)
        expected = {**identity(live), 'ownersSha256':sha(owners)}
        check(identity(projected) == expected and projected['spec'] == live['spec'] and
              projected['metadata']['managedFields'] == owners, 'dry-run changes exceed two ownership leaves')
        # Verify dry-run did not itself persist ownership; bind fresh RV to exact snapshot.
        check(identity(self.read('cephcluster','rook-ceph')) == identity(live), 'object changed during retirement preview')
        if not execute:
            return {'outcome':'dry-run','health':'unknown','application':'none'}
        journal = {'binding':bound,'before':identity(live),'after':expected,'phase':'pending',
                   'snapshotResourceVersion':live['metadata']['resourceVersion']}
        cm = self.persist(cm, journal)  # Pre-effect durable state is mandatory.
        try:
            self.patch(patch, False)
            readback=self.read('cephcluster','rook-ceph')
            check(identity(readback) == expected, 'ownership readback differs')
            verify_retired(readback, self.policy)
        except Exception:
            # A transport failure is never proof of no effect or permission to replay.
            self.persist(cm, {**journal,'phase':'unknown'})
            raise Rejected('retirement outcome unknown; inspect durable journal') from None
        self.persist(cm, {**journal,'phase':'complete'})
        return {'outcome':'retired','health':'unknown','application':'metadata-only'}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--bundle-dir',type=Path,required=True)
    args=parser.parse_args(); policy=json.loads(POLICY.read_text())
    execute=os.environ.get('EXECUTE') == 'true'
    check(not execute or policy['executionApproved'] is True, 'production ownership exception is not approved')
    executor=Executor()
    source=guard_source(executor.command)
    verify_bundle(executor.command,args.bundle_dir,policy)
    with optional_hold(executor.command, observe_only=not execute):
        result=Retirement(executor.command,policy).run(execute=execute,source=source)
    print(compact({'requestedMode':'execute' if execute else 'observe', **result}))


if __name__=='__main__':
    try:
        main()
    except Exception:
        print(compact({'requestedMode':'execute' if os.environ.get('EXECUTE')=='true' else 'observe',
                       'outcome':'failed','health':'unknown','application':'unknown'}))
        sys.exit(1)

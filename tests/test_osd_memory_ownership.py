"""Exact ownership retirement, including durable crash/recovery boundaries."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest
import yaml

ROOT=Path(__file__).parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import osd_memory_ownership as m

REVIEWED_POLICY = {
    'version': 1, 'executionApproved': True,
    'objectUIDSha256': 'f9f018b81c74b59244b07cdf4311c7df4bc5646d9f0c85ae878c46a0e0a3d2e2',
    'originalSpecSha256': '953700b21b62fa4a014bd6c58e0c1327fce393f7c63703ee01123ab432ae20e1',
    'legacyEntrySha256': '4703836013fe9c808bf8f03cca174d8a20d4f9f2325fbc84dd8be56b7ae37d65',
    'bundleDigest': 'sha256:142e83819c1b24948931d444f8381d4ed1344501ce73a320ae7d9a06add63345',
    'bundleBuildSource': 'a498de23e6255560542ae0a0afece1c52a92a9ca',
    'contractDigest': 'sha256:fa5cf1fea56b1b3149e78bcd658f163fa4a8fc6329fa11ecc60814474d44e9d0',
    'payloadDigest': 'sha256:7c9e07bd30b34748d730ffc0fb44054269e2cf23a97eaafbc3cf7e39e1096f90',
    'renderedDigest': 'sha256:fdccada0f710e6659566907aa393a5b81245d13bcb76f6341b486ad4961d21e8',
}


def test_review_enables_only_the_fixed_policy_and_preserves_all_other_hashes():
    assert json.loads(m.POLICY.read_text()) == REVIEWED_POLICY


def fixture():
    owned={'f:spec':{'f:resources':{'f:osd':{'f:requests':{'f:cpu':{},'f:memory':{}},'f:limits':{'f:memory':{}}}}}}
    legacy=copy.deepcopy(owned);legacy['f:spec']['f:resources']['f:osd']['f:limits']['.']={}
    legacy['f:spec']['f:resources']['f:osd']['f:requests']['.']={}
    live={'apiVersion':'ceph.rook.io/v1','kind':'CephCluster','metadata':{'name':'rook-ceph','namespace':'rook-ceph',
        'uid':'fake-ceph-uid','resourceVersion':'5','managedFields':[
            {'manager':m.MANAGER,'operation':'Apply','apiVersion':'ceph.rook.io/v1','fieldsType':'FieldsV1','fieldsV1':owned},
            {'manager':'helm','operation':'Update','apiVersion':'ceph.rook.io/v1','fieldsType':'FieldsV1','fieldsV1':legacy},
            {'manager':'rook','operation':'Update','apiVersion':'ceph.rook.io/v1','fieldsType':'FieldsV1',
             'fieldsV1':{'f:status':{'f:health':{}}},'subresource':'status'}]},
        'spec':{'sentinel':'unchanged','resources':{'osd':{'requests':{'cpu':'250m','memory':'2Gi'},'limits':{'memory':'2300Mi'}}}}}
    p=json.loads(m.POLICY.read_text());p.update(executionApproved=True,objectUIDSha256=hashlib.sha256(b'fake-ceph-uid').hexdigest(),
        originalSpecSha256=m.sha(live['spec']),legacyEntrySha256=m.sha(live['metadata']['managedFields'][1]))
    return live,p


def apply_patch(obj, patch):
    obj=copy.deepcopy(obj)
    for op in patch:
        tokens=op['path'][1:].split('/'); parent=obj
        for token in tokens[:-1]:parent=parent[int(token)] if isinstance(parent,list) else parent[token]
        key=int(tokens[-1]) if isinstance(parent,list) else tokens[-1]
        if op['op']=='test':
            if parent[key]!=op['value']:raise m.Rejected('CAS failed')
        elif op['op']=='remove':del parent[key]
        else:parent[key]=copy.deepcopy(op['value'])
    return obj


class API:
    def __init__(self, live):
        self.live=copy.deepcopy(live);self.cm={'metadata':{'name':m.CM,'namespace':m.NAMESPACE,'uid':'cm-uid','resourceVersion':'9'},
          'data':{'accepted-state.json':'preserve-accepted','last-result.json':'preserve-failed-result'}}
        self.effects=[];self.failure=None
    def __call__(self, argv, stdin=None, **kwargs):
        resource=argv[2]
        obj=self.cm if resource=='configmap' else self.live
        if argv[1]=='get':return subprocess.CompletedProcess(argv,0,json.dumps(obj),'')
        assert argv[1]=='patch' and '--force-conflicts' not in argv
        patch=json.loads(argv[argv.index('-p')+1]);dry='--dry-run=server' in argv
        if self.failure=='journal-before' and resource=='configmap':raise m.Rejected('journal unavailable')
        updated=apply_patch(obj,patch)
        if resource!='configmap':
            # API's exact FieldsV1 sole-parent normalization at only these two nodes.
            for entry in updated['metadata']['managedFields']:
                if entry['manager']=='helm':
                    for branch in m.LEAVES:
                        node=entry['fieldsV1']['f:spec']['f:resources']['f:osd'][branch]
                        if node=={'.':{}}:node.clear()
        if not dry:
            if self.failure=='effect-before' and resource!='configmap':
                self.failure=None;raise m.Rejected('lost before effect')
            updated['metadata']['resourceVersion']=str(int(obj['metadata']['resourceVersion'])+1)
            if resource=='configmap':self.cm=updated
            else:self.live=updated
            self.effects.append(resource)
            if self.failure=='effect-after' and resource!='configmap':
                self.failure=None;raise m.Rejected('lost after effect')
            if self.failure=='pending-after' and resource=='configmap' and json.loads(updated['data'][m.KEY])['phase']=='pending':
                self.failure=None;raise m.Rejected('lost pending response')
            if self.failure=='complete-after' and resource=='configmap' and json.loads(updated['data'][m.KEY])['phase']=='complete':
                self.failure=None;raise m.Rejected('lost complete response')
        return subprocess.CompletedProcess(argv,0,json.dumps(updated),'')


def test_default_off_and_no_effect_preview():
    live,p=fixture();api=API(live);p['executionApproved']=False;r=m.Retirement(api,p)
    assert r.run(source='a'*40)['outcome']=='dry-run'
    assert api.live==live and api.effects==[]
    with pytest.raises(m.Rejected,match='not approved'):r.run(execute=True,source='a'*40)
    assert not api.effects


def test_only_two_ownership_leaves_and_durable_state_preserved():
    live,p=fixture();api=API(live);r=m.Retirement(api,p)
    result=r.run(execute=True,source='a'*40)
    assert result=={'outcome':'retired','health':'unknown','application':'metadata-only'}
    assert api.live['spec']==live['spec']
    assert api.live['metadata']['managedFields'][::2]==live['metadata']['managedFields'][::2]
    assert api.effects==['configmap','cephcluster','configmap']
    assert api.cm['data']['accepted-state.json']=='preserve-accepted'
    assert api.cm['data']['last-result.json']=='preserve-failed-result'
    assert json.loads(api.cm['data'][m.KEY])['phase']=='complete'
    before=len(api.effects);r.run(execute=True,source='a'*40)
    assert len(api.effects)==before  # Already done is acknowledged without replay.
    assert r.run(source='a'*40)['outcome']=='dry-run'
    assert len(api.effects)==before


@pytest.mark.parametrize('which',['uid','spec','legacy','duplicate','release-not-owner','other-kind'])
def test_changed_snapshot_never_writes(which):
    live,p=fixture()
    if which=='uid':live['metadata']['uid']='other'
    if which=='spec':live['spec']['sentinel']='changed'
    if which=='legacy':live['metadata']['managedFields'][1]['time']='new'
    if which=='duplicate':live['metadata']['managedFields'].append(copy.deepcopy(live['metadata']['managedFields'][1]))
    if which=='release-not-owner':del live['metadata']['managedFields'][0]['fieldsV1']['f:spec']['f:resources']['f:osd']['f:limits']['f:memory']
    if which=='other-kind':live['kind']='Other'
    api=API(live)
    with pytest.raises((m.Rejected,KeyError)):m.Retirement(api,p).run(execute=True,source='a'*40)
    assert not api.effects


def test_journal_persistence_failure_prevents_effect():
    live,p=fixture();api=API(live);api.failure='journal-before'
    with pytest.raises(m.Rejected):m.Retirement(api,p).run(execute=True,source='a'*40)
    assert api.live==live and api.effects==[]


@pytest.mark.parametrize('failure',['pending-after','effect-before','effect-after','complete-after'])
def test_lost_response_recovery_never_confuses_ownership_with_unchanged_spec(failure):
    live,p=fixture();api=API(live);api.failure=failure;r=m.Retirement(api,p)
    with pytest.raises(m.Rejected):r.run(execute=True,source='a'*40)
    assert api.live['spec']==live['spec']
    expected_effects=0 if failure in {'pending-after','effect-before'} else 1
    assert api.effects.count('cephcluster')==expected_effects
    if failure in {'pending-after','effect-before'}:
        with pytest.raises(m.Rejected,match='before-state requires review'):
            r.run(execute=True,source='a'*40)
        assert api.effects.count('cephcluster')==0
        return
    r.run(execute=True,source='a'*40)
    assert api.effects.count('cephcluster')==1
    assert json.loads(api.cm['data'][m.KEY])['phase']=='complete'


def test_unknown_third_state_blocks_instead_of_replaying():
    live,p=fixture();api=API(live);api.failure='effect-after';r=m.Retirement(api,p)
    with pytest.raises(m.Rejected):r.run(execute=True,source='a'*40)
    api.live['metadata']['managedFields'][2]['time']='concurrent-controller-write'
    before=len(api.effects)
    with pytest.raises(m.Rejected,match='requires review'):r.run(execute=True,source='a'*40)
    assert len(api.effects)==before


def test_journal_from_another_source_cannot_be_consumed():
    live,p=fixture();api=API(live);r=m.Retirement(api,p);r.run(execute=True,source='a'*40)
    with pytest.raises(m.Rejected,match='different reviewed source'):r.run(execute=True,source='b'*40)


def test_preview_refuses_any_other_manager_change():
    live,p=fixture();api=API(live)
    def adversarial(argv,*a,**kw):
        result=api(argv,*a,**kw)
        if '--dry-run=server' in argv:
            value=json.loads(result.stdout);value['metadata']['managedFields'][2]['time']='changed'
            result.stdout=json.dumps(value)
        return result
    with pytest.raises(m.Rejected,match='exceed'):m.Retirement(adversarial,p).run(source='a'*40)
    assert not api.effects


def test_workflow_is_default_off_mutually_exclusive_and_uses_existing_identity():
    workflow=yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
    assert workflow.get('on',workflow.get(True))['workflow_dispatch']['inputs']['retire_osd_memory_ownership']['default'] is False
    for job in ('infra','accept'):assert '!inputs.retire_osd_memory_ownership' in workflow['jobs'][job]['if']
    assert workflow['jobs']['runtime']['needs']=='infra'
    job=workflow['jobs']['retire-osd-memory-ownership']
    assert job['environment']=='release-executor-ceph-runtime'
    text='\n'.join(s.get('run','') for s in job['steps'])
    assert 'ssa_executor.py' not in text and 'force' not in text.replace('force_objects','')
    assert '--bundle-dir' in text
    inputs=workflow.get('on',workflow.get(True))['workflow_dispatch']['inputs']
    assert inputs['execute']['default'] is False
    assert json.loads(m.POLICY.read_text())['executionApproved'] is True


@pytest.mark.parametrize('key,value', [('GITHUB_REF','refs/heads/feature'),('GITHUB_REPOSITORY','fork/storage-gitops'),
    ('GITHUB_WORKFLOW_REF','other'),('GITHUB_EVENT_NAME','pull_request'),('EXECUTOR_AUDIENCE','other'),('GITHUB_SHA','b'*40)])
def test_source_context_is_bound_to_existing_reviewed_main(monkeypatch,key,value):
    env={'GITHUB_REPOSITORY':'strata-silica/storage-gitops','GITHUB_REF':'refs/heads/main',
         'GITHUB_WORKFLOW_REF':m.WORKFLOW,'GITHUB_EVENT_NAME':'workflow_dispatch',
         'EXECUTOR_AUDIENCE':'https://kube-api.re8ch.com/release-executor-ceph-runtime','GITHUB_SHA':'a'*40}
    for k,v in env.items():monkeypatch.setenv(k,v)
    monkeypatch.setenv(key,value)
    command=lambda *a,**kw:subprocess.CompletedProcess(a,0,'a'*40+'\n','')
    with pytest.raises(m.Rejected):m.guard_source(command)


def test_signature_source_and_real_compile_archive_context_pins(monkeypatch,tmp_path):
    from unified_bundle import compile_bundle, canonical, digest
    p=json.loads(m.POLICY.read_text())
    obj={'apiVersion':'ceph.rook.io/v1','kind':'CephCluster','metadata':{'name':'rook-ceph','namespace':'rook-ceph'},
         'spec':{'resources':{'osd':{'requests':{'memory':'4Gi'},'limits':{'memory':'5Gi'}}}}}
    contract=yaml.safe_load(m.CONTRACT.read_text())
    contract['spec']['inventory']['digest']=digest(canonical(['ceph.rook.io/CephCluster/rook-ceph/rook-ceph']))
    archive,manifest=compile_bundle(contract,yaml.safe_dump(obj).encode())
    assert 'payloadDigest' not in manifest  # Digest is external metadata, never a tar member field.
    (tmp_path/'release.bundle').write_bytes(archive)
    contract_path=tmp_path/'contract.yaml';contract_path.write_text(yaml.safe_dump(contract))
    monkeypatch.setattr(m,'CONTRACT',contract_path)
    p.update(payloadDigest=digest(archive),contractDigest=manifest['contractDigest'],renderedDigest=manifest['renderedDigest'])
    calls=[]
    m.verify_bundle(lambda argv,**kw:calls.append(argv),tmp_path,p)
    assert calls==[['cosign','verify','--certificate-identity',m.SIGNER,'--certificate-oidc-issuer',
        'https://token.actions.githubusercontent.com','--certificate-github-workflow-sha',p['bundleBuildSource'],
        m.REFERENCE+'@'+p['bundleDigest']]]
    wrong=copy.deepcopy(p);wrong['payloadDigest']='sha256:'+'0'*64
    with pytest.raises(m.Rejected,match='payload bytes'):m.verify_bundle(lambda *a,**kw:None,tmp_path,wrong)
    wrong=copy.deepcopy(p);wrong['contractDigest']='sha256:'+'0'*64
    with pytest.raises(m.Rejected,match='binding changed'):m.verify_bundle(lambda *a,**kw:None,tmp_path,wrong)
    (tmp_path/'release.bundle').write_bytes(archive+b'trailing unapproved bytes')
    with pytest.raises(m.Rejected,match='payload bytes'):m.verify_bundle(lambda *a,**kw:None,tmp_path,p)


@pytest.mark.skipif(__import__('os').environ.get('RUN_LOCAL_OSD_RETIREMENT_API')!='true',
                    reason='requires explicit isolated desktop-linux kind fixture')
def test_real_local_api_metadata_only_lost_response_and_future_ssa():
    """Never uses host kubeconfig: this exact local kind container only."""
    container='codex-4140-handoff-control-plane'
    base=['docker','--context','desktop-linux','exec','-i',container,'kubectl']
    def raw(args,body=None,ok=True):
        result=subprocess.run(base+args,input=json.dumps(body) if body is not None else None,
                              text=True,capture_output=True,timeout=30)
        if ok and result.returncode:raise AssertionError(result.stderr)
        return result
    inspect=subprocess.run(['docker','--context','desktop-linux','inspect',container,'--format','{{.Config.Image}}'],
                           capture_output=True,text=True,check=True).stdout.strip()
    assert inspect=='kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed'
    # Never borrow a namespace/CRD owned by another local experiment.
    assert raw(['get','namespace','rook-ceph'],ok=False).returncode
    assert raw(['get','crd','cephclusters.ceph.rook.io'],ok=False).returncode
    crd={'apiVersion':'apiextensions.k8s.io/v1','kind':'CustomResourceDefinition',
      'metadata':{'name':'cephclusters.ceph.rook.io'},'spec':{'group':'ceph.rook.io','scope':'Namespaced',
      'names':{'plural':'cephclusters','singular':'cephcluster','kind':'CephCluster'},'versions':[
      {'name':'v1','served':True,'storage':True,'schema':{'openAPIV3Schema':{'type':'object','properties':{
       'spec':{'type':'object','properties':{'sentinel':{'type':'string'},'resources':{'type':'object',
       'additionalProperties':{'type':'object','properties':{'requests':{'type':'object','additionalProperties':{'type':'string'}},
       'limits':{'type':'object','additionalProperties':{'type':'string'}}}}}}}}}}}]}}
    raw(['create','namespace','rook-ceph']);raw(['create','-f','-'],crd)
    try:
        raw(['wait','--for=condition=Established','crd/cephclusters.ceph.rook.io','--timeout=20s'])
        template,_=fixture();obj={k:v for k,v in template.items() if k!='metadata'}
        obj['metadata']={'name':'rook-ceph','namespace':'rook-ceph'}
        raw(['create','--field-manager=helm','-f','-'],obj)
        raw(['apply','--server-side','--field-manager='+m.MANAGER,'-f','-'],obj)
        raw(['create','configmap',m.CM,'-n','rook-ceph','--from-literal=accepted-state.json=preserve-accepted',
             '--from-literal=last-result.json=preserve-failed'])
        def command(argv,stdin=None,**kw):
            result=raw(argv[1:],ok=False)
            if result.returncode:raise m.Rejected('local API rejected request')
            return result
        live=json.loads(raw(['get','cephcluster','rook-ceph','-n','rook-ceph','--show-managed-fields=true','-o','json']).stdout)
        p=json.loads(m.POLICY.read_text());p.update(executionApproved=True,
          objectUIDSha256=hashlib.sha256(live['metadata']['uid'].encode()).hexdigest(),originalSpecSha256=m.sha(live['spec']),
          legacyEntrySha256=m.sha(next(e for e in live['metadata']['managedFields'] if e['manager']=='helm')))
        r=m.Retirement(command,p);assert r.run(source='a'*40)['outcome']=='dry-run'
        assert r.read('cephcluster','rook-ceph')==live
        # Real API CAS refusal: stale RV and changed original values never alter ownership.
        patch,_=m.expected_retirement(live,p)
        for index in range(4):
            bad=copy.deepcopy(patch);bad[index]['value']='wrong' if index<2 else {}
            with pytest.raises(m.Rejected):r.patch(bad,True)
            assert r.read('cephcluster','rook-ceph')==live
        armed=[True]
        def lost_response(argv,*a,**kw):
            result=command(argv,*a,**kw)
            if argv[1:3]==['patch','cephcluster'] and '--dry-run=server' not in argv and armed[0]:
                armed[0]=False;raise m.Rejected('simulated response loss after real metadata effect')
            return result
        interrupted=m.Retirement(lost_response,p)
        with pytest.raises(m.Rejected):interrupted.run(execute=True,source='a'*40)
        assert json.loads(r.read('configmap',m.CM)['data'][m.KEY])['phase']=='unknown'
        after=r.read('cephcluster','rook-ceph');assert after['spec']==live['spec']
        assert interrupted.run(execute=True,source='a'*40)['outcome']=='retired'
        state=r.read('configmap',m.CM)['data']
        assert state['accepted-state.json']=='preserve-accepted' and state['last-result.json']=='preserve-failed'
        assert json.loads(state[m.KEY])['phase']=='complete'
        assert r.run(source='a'*40)['outcome']=='dry-run'
        for request,limit in [('4Gi','5Gi'),('4500Mi','6Gi')]:
            desired=copy.deepcopy(obj);desired['spec']['resources']['osd']['requests']['memory']=request
            desired['spec']['resources']['osd']['limits']['memory']=limit
            raw(['apply','--server-side','--field-manager='+m.MANAGER,'-f','-'],desired)
    finally:
        raw(['delete','namespace','rook-ceph','--wait=true','--timeout=30s'])
        raw(['delete','crd','cephclusters.ceph.rook.io','--wait=true','--timeout=30s'])


def test_unapproved_execution_never_acquires_writer_or_writes_journal(monkeypatch,tmp_path):
    policy=json.loads(m.POLICY.read_text());policy['executionApproved']=False
    policy_path=tmp_path/'closed-policy.json';policy_path.write_text(json.dumps(policy));monkeypatch.setattr(m,'POLICY',policy_path)
    monkeypatch.setattr(sys,'argv',['retirement','--bundle-dir',str(tmp_path)])
    monkeypatch.setenv('EXECUTE','true');monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL','shared-v1')
    monkeypatch.setattr(m,'guard_source',lambda command:'a'*40)
    monkeypatch.setattr(m,'verify_bundle',lambda *a:None)
    monkeypatch.setattr(m,'optional_hold',lambda *a,**kw:pytest.fail('unapproved policy must not claim the Lease'))
    monkeypatch.setattr(m.Retirement,'run',lambda *a,**kw:pytest.fail('unapproved execution must not read or mutate transaction'))
    with pytest.raises(m.Rejected,match='not approved'):m.main()


@pytest.mark.parametrize('override', [{},{'operation_id':'legacy'},{'release':'rook-ceph'},
    {'approved_digest':'other'},{'force_objects':'[]'},{'approval_ref':'other'},{'action':'reset'}])
def test_actual_workflow_input_guard_shell(override):
    import os
    workflow=yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
    steps=workflow['jobs']['retire-osd-memory-ownership']['steps']
    script=next(s['run'] for s in steps if s.get('name')=='Reject unrelated operation inputs')
    inputs={'action':'reconcile','operation_id':'','release':'','approved_digest':'','force_objects':'','approval_ref':''}
    inputs.update(override)
    result=subprocess.run(['bash','-euo','pipefail','-c',script],capture_output=True,text=True,
                          env={**os.environ,'INPUTS_JSON':json.dumps(inputs)})
    assert (result.returncode==0)==(override=={})


@pytest.mark.parametrize('change',['extra-key','phase','uid','spec','same-owners','rv'])
def test_corrupt_or_unbound_journal_never_grants_retirement(change):
    live,p=fixture();api=API(live);r=m.Retirement(api,p);r.run(execute=True,source='a'*40)
    journal=json.loads(api.cm['data'][m.KEY])
    if change=='extra-key':journal['arbitrary']=True
    if change=='phase':journal['phase']='healthy'
    if change=='uid':journal['after']['uidSha256']='0'*64
    if change=='spec':journal['after']['specSha256']='0'*64
    if change=='same-owners':journal['before']['ownersSha256']=journal['after']['ownersSha256']
    if change=='rv':journal['snapshotResourceVersion']='arbitrary'
    api.cm['data'][m.KEY]=m.compact(journal);before=len(api.effects)
    with pytest.raises(m.Rejected):r.run(execute=True,source='a'*40)
    assert len(api.effects)==before


def test_same_current_snapshot_cannot_turn_unretired_ownership_into_completed_journal():
    live,p=fixture();api=API(live);r=m.Retirement(api,p);r.run(execute=True,source='a'*40)
    # A malformed journal claiming old live state as "after" is not evidence of handoff.
    api.live=copy.deepcopy(live);journal=json.loads(api.cm['data'][m.KEY])
    journal['before']['ownersSha256']='0'*64;journal['after']=m.identity(live)
    api.cm['data'][m.KEY]=m.compact(journal);before=len(api.effects)
    with pytest.raises(m.Rejected):r.run(execute=True,source='a'*40)
    assert len(api.effects)==before


@pytest.mark.parametrize('old_arrives_first',[False,True])
def test_delayed_unknown_request_never_competes_with_a_replayed_metadata_request(old_arrives_first):
    live,p=fixture();api=API(live);delayed=[]
    def defer_effect(argv,*a,**kw):
        if argv[1:3]==['patch','cephcluster'] and '--dry-run=server' not in argv:
            delayed.append(copy.deepcopy(argv));raise m.Rejected('response unknown; original request is delayed')
        return api(argv,*a,**kw)
    r=m.Retirement(defer_effect,p)
    with pytest.raises(m.Rejected):r.run(execute=True,source='a'*40)
    assert len(delayed)==1 and api.effects.count('cephcluster')==0
    if old_arrives_first:api(delayed[0])
    else:
        with pytest.raises(m.Rejected,match='before-state requires review'):
            r.run(execute=True,source='a'*40)
        assert len(delayed)==1
        assert r.run(source='a'*40)['outcome']=='dry-run'  # No journal/effect write.
        api(delayed[0])
    assert r.run(execute=True,source='a'*40)['outcome']=='retired'
    assert len(delayed)==1 and api.effects.count('cephcluster')==1
    assert api.live['spec']==live['spec']
    assert json.loads(api.cm['data'][m.KEY])['phase']=='complete'


def test_actual_workflow_execute_mode_reaches_closed_policy_without_any_command_or_lease(tmp_path):
    import os
    import shutil
    workflow=yaml.safe_load((ROOT/'.github/workflows/ceph-static-release.yml').read_text())
    assert workflow['env']['EXECUTE']=='${{ inputs.execute }}'
    script=next(s['run'] for s in workflow['jobs']['retire-osd-memory-ownership']['steps']
                if 'osd_memory_ownership.py --bundle-dir' in s.get('run',''))
    # A copied actual helper keeps its production-relative false policy. Dependencies
    # come from the real source via PYTHONPATH, without adding a policy override CLI.
    fixture_root=tmp_path/'fixture';helper_dir=fixture_root/'operations/releases';helper_dir.mkdir(parents=True)
    shutil.copyfile(ROOT/'operations/releases/osd_memory_ownership.py',helper_dir/'osd_memory_ownership.py')
    closed=json.loads(m.POLICY.read_text());closed['executionApproved']=False
    policy_path=helper_dir/'osd_memory_ownership_policy.json';policy_path.write_text(json.dumps(closed))
    sentinel=tmp_path/'command-called';bindir=tmp_path/'bin';bindir.mkdir()
    for name in ('kubectl','cosign','git'):
        path=bindir/name;path.write_text('#!/bin/sh\ntouch "'+str(sentinel)+'"\nexit 77\n');path.chmod(0o755)
    env={**os.environ,'RUNNER_TEMP':str(tmp_path),'EXECUTE':'true','CLOUD_SSA_WRITER_PROTOCOL':'shared-v1',
         'GITHUB_REPOSITORY':'strata-silica/storage-gitops','GITHUB_REF':'refs/heads/main',
         'GITHUB_WORKFLOW_REF':m.WORKFLOW,'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_SHA':'a'*40,
         'EXECUTOR_AUDIENCE':'https://kube-api.re8ch.com/release-executor-ceph-runtime',
         'PYTHONPATH':str(ROOT/'operations/releases'),
         'PATH':str(bindir)+':'+str(Path(sys.executable).parent)+':'+os.environ['PATH']}
    result=subprocess.run(['bash','-euo','pipefail','-c',script],cwd=fixture_root,env=env,capture_output=True,text=True)
    assert result.returncode!=0 and not sentinel.exists()
    receipt=json.loads((tmp_path/'retirement-result.json').read_text())
    assert receipt=={'requestedMode':'execute','outcome':'failed','health':'unknown','application':'unknown'}
    # Positive control: valid GitHub context reaches the first command when only
    # this copied policy is opened. The sentinel returns 77 before any real call.
    policy_path.write_text(json.dumps({**closed,'executionApproved':True}))
    opened=subprocess.run(['bash','-euo','pipefail','-c',script],cwd=fixture_root,env=env,capture_output=True,text=True)
    assert opened.returncode!=0 and sentinel.exists()


@pytest.mark.parametrize('execute,protocol,expected_hold',[(False,'',False),(False,'shared-v1',False),
    (True,'',False),(True,'shared-v1',True)])
def test_main_uses_existing_optional_fence_without_activating_it(monkeypatch,tmp_path,execute,protocol,expected_hold):
    from contextlib import contextmanager
    import writer_fence
    p=json.loads(m.POLICY.read_text());p['executionApproved']=True
    path=tmp_path/'policy.json';path.write_text(json.dumps(p));monkeypatch.setattr(m,'POLICY',path)
    monkeypatch.setattr(sys,'argv',['retirement','--bundle-dir',str(tmp_path)])
    monkeypatch.setenv('EXECUTE','true' if execute else 'false');monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL',protocol)
    monkeypatch.setattr(m,'guard_source',lambda command:'a'*40);monkeypatch.setattr(m,'verify_bundle',lambda *a:None)
    held=[]
    @contextmanager
    def fence(command):
        held.append(True);yield
    monkeypatch.setattr(writer_fence,'hold',fence)
    calls=[]
    monkeypatch.setattr(m.Retirement,'run',lambda self,**kw:calls.append(kw) or {'outcome':'dry-run','health':'unknown','application':'none'})
    m.main()
    assert bool(held)==expected_hold
    assert calls==[{'execute':execute,'source':'a'*40}]


def test_unknown_writer_protocol_refuses_before_transaction(monkeypatch,tmp_path):
    monkeypatch.setattr(sys,'argv',['retirement','--bundle-dir',str(tmp_path)])
    monkeypatch.setenv('EXECUTE','false');monkeypatch.setenv('CLOUD_SSA_WRITER_PROTOCOL','unexpected')
    monkeypatch.setattr(m,'guard_source',lambda command:'a'*40);monkeypatch.setattr(m,'verify_bundle',lambda *a:None)
    monkeypatch.setattr(m.Retirement,'run',lambda *a,**kw:pytest.fail('unknown protocol cannot run'))
    with pytest.raises(ValueError,match='unsupported'):m.main()


def test_two_initial_snapshots_only_one_pending_claim_can_reach_metadata_effect():
    live,p=fixture();api=API(live);race=[True]
    def first_command(argv,*a,**kw):
        if argv[1:3]==['patch','configmap'] and race[0]:
            race[0]=False
            # A competing initial execution claims the same existing CM snapshot first.
            m.Retirement(api,p).run(execute=True,source='a'*40)
        return api(argv,*a,**kw)
    with pytest.raises(m.Rejected,match='CAS failed'):
        m.Retirement(first_command,p).run(execute=True,source='a'*40)
    assert api.effects.count('cephcluster')==1
    assert api.live['spec']==live['spec']
    assert json.loads(api.cm['data'][m.KEY])['phase']=='complete'
    assert api.cm['data']['accepted-state.json']=='preserve-accepted'

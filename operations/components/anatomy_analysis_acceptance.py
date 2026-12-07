import subprocess,json,time,pathlib,datetime,os
ns='runtime-anatomy-canary';root=pathlib.Path(os.environ.get('STORAGE_EVIDENCE_DIR','.'));root.mkdir(parents=True,exist_ok=True)
def k(*a,body=None):
 p=subprocess.run(['kubectl',*a],input=json.dumps(body) if body else None,text=True,capture_output=True,timeout=90)
 if p.returncode:raise RuntimeError(p.stderr[-900:])
 return p.stdout
def apply(o):return k('apply','-f','-',body=o)
def get(kind,name):return json.loads(k('get',kind,name,'-n',ns,'-o','json'))
def wait(kind,name,pred,timeout=120):
 end=time.monotonic()+timeout
 while time.monotonic()<end:
  o=get(kind,name)
  if pred(o):return o
  time.sleep(2)
 raise RuntimeError('did not converge: '+kind+'/'+name)
name='storage-access-probe'
script="""import os,time
os.makedirs('/data/access-probe',exist_ok=True)
while True:
 p='/data/access-probe/sample.txt'
 with open(p,'w') as f:f.write('public canary text');f.flush();os.fsync(f.fileno())
 with open(p) as f:f.read()
 os.listdir('/data/access-probe')
 os.rename(p,p+'.moved');os.remove(p+'.moved')
 time.sleep(0.4)
"""
apply({'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':ns},'spec':{'automountServiceAccountToken':False,'containers':[{'name':'app','image':'python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d','command':['python3','-c',script],'volumeMounts':[{'name':'data','mountPath':'/data'}]}],'volumes':[{'name':'data','persistentVolumeClaim':{'claimName':'runtime-anatomy-source-v4'}}]}})
pod=wait('pod',name,lambda o:o.get('status',{}).get('phase')=='Running')
result={'kind':'RuntimeAnatomyStorageAnalysisAcceptance','outcome':'running'}
try:
 for analysis,scopes,wanted in [('filesystem-probe',[],'Ready'),('missing-object-audit',[{'bucket':'unavailable-canary','prefix':'test/'}],'Incomplete')]:
  apply({'apiVersion':'anatomy.re8ch.com/v1alpha1','kind':'RuntimeAnalysis','metadata':{'name':analysis,'namespace':ns},'spec':{'target':{'podName':name,'containerName':'app'},'durationSeconds':20,'volumes':[{'mountPath':'/data','claimName':'runtime-anatomy-source-v4'}],'objectScopes':scopes,'evidencePolicy':{'captureTextSnippets':False,'retentionSeconds':3600}}})
  obj=wait('runtimeanalysis',analysis,lambda o:o.get('status',{}).get('phase') in ['Ready','Failed','Incomplete'],150)
  s=obj['status'];assert s['phase']==wanted,s;assert s['target']['podUID']==pod['metadata']['uid'];assert s['correlation']['confidence']=='WindowCorrelated'
  if wanted=='Ready':
   assert s['summary']['eventCount']>0,s
   ops=s['summary']['operationCounts'];assert ops.get('Read',0)>0 and ops.get('Modify',0)>0 and ops.get('Scan',0)>0,ops
  else:assert any(x['reason']=='ObjectAuditUnavailable' for x in s['findings'])
  result[analysis]=s
 result['outcome']='passed'
except Exception as e:result.update(outcome='failed',error=str(e));raise
finally:
 k('delete','pod',name,'-n',ns,'--wait=true','--timeout=60s');result['finishedAt']=datetime.datetime.now(datetime.timezone.utc).isoformat();(root/'anatomy-analysis-acceptance.json').write_text(json.dumps(result,indent=2));print(json.dumps(result),flush=True)

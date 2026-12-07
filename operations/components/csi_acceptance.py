import subprocess,json,time,hashlib,pathlib,datetime,uuid,os
root=pathlib.Path(os.environ.get('STORAGE_EVIDENCE_DIR','.'));root.mkdir(parents=True,exist_ok=True); ns='storage-csi-canary'; image='python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d'
def k(*a,body=None):
 p=subprocess.run(['kubectl',*a],input=json.dumps(body) if body else None,capture_output=True,text=True,timeout=150)
 if p.returncode:raise RuntimeError('kubectl '+a[0]+' '+p.stderr[-700:])
 return p.stdout

def get(kind,name):return json.loads(k('get',kind,name,'-n',ns,'-o','json'))
def apply(o):return k('apply','-f','-',body=o)
def wait(kind,name,check,timeout=240):
 end=time.monotonic()+timeout
 while time.monotonic()<end:
  o=get(kind,name)
  if check(o):return o
  time.sleep(2)
 raise RuntimeError(kind+'/'+name+' did not converge: '+json.dumps(o.get('status',{}))[-900:])
def pod(name,pvc,script):
 apply({'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':ns},'spec':{'restartPolicy':'Never','automountServiceAccountToken':False,'containers':[{'name':'probe','image':image,'command':['python3','-c',script],'volumeMounts':[{'name':'data','mountPath':'/data'}]}],'volumes':[{'name':'data','persistentVolumeClaim':{'claimName':pvc}}]}})
 p=wait('pod',name,lambda o:o.get('status',{}).get('phase') in ['Succeeded','Failed']);out=k('logs',name,'-n',ns).strip()
 assert p['status']['phase']=='Succeeded',out
 k('delete','pod',name,'-n',ns,'--wait=true','--timeout=90s');return out,p['metadata']['uid']
apply({'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns}})
result={'kind':'CSIIntegrationAcceptance','outcome':'running','profiles':{},'scope':'single-node loop-backed Rook; no HA or performance claim'}
try:
 for mode,access in [('rbd','ReadWriteOnce'),('cephfs','ReadWriteMany')]:
  name='source-'+mode;claim={'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':{'name':name,'namespace':ns},'spec':{'accessModes':[access],'storageClassName':'storage-'+mode+'-lab','resources':{'requests':{'storage':'64Mi'}}}}
  apply(claim);pvc=wait('pvc',name,lambda o:o.get('status',{}).get('phase')=='Bound');pv=pvc['spec']['volumeName']
  sha,writer=pod(mode+'-write',name,"import os,hashlib; p='/data/marker';d=os.urandom(1048576);f=open(p,'wb');f.write(d);f.flush();os.fsync(f.fileno());f.close();print(hashlib.sha256(d).hexdigest())")
  out,reader=pod(mode+'-read',name,"import hashlib;print(hashlib.sha256(open('/data/marker','rb').read()).hexdigest())");assert out==sha
  snap='snap-'+mode;apply({'apiVersion':'snapshot.storage.k8s.io/v1','kind':'VolumeSnapshot','metadata':{'name':snap,'namespace':ns},'spec':{'volumeSnapshotClassName':'storage-'+mode+'-snap-lab','source':{'persistentVolumeClaimName':name}}})
  sn=wait('volumesnapshot',snap,lambda o:o.get('status',{}).get('readyToUse') is True)
  pod(mode+'-modify',name,"import os;f=open('/data/marker','wb');f.write(b'changed-after-snapshot');f.flush();os.fsync(f.fileno());f.close()")
  clone=json.loads(json.dumps(claim));clone['metadata']['name']='restored-'+mode;clone['spec']['dataSource']={'name':snap,'kind':'VolumeSnapshot','apiGroup':'snapshot.storage.k8s.io'}
  apply(clone);cp=wait('pvc','restored-'+mode,lambda o:o.get('status',{}).get('phase')=='Bound')
  out,restored=pod(mode+'-restore-read','restored-'+mode,"import hashlib;print(hashlib.sha256(open('/data/marker','rb').read()).hexdigest())");assert out==sha
  k('patch','pvc','restored-'+mode,'-n',ns,'--type=merge','-p',json.dumps({'spec':{'resources':{'requests':{'storage':'128Mi'}}}}))
  pod(mode+'-resize-read','restored-'+mode,"import hashlib;print(hashlib.sha256(open('/data/marker','rb').read()).hexdigest())")
  expanded=wait('pvc','restored-'+mode,lambda o:o.get('status',{}).get('capacity',{}).get('storage')=='128Mi')
  result['profiles'][mode]={'outcome':'passed','sourcePVCUID':pvc['metadata']['uid'],'sourcePV':pv,'writerUID':writer,'readerUID':reader,'markerSHA256':sha,'snapshotUID':sn['metadata']['uid'],'restorePVCUID':cp['metadata']['uid'],'restoreReadPodUID':restored,'snapshotRestore':'original-sha256-after-source-modified','expandedCapacity':expanded['status']['capacity']['storage']}
 # Stop all probe writers before daemon replacement; use restored PVCs afterwards.
 before=json.loads(k('get','pods','-n','rook-ceph-lab','-l','app=rook-ceph-osd','-o','json'))['items'][0]
 k('delete','pod',before['metadata']['name'],'-n','rook-ceph-lab','--wait=true','--timeout=90s')
 end=time.monotonic()+180
 while time.monotonic()<end:
  ps=json.loads(k('get','pods','-n','rook-ceph-lab','-l','app=rook-ceph-osd','-o','json'))['items']
  if ps and ps[0]['metadata']['uid']!=before['metadata']['uid'] and any(c['type']=='Ready' and c['status']=='True' for c in ps[0].get('status',{}).get('conditions',[])):break
  time.sleep(2)
 else:raise RuntimeError('OSD replacement not ready')
 result['osdReplacement']={'beforeUID':before['metadata']['uid'],'afterUID':ps[0]['metadata']['uid']}
 for mode in ['rbd','cephfs']:
  out,_=pod(mode+'-after-osd','restored-'+mode,"import hashlib;print(hashlib.sha256(open('/data/marker','rb').read()).hexdigest())");assert out==result['profiles'][mode]['markerSHA256'];result['profiles'][mode]['afterOSDReplacement']='sha256-matched'
 pvs=[x['spec']['volumeName'] for x in json.loads(k('get','pvc','-n',ns,'-o','json'))['items']]
 k('delete','namespace',ns,'--wait=true','--timeout=120s')
 end=time.monotonic()+90
 while time.monotonic()<end:
  remaining=[x['metadata']['name'] for x in json.loads(k('get','pv','-o','json'))['items'] if x['metadata']['name'] in pvs]
  if not remaining:break
  time.sleep(2)
 assert not remaining,'canary PVs retained unexpectedly'
 result.update(outcome='passed',cleanup='namespace, PVCs and Delete PVs removed')
except Exception as e:result.update(outcome='failed',error=str(e));raise
finally:
 result['finishedAt']=datetime.datetime.now(datetime.timezone.utc).isoformat();(root/'csi-acceptance.json').write_text(json.dumps(result,indent=2));print(json.dumps(result),flush=True)

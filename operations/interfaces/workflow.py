"""Bounded client-side composition of native file API/CLI operations."""
import fcntl
import hashlib
import json
from pathlib import Path
import re
import time

OPERATIONS={'remotes','list','stat','read','write','mkdir','search','delete','link','copy','move','sync','command'}


def ordered(plan):
    steps=plan.get('steps',[])
    if not 1 <= len(steps) <= 64: raise ValueError('workflow requires 1..64 steps')
    names=set()
    for step in steps:
        name=step.get('id','')
        if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_-]{0,63}',name) or name in names:
            raise ValueError('invalid or duplicate step ID')
        names.add(name)
        if step.get('request',{}).get('operation') not in OPERATIONS: raise ValueError('unsupported file operation')
    done,result=set(),[]
    while len(result)<len(steps):
        ready=[s for s in steps if s['id'] not in done and set(s.get('needs',[]))<=done]
        if not ready: raise ValueError('cyclic or missing workflow dependency')
        for s in ready: result.append(s);done.add(s['id'])
    return result


def resolve(value, outputs, needs):
    if isinstance(value,dict):
        if set(value)=={'$from'}:
            step,sep,pointer=value['$from'].partition('#')
            if not sep or step not in needs or step not in outputs: raise ValueError('dependency output unavailable; no automatic replay')
            result=outputs[step]
            for key in pointer.strip('/').split('/') if pointer else []:
                result=result[int(key)] if isinstance(result,list) else result[key.replace('~1','/').replace('~0','~')]
            return result
        return {k:resolve(v,outputs,needs) for k,v in value.items()}
    if isinstance(value,list):return [resolve(v,outputs,needs) for v in value]
    return value


def save(path, report):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(report,indent=2)+'\n');temp.chmod(0o600);temp.replace(path)


def _run(plan, invoke, path, *, resume=False, timeout=3600, interval=1):
    steps=ordered(plan)
    fingerprint=hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    path=Path(path)
    if path.exists():
        if not resume:raise ValueError('report already exists; explicit resume required')
        report=json.loads(path.read_text())
        if report.get('planSHA256')!=fingerprint:raise ValueError('workflow plan differs from saved report')
    else:report={'planSHA256':fingerprint,'state':'running','steps':{}}
    outputs={};deadline=time.monotonic()+timeout
    def persist():save(path,report)
    for step in steps:
        name=step['id'];previous=report['steps'].get(name,{})
        if previous.get('state')=='succeeded':continue
        if previous.get('state') in ('starting','unknown','failed'):
            report['state']='unknown';persist();raise ValueError('ambiguous or failed mutation requires explicit operator resolution')
        state=dict(previous) if previous else {'state':'starting','operation':step['request']['operation']}
        report['steps'][name]=state;persist()
        try:
            if previous.get('jobId'):
                result=invoke({'operation':'job','jobId':previous['jobId']})
            else:result=invoke(resolve(step['request'],outputs,set(step.get('needs',[]))))
            if result.get('jobId'):
                state.update(state='running',jobId=result['jobId']);persist()
                result=invoke({'operation':'job','jobId':result['jobId']})
            while state.get('jobId') and result.get('state') in ('running','pending'):
                if time.monotonic()>=deadline:raise TimeoutError()
                time.sleep(interval);result=invoke({'operation':'job','jobId':state['jobId']})
            if state.get('jobId') and result.get('state')!='succeeded':
                state['state']='failed' if result.get('state')=='failed' else 'unknown'
                report['state']=state['state'];persist();raise ValueError('native async operation did not complete successfully')
            if result.get('isError') or result.get('state')=='failed':raise ValueError('native operation failed')
            outputs[name]=result
            # Raw files, one-time URLs and credentials never enter the durable report.
            state.update(state='succeeded',resultSHA256=hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest())
            persist()
        except Exception as error:
            state['failureCategory']=getattr(error,'category','native_operation_or_client_failure')
            if hasattr(error,'status'):state['nativeStatus']=error.status
            if state['state'] not in ('failed','unknown'):state['state']='unknown'
            report['state']=state['state'];persist();raise
    report['state']='succeeded';persist();return report


def run(plan, invoke, path, *, resume=False, timeout=3600, interval=1):
    ordered(plan)
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with path.with_suffix('.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('workflow is already owned by an active client') from None
        return _run(plan,invoke,path,resume=resume,timeout=timeout,interval=interval)

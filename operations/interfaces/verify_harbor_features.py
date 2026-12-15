"""Exercise native completed SBOM/vulnerability reports on an owned smoke image."""
import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import time
from types import SimpleNamespace
from urllib.parse import quote

from storagectl import request


class FeatureError(ValueError):pass


def checked(args,label,path,method='GET',body=None):
    try:return request(args,path,method,body)
    except ValueError as error:
        match=re.fullmatch(r'service returned HTTP ([0-9]{3})',str(error))
        raise FeatureError('native '+label+' failed'+(' with HTTP '+match[1] if match else ' during transport or response validation')) from None


def verify(credential,evidence,sbom_out,timeout=600):
    if (evidence["registry"] != credential["registry"].rstrip("/")
            or evidence["repository"] != credential["project"] + "/storage-interface-smoke"
            or evidence["probeRevision"] != evidence["tag"]
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", evidence["manifestDigest"])):
        raise ValueError("smoke target mismatch")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        expected = "run-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
        if evidence["tag"] != expected:
            raise ValueError("smoke run mismatch")
    started = datetime.fromisoformat(evidence["startedAt"])
    os.environ['STRATA_FEATURE_USER']=credential['username']
    os.environ['STRATA_FEATURE_PASSWORD']=credential['password']
    args=SimpleNamespace(url=credential['registry'],allow_http=False,accept='application/json',
        bearer_env=None,user_env='STRATA_FEATURE_USER',password_env='STRATA_FEATURE_PASSWORD',ca_file=None,timeout=30)
    if evidence['project']!=credential['project']:raise ValueError('owned project mismatch')
    repository=evidence['repository'].split('/',1)[1]
    if repository!='storage-interface-smoke':raise ValueError('owned synthetic repository required')
    base='/api/v2.0/projects/'+quote(credential['project'],safe='')+'/repositories/'+quote(quote(repository,safe=''),safe='')+'/artifacts/'+quote(evidence['manifestDigest'],safe=':')
    def get():
        value = json.loads(checked(args, 'artifact overview', base +
                           '?with_scan_overview=true&with_sbom_overview=true&with_signature=true&with_accessory=true'))
        if value.get('digest') != evidence['manifestDigest']:
            raise ValueError('artifact overview digest mismatch')
        return value
    current=get()
    for kind in ('vulnerability','sbom'):
        completed=(current.get('sbom_overview') or {}).get('scan_status')=='Success' if kind=='sbom' else any(s.get('scan_status')=='Success' for s in current.get('scan_overview',{}).values())
        active = (current.get('sbom_overview') or {}).get('scan_status') in ('Pending', 'Running', 'Scheduled') if kind=='sbom' else any(
            s.get('scan_status') in ('Pending','Running','Scheduled') for s in current.get('scan_overview',{}).values())
        if not completed and not active:checked(args,'scan start',base+'/scan','POST',json.dumps({'scan_type':kind}).encode())
    deadline=time.monotonic()+timeout
    while True:
        value=get();vulns=list(value.get('scan_overview',{}).values());sbom=value.get('sbom_overview') or {}
        statuses=[s.get('scan_status') for s in vulns]+[sbom.get('scan_status')]
        if any(s in ('Error','Stopped') for s in statuses):raise ValueError('native analysis failed or stopped')
        if vulns and all(s=='Success' for s in statuses):break
        if time.monotonic()>=deadline:raise ValueError('native analysis did not complete before deadline')
        time.sleep(2)
    for report in [sbom, *vulns]:
        finished = datetime.fromisoformat(report["end_time"].replace("Z", "+00:00"))
        if not started <= finished <= datetime.now(timezone.utc):
            raise FeatureError("analysis outside the current smoke run")
    args.accept='application/json'
    sbom_digest=sbom.get('sbom_digest','')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}',sbom_digest):raise ValueError('native SBOM accessory digest is missing')
    sbom_base=base.rsplit('/',1)[0]+'/'+sbom_digest
    raw=checked(args,'SBOM download',sbom_base+'/additions/sbom');payload=json.loads(raw)
    if payload.get('spdxVersion'):kind='spdxjson'
    elif payload.get('bomFormat')=='CycloneDX':kind='cyclonedx'
    else:raise ValueError('unsupported native SBOM report format')
    Path(sbom_out).write_bytes(raw)
    checked(args,'vulnerability download',base+'/additions/vulnerabilities')
    accessories=json.loads(checked(args,'accessories list',base+'/accessories'))
    return {'manifestDigest':evidence['manifestDigest'], 'tag':evidence['tag'], 'fresh':True,
        'nativeSBOM':'completed','nativeVulnerabilityAnalysis':'completed','sbomType':kind,
        'sbomDigest':sbom.get('sbom_digest'),'sbomFinishedAt':sbom.get('end_time'),
        'vulnerabilityFinishedAt':[s.get('end_time') for s in vulns],'accessoryCount':len(accessories)}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--evidence',type=Path,required=True);p.add_argument('--sbom-out',type=Path,required=True);a=p.parse_args()
    try:print(json.dumps(verify(json.loads(os.environ['HARBOR_INFRA_ROBOT']),json.loads(a.evidence.read_text()),a.sbom_out),sort_keys=True))
    except FeatureError as error:raise SystemExit(str(error)) from None
    except (ValueError,KeyError,OSError):raise SystemExit('native Harbor feature verification failed; no credential or provider response exported') from None

"""Loopback-only API reference and native client bridge for one operator."""
import argparse
import base64
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import threading
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, parse_qs, unquote
from urllib.request import Request, HTTPSHandler, build_opener

import storagectl
import workflow
import resources
from console_tasks import TaskStore, OPERATIONS
import agent_policy

ROOT=Path(__file__).resolve().parents[2]
LIMIT=32*1024*1024


class InterfaceError(Exception):
    def __init__(self,status,category):
        self.status,self.category=status,category


def exchange(origin, path, method, data, headers, ca=None, allow_http=False):
    url=urlsplit(origin)
    if (url.scheme not in ('http','https') or not url.hostname or url.username or url.password
        or url.query or url.fragment or not path.startswith('/')
        or path.startswith('//') or any(c in path for c in '\r\n#')):
        raise ValueError('invalid configured origin or native path')
    if url.scheme!='https' and not allow_http:raise ValueError('HTTPS required for provider')
    opener=build_opener(storagectl.NoRedirect(),HTTPSHandler(context=ssl.create_default_context(cafile=ca)))
    req=Request(origin.rstrip('/')+path,data=data,method=method,headers=headers)
    try:
        with opener.open(req,timeout=30) as r:
            raw=r.read(LIMIT+1);status=r.status
            response_headers={k:v for k,v in r.headers.items() if k.lower() in
                {'content-type','content-disposition','docker-content-digest','etag','location','x-total-count','link','www-authenticate'}}
    except HTTPError as e:
        safe={k:v for k,v in e.headers.items() if k.lower() in {'www-authenticate','retry-after','x-request-id'}}
        safe['Content-Type']='application/problem+json'
        return e.code,safe,json.dumps({'status':e.code,'detail':'native provider rejected request'}).encode()
    except (URLError,TimeoutError):raise InterfaceError(502,'provider_transport_or_tls') from None
    if len(raw)>LIMIT:raise ValueError('native response exceeds 32 MiB; use the native streaming client')
    if method=='HEAD' and r.headers.get('Content-Length'):
        response_headers['Content-Length']=r.headers['Content-Length']
    return status,response_headers,raw


class Bridge:
    def __init__(self,args):
        self.args=args
    def kubectl(self,namespace,argv,data=None,timeout=120):
        if not self.args.context:raise ValueError('explicit operator Kubernetes context required')
        r=subprocess.run(['kubectl','--context',self.args.context,'-n',namespace,*argv],input=data,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
        if r.returncode:
            match=re.search(rb'Ceph API returned HTTP ([0-9]{3})',r.stderr)
            if match:raise InterfaceError(int(match[1]),'native_provider_rejection')
            raise InterfaceError(502,'operator_transport_or_native_command')
        return r.stdout
    def native(self,provider,path,method,data,headers):
        if provider=='rook':
            decoded=urlsplit(path).path
            for _ in range(4):decoded=unquote(decoded)
            if any(p in ('.','..') for p in decoded.split('/')) or '\\' in decoded:
                raise ValueError('Rook path traversal is forbidden')
            if method!='GET':raise ValueError('Rook desired-state writes use supplier GitOps and bounded SSA')
            if not path.startswith(('/apis/ceph.rook.io/v1/','/openapi/v3/apis/ceph.rook.io/v1')):
                raise ValueError('only native Rook API paths are delegated')
            return 200,{'Content-Type':'application/json'},self.kubectl('rook-ceph',['get','--raw',path])
        headers={k.lower():v for k,v in headers.items()}
        origin=getattr(self.args,provider+'_url',None)
        blocked={'host','cookie','origin','referer','connection','content-length','transfer-encoding',
                 'proxy-authorization','proxy-connection','forwarded','remote-user','x-remote-user','te','trailer','upgrade'}
        allowed={k:v for k,v in headers.items() if k not in blocked
                 and not k.startswith(('x-forwarded-','x-auth-request-','sec-'))}
        explicit=headers.get('authorization')
        if explicit:allowed['Authorization']=explicit
        elif provider=='harbor':
            user,password=os.getenv(self.args.harbor_user_env),os.getenv(self.args.harbor_password_env)
            if user and password:allowed['Authorization']='Basic '+base64.b64encode((user+':'+password).encode()).decode()
        else:
            token=os.getenv(getattr(self.args,provider+'_token_env'))
            if token:allowed['Authorization']='Bearer '+token
        if origin:return exchange(origin,path,method,data,allowed,self.args.ca_file,self.args.allow_http)
        if provider=='rclone':
            if path not in ('/internal/call','/openapi.json','/health'):raise ValueError('file API path required')
            raw=self.kubectl(os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone"),['exec','-i',("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")),'-c','gateway','--','python3','-c',storagectl.FILE_POD_REQUEST],
                json.dumps({'method':method,'path':path,'body':json.loads(data) if data else None}).encode())
            return 200,{'Content-Type':'application/json'},raw
        if provider=='ceph' and self.args.context:
            if path=='/docs/openapi.json' and method=='GET':
                raw=self.kubectl('rook-ceph',['exec','deployment/rook-ceph-tools','--','python3','-c',storagectl.CEPH_SCHEMA_EXPORT])
                raw=json.dumps(storagectl.ceph_schema(json.loads(raw))).encode()
            else:
                raw=self.kubectl('rook-ceph',['exec','-i','deployment/rook-ceph-tools','--','python3','-c',storagectl.CEPH_POD_REQUEST],
                    json.dumps({'method':method,'path':path,'body':json.loads(data) if data else None,
                        'accept':headers.get('accept','application/vnd.ceph.api.v1.0+json'),
                        'bearer':allowed.get('Authorization','')[7:] if allowed.get('Authorization','').startswith('Bearer ') else None}).encode())
            return 200,{'Content-Type':'application/json'},raw
        raise ValueError('provider endpoint or operator context is not configured')
    def command(self,request):
        command=request.get('command')
        if command not in {'copy','copyto','move','moveto','sync','check','cryptcheck','bisync'}:
            raise ValueError('typed native data command required; configuration commands are not exposed')
        if command in {'move','moveto','sync','bisync'} and request.get('allowDelete') is not True:
            raise ValueError('mutating synchronization requires allowDelete=true')
        known=self.kubectl(os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone"),['exec',("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")),'-c','rclone','--','rclone','--config','/etc/rclone/rclone.conf','listremotes']).decode().splitlines()
        paths=[]
        for field in ('source','destination'):
            target=request.get(field,'');remote,sep,path=target.partition(':')
            if (not sep or remote+':' not in known or path.startswith(('/','\\')) or '\\' in path
                or any(p in ('.','..') for p in path.split('/')) or any(ord(c)<32 for c in path)):
                raise ValueError('configured remote and relative path required')
            paths.append(target)
        flags=[];options=request.get('options',{})
        if set(options)-{'transfers','checkers','retries','bwlimit','include','exclude','dryRun','download','resync','workdirId','immutable','oneWay'}:
            raise ValueError('unsupported orchestration option')
        for key,maximum in [('transfers',32),('checkers',64),('retries',10)]:
            if key in options:
                v=options[key]
                if type(v) is not int or not 1<=v<=maximum:raise ValueError('invalid bounded concurrency/retry option')
                flags.append('--'+key+'='+str(v))
        if 'bwlimit' in options:
            if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[kKmMgGtT]?',options['bwlimit']):raise ValueError('invalid bandwidth limit')
            flags.append('--bwlimit='+options['bwlimit'])
        for key in ('include','exclude'):
            patterns=options.get(key,[])
            if not isinstance(patterns,list) or len(patterns)>32:raise ValueError('bounded filter list required')
            for pattern in patterns:
                if not isinstance(pattern,str) or len(pattern)>256 or any(ord(c)<32 for c in pattern):raise ValueError('invalid filter')
                flags.append('--'+key+'='+pattern)
        for key,flag in [('dryRun','--dry-run'),('download','--download'),('resync','--resync'),('immutable','--immutable'),('oneWay','--one-way')]:
            if options.get(key) is True:flags.append(flag)
        if command=='bisync':
            workdir=options.get('workdirId','')
            if not re.fullmatch('[A-Za-z0-9_-]{1,64}',workdir):raise ValueError('bisync requires a persistent workdirId')
            flags.append('--workdir=/workspace/.strata-bisync/'+workdir)
        timeout=request.get('timeoutSeconds',3600)
        if type(timeout) is not int or not 1<=timeout<=86400:raise ValueError('invalid command deadline')
        self.kubectl(os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone"),['exec',("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")),'-c','rclone','--','rclone','--config','/etc/rclone/rclone.conf',command,*paths,*flags,'--log-level=ERROR'],timeout=timeout)
        return {'ok':True,'command':command}
    def file(self,request):
        if request['operation']=='command':return self.command(request)
        status,_,raw=self.native('rclone','/internal/call','POST',json.dumps(request).encode(),{'Content-Type':'application/json'})
        if status!=200:raise InterfaceError(status,'native_file_provider_rejection')
        return json.loads(raw)
    def control(self,method,path,body=None):
        token=os.getenv(self.args.github_token_env)
        headers={'Accept':'application/vnd.github+json','Content-Type':'application/json','X-GitHub-Api-Version':'2026-03-10'}
        if token:headers['Authorization']='Bearer '+token
        return exchange('https://api.github.com',path,method,json.dumps(body).encode() if body else None,headers)


def projected(provider,origin):
    if provider=='harbor':
        # The pinned upstream Swagger remains available unchanged in public docs.
        # JSON copy is shipped alongside it to keep the local client stdlib-only.
        value=json.loads((ROOT/'api/harbor/swagger.json').read_text())
        value.update(host=urlsplit(origin).netloc,schemes=['http'],basePath='/native/harbor/api/v2.0')
    else:
        value=json.loads((ROOT/'api'/provider/'openapi.json').read_text())
        value['servers']=[{'url':origin+'/native/'+provider}]
    if provider in ('rook','rclone'):
        value['security']=[{'operatorSession':[]}]
        value.setdefault('components',{}).setdefault('securitySchemes',{})['operatorSession']={'type':'apiKey','in':'cookie','name':'storage_session_'+str(urlsplit(origin).port)}
    if provider=='rook':
        value['info']['description']='Read native advanced CRDs with the explicit local operator context. Desired-state mutations use supplier GitOps and bounded SSA.'
        value['paths']={p:{k:v for k,v in item.items() if k in ('get','parameters','summary','description')} for p,item in value['paths'].items()}
        value['paths']={p:v for p,v in value['paths'].items() if 'get' in v}
    return value


def handler(bridge,session,reports,launch=None,prices=None):
    launch=launch or secrets.token_urlsafe(32)
    launch_used=False
    launch_lock=threading.Lock()
    slots=threading.BoundedSemaphore(4)
    tasks=TaskStore(bridge,reports/'tasks',slots,prices)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        @property
        def origin(self):return 'http://127.0.0.1:'+str(self.server.server_port)
        @property
        def cookie_name(self):return 'storage_session_'+str(self.server.server_port)
        def reply(self,status,value,headers=None):
            raw=value if isinstance(value,bytes) else json.dumps(value).encode()
            headers={k.title():v for k,v in (headers or {}).items()}
            content_type=headers.pop('Content-Type','application/json')
            native_length=headers.pop('Content-Length',str(len(raw)))
            self.send_response(status);self.send_header('Content-Type',content_type)
            self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Frame-Options','DENY');self.send_header('Content-Length',native_length if self.command=='HEAD' else str(len(raw)))
            for k,v in headers.items():
                if k.lower()!='content-type':self.send_header(k,v)
            self.end_headers()
            if self.command!='HEAD':self.wfile.write(raw)
        def authorized(self):
            if self.headers.get('Host')!=urlsplit(self.origin).netloc or self.headers.get('Origin',self.origin)!=self.origin:
                self.reply(403,{'error':'operator console requires its exact local origin'});return False
            cookie=SimpleCookie()
            try:cookie.load(self.headers.get('Cookie',''))
            except Exception:return False
            value=cookie.get(self.cookie_name)
            return bool(value and hmac.compare_digest(value.value.encode(),session.encode()))
        def request(self):
            nonlocal launch_used
            path=urlsplit(self.path).path
            if self.headers.get('Host')!=urlsplit(self.origin).netloc or self.headers.get('Origin',self.origin)!=self.origin:
                return self.reply(403,{'error':'local origin required'})
            if self.command=='GET' and path=='/':
                permitted=self.authorized()
                if not permitted:
                    supplied=parse_qs(urlsplit(self.path).query).get('launch',[''])[0]
                    with launch_lock:
                        if not launch_used and hmac.compare_digest(supplied.encode(),launch.encode()):
                            launch_used=True;permitted=True
                if not permitted:return self.reply(403,{'error':'open the one-time operator launch URL'})
                sources=[{'title':s,'url':'/schema/'+s} for s in ['harbor','rook','ceph','rclone','console']]
                config={'sources':sources,'agent':{'disabled':True},'proxyUrl':'','telemetry':False,'persistAuth':False,'hideClientButton':True}
                page=('<!doctype html><title>Strata Silica operator console</title><p>Local operator authority · native credentials stay in this process. Rook writes use supplier GitOps.</p><div id="app"></div><script src="/scalar.js"></script><script>history.replaceState(null,"","/");Scalar.createApiReference("#app",Object.assign('+json.dumps(config)+',{customFetch:(input,init)=>fetch(input,{...init,credentials:"same-origin"})}));</script>').encode()
                return self.reply(200,page,{'Content-Type':'text/html; charset=utf-8','Set-Cookie':self.cookie_name+'='+session+'; HttpOnly; SameSite=Strict; Path=/',
                    'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'"})
            if not self.authorized():return self.reply(403,{'error':'local operator session required'})
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<=length<=LIMIT:raise ValueError('request too large')
                data=self.rfile.read(length) if length else None
                if path=='/scalar.js' and self.command=='GET':
                    bundle=ROOT/'assets/scalar.js'
                    if not bundle.exists():raise ValueError('install the signed Scalar bundle or supply --scalar-bundle')
                    raw=bundle.read_bytes();lock=json.loads((ROOT/'api/scalar.lock.json').read_text())
                    if hashlib.sha256(raw).hexdigest()!=lock['sha256']:raise ValueError('Scalar checksum mismatch')
                    return self.reply(200,raw,{'Content-Type':'text/javascript'})
                if path.startswith('/schema/') and self.command=='GET':
                    provider=path.removeprefix('/schema/')
                    if provider=='console':
                        value=json.loads((ROOT/'api/console/openapi.json').read_text());value['servers']=[{'url':self.origin}];value['components']['securitySchemes']['operatorSession']['name']=self.cookie_name
                    elif provider in ('harbor','rook','ceph','rclone'):value=projected(provider,self.origin)
                    else:raise ValueError('unknown schema')
                    return self.reply(200,value)
                if path.startswith('/v1/harbor/access/'):
                    import harbor_access
                    op = path.removeprefix(harbor_access.PREFIX).replace('/', ' ')
                    if self.command != 'POST' or op not in harbor_access.OPS:
                        return self.reply(404, {'error': 'unknown Harbor operation'})
                    if self.headers.get_content_type() != 'application/json':
                        return self.reply(415, {'error': 'JSON required'})
                    return self.reply(*harbor_access.request(op, json.loads(data or b'{}')))
                if path.startswith('/native/'):
                    parts=self.path.split('/',3)
                    if len(parts)!=4 or parts[2] not in ('harbor','rook','ceph','rclone'):raise ValueError('known native provider required')
                    status,headers,raw=bridge.native(parts[2],'/'+parts[3],self.command,data,dict(self.headers))
                    return self.reply(status,raw,headers)
                if path == '/v1/tasks' and self.command == 'POST':
                    if self.headers.get_content_type() != 'application/json':
                        return self.reply(415, {'error': 'JSON required'})
                    keys = self.headers.get_all('Idempotency-Key', [])
                    body = json.loads(data or b'{}')
                    if len(keys) != 1 or not isinstance(body, dict) or set(body) != {'operationId', 'parameters'}:
                        return self.reply(400, {'error': 'one key, operationId and parameters required'})
                    return self.reply(*tasks.submit(body['operationId'], body['parameters'], keys[0]))
                if self.command == 'GET' and re.fullmatch('/v1/tasks/[0-9a-f]{64}', path):
                    return self.reply(*tasks.status(path.rsplit('/', 1)[1]))
                if path in resources.ROUTES:
                    query=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
                    return self.reply(*resources.http(bridge,path,self.command,query,data))
                if path=='/v1/capabilities' and self.command=='GET':
                    a=bridge.args
                    return self.reply(200,{'harbor':bool(a.harbor_url),'rook':bool(a.context),'ceph':bool(a.ceph_url or a.context),
                        'rclone':bool(a.rclone_url or a.context),'nativeRcloneCommands':bool(a.context),
                        'supplierReconcile':bool(os.getenv(a.github_token_env)),'rookWriteAuthority':'supplier-gitops-bounded-ssa'})
                if path=='/v1/reconcile' and self.command=='POST':
                    value=json.loads(data or b'{}');customer=value.get('customer','')
                    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}',customer):raise ValueError('customer ID required')
                    return self.reply(*self.control_dispatch(bridge,customer))
                if re.fullmatch('/v1/operations/[0-9]+',path) and self.command=='GET':
                    status,headers,raw=bridge.control('GET','/repos/strata-silica/storage-gitops/actions/runs/'+path.rsplit('/',1)[1])
                    return self.reply(status,raw,headers)
                if path=='/v1/rclone/command' and self.command=='POST':return self.reply(200,bridge.command(json.loads(data or b'{}')))
                if path=='/v1/rclone/workflows' and self.command=='POST':
                    plan=json.loads(data or b'{}');workflow.ordered(plan)
                    if not slots.acquire(blocking=False):return self.reply(429,{'error':'four client workflows are already active'})
                    job=secrets.token_hex(16);report=reports/(job+'.json')
                    try:workflow.save(report,{'state':'pending','steps':{},'planSHA256':hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()})
                    except Exception:
                        slots.release();raise
                    def execute():
                        try:workflow.run(plan,bridge.file,report,resume=True)
                        except Exception:
                            state=json.loads(report.read_text())
                            if state.get('state') in ('pending','running'):
                                state['state']='unknown';workflow.save(report,state)
                        finally:slots.release()
                    threading.Thread(target=execute,daemon=True).start()
                    return self.reply(202,{'id':job,'state':'pending','statusURL':'/v1/rclone/workflows/'+job})
                if re.fullmatch('/v1/rclone/workflows/[0-9a-f]{32}',path) and self.command=='GET':
                    report=reports/(path.rsplit('/',1)[1]+'.json')
                    if not report.exists():return self.reply(404,{'error':'unknown client workflow'})
                    return self.reply(200,json.loads(report.read_text()))
                return self.reply(404,{'error':'unknown storage interface'})
            except InterfaceError as error:
                return self.reply(error.status,{'error':error.category,'status':error.status})
            except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError):
                return self.reply(400,{'error':'storage request rejected; verify schema, provider authority and local configuration'})
        def control_dispatch(self,bridge,customer):
            status,headers,raw=bridge.control('POST','/repos/strata-silica/storage-gitops/actions/workflows/customer-reconcile.yml/dispatches',
                {'ref':'main','inputs':{'customer':customer},'return_run_details':True})
            return status,raw,headers
        do_GET=request
        do_HEAD=request
        do_OPTIONS=request
        do_POST=request
        do_PUT=request
        do_PATCH=request
        do_DELETE=request
    return Handler


def provider_options(p):
    p.add_argument('--context')
    p.add_argument('--harbor-url');p.add_argument('--harbor-user-env',default='HARBOR_ROBOT_USER');p.add_argument('--harbor-password-env',default='HARBOR_ROBOT_PASSWORD')
    p.add_argument('--ceph-url');p.add_argument('--ceph-token-env',default='CEPH_API_TOKEN');p.add_argument('--rclone-url');p.add_argument('--rclone-token-env',default='CLOUD_DISK_INTERNAL_TOKEN')
    p.add_argument('--github-token-env',default='GH_TOKEN');p.add_argument('--ca-file');p.add_argument('--allow-http',action='store_true')

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--port',type=int,default=0)
    provider_options(p)
    p.add_argument('--state-dir',type=Path,default=Path.home()/'.local/state/strata-storage/workflows');p.add_argument('--scalar-bundle',type=Path)
    p.add_argument('--prices',type=Path,help='Trusted JSON price overrides by task operation ID, estimates only')
    a=p.parse_args(argv)
    prices = {} if a.prices is None else json.loads(a.prices.read_text())
    if not isinstance(prices, dict) or set(prices) - OPERATIONS.keys():
        p.error("expected prices keyed by supported task operations")
    agent_policy.quote("validate", prices)
    if a.scalar_bundle:
        import publish_reference
        publish_reference.renderer(ROOT/'assets/scalar.js',a.scalar_bundle)
    if a.state_dir.exists():
        for path in a.state_dir.glob('*.json'):
            report=json.loads(path.read_text())
            if report.get('state') in ('pending','running'):
                report['state']='unknown'
                workflow.save(path,report)
    launch=secrets.token_urlsafe(32)
    server=ThreadingHTTPServer(('127.0.0.1',a.port),handler(Bridge(a),secrets.token_urlsafe(32),a.state_dir,launch,prices))
    print('Storage operator console (one-time private launch URL): http://127.0.0.1:'+str(server.server_port)+'/?launch='+launch,flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
    return 0


if __name__=='__main__':raise SystemExit(main())

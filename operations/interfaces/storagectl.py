#!/usr/bin/env python3
"""Native storage API client. Credentials remain in the caller's environment."""
import argparse
import base64
import json
import os
import re
from pathlib import Path
import ssl
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 16 * 1024 * 1024

CEPH_SCHEMA_EXPORT = '''import json, ssl, subprocess, http.client, urllib.parse
def ceph(args):
    return subprocess.check_output(['ceph', *args], stderr=subprocess.DEVNULL)
services = json.loads(ceph(['mgr', 'services', '--format=json']))
active = json.loads(ceph(['mgr', 'dump', '--format=json']))['active_name']
endpoint = urllib.parse.urlsplit(services['dashboard'])
if endpoint.scheme != 'https' or endpoint.username or endpoint.password:
    raise SystemExit('native Dashboard HTTPS endpoint required')
cert = None
for name in ['mgr/dashboard/' + active + '/crt', 'mgr/dashboard/crt']:
    try:
        candidate = ceph(['config-key', 'get', name]).decode()
        if '-----BEGIN CERTIFICATE-----' in candidate and 'PRIVATE KEY' not in candidate:
            cert = candidate; break
    except subprocess.CalledProcessError:
        pass
if cert is None:
    raise SystemExit('native Dashboard public certificate unavailable')
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
# Exact leaf pin and service discovery are authenticated by the native Ceph identity.
context.check_hostname = False
context.verify_mode = ssl.CERT_REQUIRED
context.load_verify_locations(cadata=cert)
connection = http.client.HTTPSConnection(endpoint.hostname, endpoint.port or 443, context=context, timeout=30)
connection.connect()
leaf = cert.split('-----END CERTIFICATE-----')[0] + '-----END CERTIFICATE-----'
if connection.sock.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(leaf):
    raise SystemExit('Dashboard certificate differs from the native public certificate')
connection.request('GET', endpoint.path.rstrip('/') + '/docs/openapi.json')
response = connection.getresponse()
if response.status != 200:
    raise SystemExit('Dashboard schema request failed')
value = json.load(response)
connection.close()
for key in ('host', 'servers', 'schemes', 'basePath'):
    value.pop(key, None)
print(json.dumps(value))
'''

CEPH_POD_REQUEST = CEPH_SCHEMA_EXPORT.split("connection.request('GET'", 1)[0] + '''import sys
request = json.load(sys.stdin)
path = request['path']
if not path.startswith('/api/') or any(part in ('.', '..') for part in path.split('/')):
    raise SystemExit('native Ceph API path required')
headers = {'Accept': request['accept'], 'Content-Type': 'application/json'}
if request.get('bearer'):
    headers['Authorization'] = 'Bearer ' + request['bearer']
body = json.dumps(request['body']).encode() if request['body'] is not None else None
connection.request(request['method'], endpoint.path.rstrip('/') + path, body=body, headers=headers)
response = connection.getresponse()
if response.status >= 300:
    raise SystemExit('Ceph API returned HTTP ' + str(response.status))
data = response.read(16 * 1024 * 1024 + 1)
connection.close()
if len(data) > 16 * 1024 * 1024:
    raise SystemExit('response too large')
sys.stdout.buffer.write(data)
'''

FILE_POD_REQUEST = '''import json, os, sys, urllib.request
value = json.load(sys.stdin)
path = value['path']
if not path.startswith('/') or path.startswith('//') or '\\\\' in path:
    raise SystemExit('invalid service path')
headers = {'Content-Type': 'application/json'}
if path == '/internal/call':
    headers['Authorization'] = 'Bearer ' + os.environ['CLOUD_DISK_INTERNAL_TOKEN']
body = json.dumps(value['body']).encode() if value['body'] is not None else None
request = urllib.request.Request('http://127.0.0.1:8081' + path, data=body, headers=headers, method=value['method'])
try:
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError('response too large')
    sys.stdout.buffer.write(data)
except Exception:
    raise SystemExit('file service request failed') from None
'''


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward an infrastructure credential to another endpoint.


def request(args, path, method='GET', body=None):
    url = urlsplit(args.url or '')
    if (url.scheme not in ('https', 'http') or not url.hostname or url.username
            or url.password or url.query or url.fragment):
        raise ValueError('provide a service URL without credentials, query or fragment')
    if url.scheme != 'https' and not args.allow_http:
        raise ValueError('HTTPS required; --allow-http is only for an approved private/loopback endpoint')
    if not path.startswith('/') or path.startswith('//') or any(c in path for c in ('\r', '\n', '#')):
        raise ValueError('path must be relative to the selected service')
    if any(p in ('.', '..') for p in urlsplit(path).path.split('/')):
        raise ValueError('relative path segments are not permitted')
    headers = {'Accept': args.accept, 'Content-Type': 'application/json'}
    if args.bearer_env:
        token = os.environ.get(args.bearer_env)
        if not token:
            raise ValueError('bearer credential environment variable is unset')
        headers['Authorization'] = 'Bearer ' + token
    if args.user_env or args.password_env:
        if args.bearer_env or not args.user_env or not args.password_env:
            raise ValueError('select either bearer or a complete basic credential pair')
        user, password = os.environ.get(args.user_env), os.environ.get(args.password_env)
        if not user or not password:
            raise ValueError('basic credential environment variables are unset')
        headers['Authorization'] = 'Basic ' + base64.b64encode((user + ':' + password).encode()).decode()
    for item in getattr(args, 'header_env', []):
        name, separator, variable = item.partition('=')
        if not separator or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise ValueError('use --header-env HEADER=ENVIRONMENT_VARIABLE')
        if name.lower() in {'host','content-length','connection','transfer-encoding','proxy-authorization','proxy-connection'}:
            raise ValueError('transport headers cannot be overridden')
        value = os.environ.get(variable)
        if value is None:
            raise ValueError('header environment variable is unset')
        if name.lower() == 'authorization' and any(k.lower() == 'authorization' for k in headers):
            raise ValueError('select one native credential source')
        headers[name] = value
    if any('\r' in value or '\n' in value for value in headers.values()):
        raise ValueError('invalid HTTP header configuration')
    context = ssl.create_default_context(cafile=args.ca_file)
    opener = build_opener(NoRedirect(), HTTPSHandler(context=context))
    req = Request(args.url.rstrip('/') + path, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=args.timeout) as response:
            data = response.read(LIMIT + 1)
    except HTTPError as error:
        # API error bodies can echo credentials, links, request bodies or customer data.
        raise ValueError('service returned HTTP ' + str(error.code)) from None
    except (URLError, TimeoutError):
        raise ValueError('service transport/TLS failed; check endpoint, trust and network') from None
    if len(data) > LIMIT:
        raise ValueError('response exceeds 16 MiB')
    return data


def kubectl(args, command):
    if not args.context:
        raise ValueError('an explicit --context is required')
    subprocess.run(['kubectl', '--context', args.context, '-n', args.namespace, *command], check=True)


def ceph_schema(value):
    """Project the Dashboard's mixed Swagger/OpenAPI metadata into OpenAPI 3."""
    def clean(item):
        if isinstance(item, dict):
            return {key: clean(child) for key, child in item.items() if child is not None}
        if isinstance(item, list):
            return [clean(child) for child in item]
        return item
    result = clean(value)
    for key in ('host', 'basePath', 'schemes'):
        result.pop(key, None)
    result['servers'] = [{'url': '/'}]
    for path in result.get('paths', {}).values():
        for method, operation in path.items():
            if method not in ('get', 'put', 'post', 'delete', 'patch', 'head', 'options'):
                continue
            for parameter in operation.get('parameters', []):
                if 'default' in parameter:
                    parameter.setdefault('schema', {})['default'] = parameter.pop('default')
                if parameter.get('in') == 'path':
                    parameter['required'] = True
                    parameter.pop('allowEmptyValue', None)
            for response in operation.get('responses', {}).values():
                for media in response.get('content', {}).values():
                    if 'type' in media and 'schema' not in media:
                        media['schema'] = {'type': media.pop('type')}
    return result


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if arguments[:1] == ["harbor"] and arguments[1:2] and arguments[1] in ("account", "robot", "member", "project", "access"):
        import harbor_access
        return harbor_access.main(arguments[1:])
    if arguments[:1] == ["workload-inputs"]:
        from workload_reader import workload_inputs
        return workload_inputs.main(arguments[1:])
    if arguments[:1] == ["images"]:
        import image_gate
        return image_gate.main(arguments[1:])
    if arguments[:1] == ["history"]:
        import check_history
        return check_history.main(arguments[1:])
    if arguments[:1] == ["app"]:
        import app_runtime
        return app_runtime.main(arguments[1:])
    if arguments[:1] == ["buffer"]:
        import buffers
        return buffers.main(arguments[1:])
    if arguments[:1] == ["doctor"]:
        import hotcheck
        return hotcheck.main(arguments[1:])
    import resources
    if arguments[:1] == ["plan"]:
        return resources.plan_cli(arguments[1:])
    groups = sorted({op.split()[0] for op in resources.OPS})
    if arguments and arguments[0] in groups:
        return resources.main(arguments)
    if arguments[:1] == ['console']:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import console
        return console.main(arguments[1:])
    if arguments[:1] == ['workflow']:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import workflow_cli
        return workflow_cli.main(arguments[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version='storagectl 1.5.0')
    commands = parser.add_subparsers(dest='service', required=True)
    commands.add_parser("plan", help="Infer storage operations from service requirements offline")
    commands.add_parser("workload-inputs", help="Serve authorized immutable attachment versions")
    commands.add_parser("images",help="Resolve reviewed images and verify local CRI pulls")
    commands.add_parser("history",help="Inspect local HOT CHECK evidence")
    commands.add_parser("app",help="Authorize live Redis and ComfyUI operations")
    commands.add_parser("buffer", help="Process-owned RAM and OpenCL GPU buffers")
    commands.add_parser("doctor", help="Production CRUD and cleanup checks")
    for group in groups:
        commands.add_parser(group, help='Customer storage operations')
    commands.add_parser('console', help='Loopback Scalar console with this operator authority')
    commands.add_parser('workflow', help='Run/resume a bounded native file workflow')
    for service in ('harbor', 'ceph', 'rclone'):
        p = commands.add_parser(service, help='Call the native API (JSON on stdout)')
        p.add_argument('--url', help='Service origin; Harbor uses /api/v2.0, Ceph uses /api paths')
        p.add_argument('--context', help='Kubernetes operator context for native Pod transport')
        p.add_argument('--namespace')
        p.add_argument('--toolbox-deployment', default='rook-ceph-tools')
        p.add_argument('--ca-file')
        p.add_argument('--allow-http', action='store_true')
        p.add_argument('--bearer-env', help='Name of an injected credential variable, never its value')
        p.add_argument('--user-env')
        p.add_argument('--password-env')
        p.add_argument('--timeout', type=float, default=30)
        p.add_argument('--accept', default='application/vnd.ceph.api.v1.0+json' if service == 'ceph' else 'application/json')
        p.add_argument('--header-env', action='append', default=[], help='Direct HTTP header from HEADER=ENVIRONMENT_VARIABLE; no credential values in argv')
        p.add_argument('--body-file', help='JSON request file or - for stdin')
        methods = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'schema']
        if service == 'harbor':
            methods += ['operations', 'describe', 'openapi', 'call']
            p.add_argument('--param', action='append', default=[], help='Path name=value')
            p.add_argument('--query', action='append', default=[], help='Query name=value')
            p.add_argument('--confirm', action='store_true', help='Approve named write operation')
        p.add_argument('method', choices=methods)
        p.add_argument('path', nargs='?')
    for service in ('rook', 'ceph-cli', 'rclone-cli'):
        p = commands.add_parser(service, help='Use the existing Kubernetes identity and native CLI')
        p.add_argument('--context', required=True)
        p.add_argument('--namespace', default=os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone") if service == 'rclone-cli' else 'rook-ceph')
        p.add_argument('arguments', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.service == 'harbor':
            if args.method in ('operations', 'describe', 'openapi', 'call'):
                import harbor_api
                result = harbor_api.resolve(args)
                if result is not None:
                    print(json.dumps(result, ensure_ascii=False))
                    return 0
            elif args.param or args.query or args.confirm:
                raise ValueError('use harbor call with named parameters')
        if getattr(args, 'context', None) and getattr(args, 'header_env', []):
            raise ValueError('--header-env uses direct HTTP transport; native context transport has its own identity')
        if args.service in ('rook', 'ceph-cli', 'rclone-cli'):
            extra = args.arguments[1:] if args.arguments[:1] == ['--'] else args.arguments
            if args.service == 'rook':
                if extra == ['schema']:
                    kubectl(args, ['get', '--raw', '/openapi/v3/apis/ceph.rook.io/v1'])
                elif (2 <= len(extra) <= 3 and extra[0] == 'get'
                      and extra[1].endswith('.ceph.rook.io')
                      and all(c.isalnum() or c in '.-' for c in extra[1])
                      and all(not value.startswith('-') for value in extra[1:])):
                    kubectl(args, extra + ['-o', 'json'])
                else:
                    raise ValueError('use rook schema or get a named ceph.rook.io storage resource; writes use supplier GitOps')
            elif args.service == 'ceph-cli':
                kubectl(args, ['exec', 'deployment/rook-ceph-tools', '--', 'ceph', *extra])
            else:
                kubectl(args, ['exec', ("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")), '-c', 'rclone', '--', 'rclone', '--config', '/etc/rclone/rclone.conf', *extra])
            return 0
        if args.method == 'schema' and (args.service == 'harbor' or not (args.context or args.url)):
            filename = 'swagger.yaml' if args.service == 'harbor' else 'openapi.json'
            sys.stdout.buffer.write((ROOT / 'api' / args.service / filename).read_bytes())
            return 0
        if args.method == 'schema':
            path = '/docs/openapi.json' if args.service == 'ceph' else '/openapi.json'
            method = 'GET'
            if args.context:
                args.namespace = args.namespace or ('rook-ceph' if args.service == 'ceph' else os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone"))
                if args.service == 'ceph':
                    raw = subprocess.check_output(['kubectl', '--context', args.context, '-n', args.namespace,
                        'exec', 'deployment/' + args.toolbox_deployment, '--', 'python3', '-c', CEPH_SCHEMA_EXPORT])
                    print(json.dumps(ceph_schema(json.loads(raw)), indent=2))
                else:
                    raw = subprocess.check_output(['kubectl', '--context', args.context, '-n', args.namespace,
                        'exec', '-i', ("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")), '-c', 'gateway', '--', 'python3', '-c', FILE_POD_REQUEST],
                        input=json.dumps({'path': path, 'method': 'GET', 'body': None}).encode())
                    sys.stdout.buffer.write(raw)
                return 0
        else:
            if not args.path:
                raise ValueError('an API path is required')
            path, method = args.path, args.method
            if args.service == 'harbor':
                path = '/api/v2.0' + path
        body = None
        if args.body_file:
            raw = sys.stdin.buffer.read(LIMIT + 1) if args.body_file == '-' else Path(args.body_file).read_bytes()
            if len(raw) > LIMIT:
                raise ValueError('request exceeds 16 MiB')
            body = json.dumps(json.loads(raw)).encode()
        if args.context and args.service == 'ceph':
            if not path.startswith('/api/'):
                raise ValueError('native Ceph API path required')
            token = os.environ.get(args.bearer_env) if args.bearer_env else None
            if args.bearer_env and not token:
                raise ValueError('bearer credential environment variable is unset')
            raw = subprocess.check_output(['kubectl', '--context', args.context, '-n', args.namespace or 'rook-ceph',
                'exec', '-i', 'deployment/' + args.toolbox_deployment, '--', 'python3', '-c', CEPH_POD_REQUEST],
                input=json.dumps({'path':path, 'method':method, 'body':json.loads(body) if body else None,
                                  'accept':args.accept, 'bearer':token}).encode())
            sys.stdout.buffer.write(raw)
            return 0
        if args.context:
            if args.service != 'rclone' or path not in ('/internal/call', '/health', '/openapi.json'):
                raise ValueError('Harbor requires direct HTTPS; file transport accepts only documented service paths')
            args.namespace = args.namespace or os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone")
            raw = subprocess.check_output(['kubectl', '--context', args.context, '-n', args.namespace,
                'exec', '-i', ("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")), '-c', 'gateway', '--', 'python3', '-c', FILE_POD_REQUEST],
                input=json.dumps({'path': path, 'method': method, 'body': json.loads(body) if body else None}).encode())
            sys.stdout.buffer.write(raw)
            return 0
        data = request(args, path, method, body)
        if args.service == 'ceph' and args.method == 'schema':
            data = json.dumps(ceph_schema(json.loads(data)), indent=2).encode()
        if data:
            sys.stdout.buffer.write(data + (b'' if data.endswith(b'\n') else b'\n'))
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        message = str(error) if isinstance(error, ValueError) else 'native CLI or local I/O failed'
        print(json.dumps({'error': message}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

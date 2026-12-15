#!/usr/bin/env python3
"""Verify native Harbor API and OCI bytes using an injected scoped robot."""
import argparse
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
import re
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, Request, build_opener, parse_http_list, parse_keqv_list
import ssl

from storagectl import NoRedirect, request


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def same_origin(origin, target):
    value = urlsplit(target)
    if target.startswith('/') and not target.startswith('//'):
        return origin + target
    base = urlsplit(origin)
    if (value.scheme, value.netloc) != (base.scheme, base.netloc) or value.username or value.fragment:
        raise ValueError('registry returned a different origin')
    return target


def verify(credential, tag, *, probe_revision=None):
    started = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    origin = credential['registry'].rstrip('/')
    url = urlsplit(origin)
    if url.scheme != 'https' or not url.hostname or url.path or url.username or url.password or url.query or url.fragment:
        raise ValueError('a credential-free HTTPS registry origin is required')
    project = credential['project']
    if not re.fullmatch(r'[a-z0-9]+(?:[._-][a-z0-9]+)*', project) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}', tag):
        raise ValueError('invalid project or smoke tag')
    # Match storagectl's noninteractive caller contract without exposing responses.
    os.environ['STRATA_SMOKE_USER'] = credential['username']
    os.environ['STRATA_SMOKE_PASSWORD'] = credential['password']
    args = SimpleNamespace(url=origin, allow_http=False, accept='application/json',
        bearer_env=None, user_env='STRATA_SMOKE_USER', password_env='STRATA_SMOKE_PASSWORD',
        ca_file=None, timeout=30)
    if not isinstance(json.loads(request(args, '/api/v2.0/projects/' + project + '/repositories')), list):
        raise ValueError('invalid repository list response')
    denied = False
    try:
        request(args, '/api/v2.0/configurations')
    except ValueError as error:
        if str(error) not in ('service returned HTTP 401', 'service returned HTTP 403'):
            raise
        denied = True
    if not denied:
        raise ValueError('project robot unexpectedly has system configuration access')
    opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def exchange(method, path, body=None, headers=None, expected=(200,)):
        target = same_origin(origin, path)
        req = Request(target, data=body, headers=headers or {}, method=method)
        try:
            with opener.open(req, timeout=30) as response:
                status, result_headers, data = response.status, response.headers, response.read(1024 * 1024 + 1)
        except HTTPError as error:
            status, result_headers, data = error.code, error.headers, b''
        except (URLError, TimeoutError):
            raise ValueError('registry transport/TLS failed') from None
        if status not in expected:
            raise ValueError('registry returned HTTP ' + str(status))
        if len(data) > 1024 * 1024:
            raise ValueError('smoke response exceeds 1 MiB')
        return result_headers, data

    headers, _ = exchange('GET', '/v2/', expected=(401,))
    challenge = headers.get('WWW-Authenticate', '')
    if not challenge.startswith('Bearer '):
        raise ValueError('native registry bearer challenge required')
    fields = parse_keqv_list(parse_http_list(challenge[len('Bearer '):]))
    realm = same_origin(origin, fields['realm'])
    if urlsplit(realm).query or not fields.get('service'):
        raise ValueError('unexpected registry token realm')
    repository = project + '/storage-interface-smoke'
    basic = 'Basic ' + base64.b64encode((credential['username'] + ':' + credential['password']).encode()).decode()
    _, body = exchange('GET', realm + '?' + urlencode({'service':fields['service'],
        'scope':'repository:' + repository + ':pull,push'}), headers={'Authorization':basic})
    token = json.loads(body)
    bearer = token.get('token') or token.get('access_token')
    if not bearer:
        raise ValueError('native registry token was not issued')
    auth = {'Authorization':'Bearer ' + bearer}
    probe_revision = probe_revision or tag
    config = json.dumps({'architecture':'amd64','os':'linux','config':{'Labels':{'strata.hot':probe_revision}},
        'rootfs':{'type':'layers','diff_ids':[]}}, separators=(',', ':')).encode()
    config_digest = digest(config)
    upload, _ = exchange('POST', '/v2/' + repository + '/blobs/uploads/', b'', auth, (202,))
    location = same_origin(origin, upload['Location'])
    location += ('&' if urlsplit(location).query else '?') + urlencode({'digest':config_digest})
    exchange('PUT', location, config, dict(auth, **{'Content-Type':'application/octet-stream'}), (201,))
    media = 'application/vnd.oci.image.manifest.v1+json'
    manifest = json.dumps({'schemaVersion':2,'mediaType':media,'config':{
        'mediaType':'application/vnd.oci.image.config.v1+json','digest':config_digest,'size':len(config)},
        'layers':[]}, separators=(',', ':')).encode()
    manifest_digest = digest(manifest)
    pushed, _ = exchange('PUT', '/v2/' + repository + '/manifests/' + tag, manifest,
        dict(auth, **{'Content-Type':media}), (201,))
    if pushed.get('Docker-Content-Digest') != manifest_digest:
        raise ValueError('pushed manifest digest differs')
    _, pulled = exchange('GET', '/v2/' + repository + '/manifests/' + manifest_digest,
        headers=dict(auth, Accept=media))
    _, blob = exchange('GET', '/v2/' + repository + '/blobs/' + config_digest, headers=auth)
    if digest(pulled) != manifest_digest or digest(blob) != config_digest:
        raise ValueError('pulled OCI bytes differ')
    exchange('GET', '/v2/' + repository + '/manifests/' + manifest_digest, expected=(401,))
    return {'apiVersion':'storage.strata-silica.com/harbor-verification/v1',
        'registry':origin,'project':project,'repository':repository,'tag':tag,
        'startedAt':started,'probeRevision':probe_revision,'caller':'project-robot',
        'manifestDigest':manifest_digest,'configDigest':config_digest,
        'nativeAPI':'passed','push':'passed','pullByDigest':'passed','byteIntegrity':'passed',
        'anonymousDenied':True,'systemConfigurationDenied':True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credential-env', default='HARBOR_INFRA_ROBOT')
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    try:
        credential = json.loads(os.environ[args.credential_env])
        if os.environ.get("GITHUB_ACTIONS") == "true":
            expected = "run-" + os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"]
            if (args.tag != expected or credential["registry"].rstrip("/") != "https://registry.re8ch.com"
                    or credential["project"] != "strata-infrastructure"):
                raise ValueError("unexpected smoke run or registry binding")
        print(json.dumps(verify(credential, args.tag), sort_keys=True))
    except ValueError as error:
        raise SystemExit('Harbor verification failed: ' + str(error)) from None
    except (KeyError, OSError):
        raise SystemExit('Harbor verification failed: credential fields or local I/O unavailable') from None

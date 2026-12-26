"""One-object consumer. Require both live namespace RBAC and an independent provider identity."""

import hashlib
import http.client
import json
import os
import re
from pathlib import Path
import ssl
import subprocess
from urllib.parse import quote, urlencode

from resources import _object_read, match_attachments, parse_grant

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
REGION = "eu-north-1"


def check(ok, stage):
    if not ok:
        raise ValueError(stage)


def kube(path, body=None):
    c = http.client.HTTPSConnection(
        "kubernetes.default.svc",
        timeout=8,
        context=ssl.create_default_context(cafile=str(SA / "ca.crt")),
    )
    try:
        headers = {
            "Authorization": "Bearer " + (SA / "token").read_text().strip(),
            "Content-Type": "application/json",
        }
        c.request(
            "POST" if body else "GET", path, json.dumps(body) if body else None, headers
        )
        response = c.getresponse()
        if response.status == 403:
            raise PermissionError("RBAC")
        check(response.status in (200, 201), "api")
        return json.loads(response.read(32768))
    finally:
        c.close()


def provider_name(spec, phase):
    providers = {"aws": "s3", "cloudflare": "r2", "gcp": "gcs"}
    provider = spec.get("provider", "aws")
    check(provider in providers, "provider")
    name = providers[provider]
    revoked = "aws-revoked" if provider == "aws" else name + "-revoked"
    check(phase in ("read", revoked, "tenant-revoked"), "phase")
    return name


def requested_scope(spec):
    provider = spec.get("provider", "aws")
    if provider == "aws":
        resource = f"arn:aws:s3:::{spec['bucket']}/pilot/fixture"
    else:
        scheme = {"cloudflare": "r2", "gcp": "gs"}[provider]
        resource = f"{scheme}://{spec['bucket']}/{spec['key']}"
    return dict(
        tenant=spec["tenant"],
        principal=spec["account"],
        provider=provider,
        providerAccount=spec["owner"],
        resource=resource,
        operation="storage.objects.get" if provider == "gcp" else "s3:GetObject",
        epoch=spec["epoch"],
    )


def live_grant(binding, spec, principal):
    namespace = spec["namespace"]
    meta = binding["metadata"]
    check(
        binding.get("immutable") is True
        and meta["uid"] == spec["uid"]
        and meta["namespace"] == namespace
        and meta["name"] == spec["name"]
        and meta["labels"]["tenancy.re8ch.com/tenant"] == spec["tenant"]
        and not meta.get("deletionTimestamp"),
        "binding",
    )
    grant = parse_grant(binding["data"]["grant"], require_expiry=True)
    check(
        principal == f"system:serviceaccount:{namespace}:{spec['account']}", "principal"
    )
    return grant


def match(binding, spec, principal):
    grant = live_grant(binding, spec, principal)
    scope = requested_scope(spec)
    service = dict(
        serviceRef=spec["service"],
        requires=[
            dict(name="data", protocol="gcs" if scope["provider"] == "gcp" else "s3")
        ],
        attachments=dict(data=scope),
    )
    return match_attachments(service, grant)["matches"][0]


def credentials(spec):
    cmd = [
        "/tmp/helper",
        "credential-process",
        "--certificate",
        "/identity/cert",
        "--private-key",
        "/identity/key",
        "--trust-anchor-arn",
        spec["anchor"],
        "--profile-arn",
        spec["profile"],
        "--role-arn",
        spec["role"],
        "--session-duration",
        "900",
        "--region",
        REGION,
    ]
    result = subprocess.run(cmd, capture_output=True, timeout=45, check=True)
    return json.loads(result.stdout)


def aws_client(spec, scope):
    import boto3

    creds = credentials(spec)
    session = boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=REGION,
    )
    arn = session.client("sts").get_caller_identity()["Arn"]
    check(
        arn.startswith(
            spec["role"].replace(":iam:", ":sts:").replace(":role/", ":assumed-role/")
            + "/"
        ),
        "role",
    )
    print("PASS restricted role", flush=True)
    s3 = session.client("s3")
    args = dict(
        Bucket=spec["bucket"],
        Key="pilot/fixture",
        ExpectedBucketOwner=scope["providerAccount"],
    )
    return s3, args


def r2_host(owner):
    check(re.fullmatch(r"[0-9a-f]{32}", owner), "account")
    return f"{owner}.r2.cloudflarestorage.com"


def r2_client(owner):
    import boto3
    from botocore.config import Config

    def field(name):
        value = (Path("/identity") / name).read_text().strip()
        check(value, "temporary credential")
        return value

    # R2 has no ExpectedBucketOwner. Pin the account in the TLS endpoint.
    return boto3.client(
        "s3",
        endpoint_url="https://" + r2_host(owner),
        region_name="auto",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        aws_access_key_id=field("accessKeyId"),
        aws_secret_access_key=field("secretAccessKey"),
        aws_session_token=field("sessionToken"),
    )


R2_DENIALS = {
    (401, "Unauthorized"),
    (403, "AccessDenied"),
    (403, "InvalidAccessKeyId"),
    (403, "InvalidToken"),
}
R2_CODES = {code for _, code in R2_DENIALS} | {
    "InvalidRequest",
    "InvalidArgument",
    "AuthorizationHeaderMalformed",
    "SignatureDoesNotMatch",
    "ExpiredRequest",
    "ExpiredToken",
    "NoSuchKey",
    "NoSuchBucket",
    "NotEntitled",
    "InternalError",
    "SlowDown",
}


def r2_error(response):
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    code = response.get("Error", {}).get("Code")
    # Never log provider messages, request identifiers or arbitrary error fields.
    return (
        status if type(status) is int and 100 <= status <= 599 else 0,
        code if isinstance(code, str) and code in R2_CODES else "Other",
    )


def wif_audience(spec):
    audience = spec["audience"]
    check(
        re.fullmatch(
            r"//iam\.googleapis\.com/projects/[1-9][0-9]*/locations/global/"
            r"workloadIdentityPools/[a-z0-9-]{4,32}/providers/[a-z0-9-]{4,32}",
            audience,
        ),
        "provider audience",
    )
    return audience


# A projected credential may be sent only to one of these fixed Google hosts.
STS_ENDPOINTS = {
    "global": "sts.googleapis.com",
    "europe-west1": "sts.europe-west1.rep.googleapis.com",
    "asia-east1": "sts.asia-east1.rep.googleapis.com",
    "africa-south1": "sts.africa-south1.rep.googleapis.com",
}


def federate(spec):
    region = spec.get("stsRegion", "global")
    check(isinstance(region, str) and region in STS_ENDPOINTS, "STS region")
    body = urlencode(
        dict(
            audience=wif_audience(spec),
            grant_type="urn:ietf:params:oauth:grant-type:token-exchange",
            requested_token_type="urn:ietf:params:oauth:token-type:access_token",
            scope="https://www.googleapis.com/auth/devstorage.read_only",
            subject_token_type="urn:ietf:params:oauth:token-type:jwt",
            subject_token=Path("/identity/token").read_text().strip(),
        )
    )
    conn = http.client.HTTPSConnection(STS_ENDPOINTS[region], timeout=15)
    try:
        conn.request(
            "POST",
            "/v1/token",
            body,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = conn.getresponse()
        print("Google STS", response.status, flush=True)
        result = json.loads(response.read(32768))
        if response.status != 200:
            code = result.get("error")
            if code in (
                "invalid_grant",
                "invalid_target",
                "invalid_request",
                "unauthorized_client",
            ):
                print("STS rejected", code)
            raise ValueError("exchange")
        check(
            result["token_type"].lower() == "bearer" and result["access_token"], "token"
        )
        return result["access_token"]
    finally:
        conn.close()


def gcs_denial(response):
    check(response.status == 403, "provider still authorized")
    try:
        document = json.loads(response.read(8192))
    except (json.JSONDecodeError, UnicodeDecodeError):
        check(response.getheader("x-guploader-uploadid"), "missing GCS trace")
        return False
    error = document["error"]
    check(
        error["code"] == 403
        and any(item.get("reason") == "forbidden" for item in error["errors"]),
        "denial reason",
    )
    return True


def gcs_read(spec, path, phase):
    token = federate(spec)
    headers = {"Authorization": "Bearer " + token, "Cache-Control": "no-cache"}
    conn = http.client.HTTPSConnection("storage.googleapis.com", timeout=15)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        print("GCS media", response.status, flush=True)
        if phase == "read":
            check(response.status == 200, "media")
            return response.read(spec["size"] + 1)
        if gcs_denial(response):
            return None
    finally:
        conn.close()

    # A download denial may be plain text. Confirm the same permission on
    # the same object through the JSON metadata API before accepting it.
    target = path.removeprefix("/download").removesuffix("?alt=media") + "?fields=size"
    conn = http.client.HTTPSConnection("storage.googleapis.com", timeout=15)
    try:
        conn.request("GET", target, headers=headers)
        response = conn.getresponse()
        print("GCS metadata", response.status, flush=True)
        check(gcs_denial(response), "expected JSON metadata denial")
    finally:
        conn.close()


def subject(spec):
    ns = (SA / "namespace").read_text().strip()
    check(ns == spec["namespace"], "namespace")
    principal = kube(
        "/apis/authentication.k8s.io/v1/selfsubjectreviews",
        dict(apiVersion="authentication.k8s.io/v1", kind="SelfSubjectReview"),
    )["status"]["userInfo"]
    check(principal["uid"] == spec["accountUID"], "subject")
    path = f"/api/v1/namespaces/{ns}/configmaps/{spec['name']}"
    print("PASS service account UID", flush=True)
    return principal, path


def run(spec, phase):
    name = provider_name(spec, phase)
    r2, gcs = name == "r2", name == "gcs"
    size = spec["size"] if r2 or gcs else 64
    check(type(size) is int and 0 < size <= 1024, "size")

    if r2 or gcs:
        check(
            "/" not in spec["bucket"]
            and _object_read("gcs" if gcs else "s3", requested_scope(spec)),
            "object",
        )
    principal, path = subject(spec)
    if gcs:
        host = "storage.googleapis.com"
        target = f"/download/storage/v1/b/{spec['bucket']}/o/{quote(spec['key'], safe='')}?alt=media"
    elif r2:
        host, target = r2_host(spec["owner"]), f"/{spec['bucket']}/{spec['key']}"
    else:
        host, target = f"{spec['bucket']}.s3.{REGION}.amazonaws.com", "/pilot/fixture"
    client = http.client.HTTPSConnection(host, timeout=12)
    try:
        client.request("HEAD", target)
        response = client.getresponse()
        if gcs:
            check(
                response.status in (401, 403)
                and response.getheader("x-guploader-uploadid"),
                "GCS endpoint",
            )
            print(f"PASS DNS TLS GCS anonymous {response.status}", flush=True)
        elif r2:
            check(
                response.status in (400, 401, 403) and response.getheader("cf-ray"),
                "R2 endpoint",
            )
            print(f"PASS DNS TLS R2 anonymous {response.status}", flush=True)
        else:
            check(
                response.status == 403 and response.getheader("x-amz-request-id"),
                "private endpoint",
            )
            print("PASS DNS TLS S3 anonymous 403", flush=True)
    finally:
        client.close()
    if phase == "tenant-revoked":
        try:
            kube(path)
        except PermissionError:
            print("PASS tenant RBAC 403 before credentials")
            return
        raise ValueError("tenant still authorized")
    scope = match(kube(path), spec, principal["username"])
    print("PASS Strata live binding", flush=True)
    if gcs:
        data = gcs_read(spec, target, phase)
        if phase == "gcs-revoked":
            check(
                match(kube(path), spec, principal["username"]) == scope, "grant changed"
            )
            print("PASS revoked GCS storage.objects.get 403")
            return
    else:
        data = s3_read(spec, phase, scope, r2, path, principal)
        if data is None:
            return
    check(
        phase == "read"
        and len(data) == size
        and hashlib.sha256(data).hexdigest() == spec["digest"],
        "content",
    )
    check(match(kube(path), spec, principal["username"]) == scope, "grant changed")
    print(f"PASS GetObject {size} bytes SHA256 and grant recheck")


def s3_read(spec, phase, scope, r2, path, principal):
    from botocore.exceptions import ClientError

    if r2:
        s3 = r2_client(scope["providerAccount"])
        args = dict(Bucket=spec["bucket"], Key=spec["key"])
    else:
        s3, args = aws_client(spec, scope)
    try:
        obj = s3.get_object(**args)
    except ClientError as error:
        if r2:
            status, code = r2_error(error.response)
            print("R2 GetObject", status, code, flush=True)
            if phase != "r2-revoked" or (status, code) not in R2_DENIALS:
                raise
            check(
                match(kube(path), spec, principal["username"]) == scope, "grant changed"
            )
            print("PASS revoked R2 GetObject", status, code)
            return None
        if phase == "aws-revoked" and error.response["Error"]["Code"] == "AccessDenied":
            print("PASS revoked GetObject AccessDenied")
            return None
        raise
    with obj["Body"] as body:
        return body.read(1025)


if __name__ == "__main__":
    try:
        run(json.loads(os.environ["BINDING"]), os.environ["PHASE"])
    except Exception as error:
        raise SystemExit("FAIL " + type(error).__name__) from None

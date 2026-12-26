"""One-object consumer. Require both live namespace RBAC and an independent provider identity."""

import hashlib
import http.client
import json
import os
import re
from pathlib import Path
import ssl
import subprocess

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


def requested_scope(spec):
    provider = spec.get("provider", "aws")
    check(provider in ("aws", "cloudflare"), "provider")
    return dict(
        tenant=spec["tenant"],
        principal=spec["account"],
        provider=provider,
        providerAccount=spec["owner"],
        resource=(
            f"r2://{spec['bucket']}/{spec['key']}"
            if provider == "cloudflare"
            else f"arn:aws:s3:::{spec['bucket']}/pilot/fixture"
        ),
        operation="s3:GetObject",
        epoch=spec["epoch"],
    )


def match(binding, spec, principal):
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
    scope = requested_scope(spec)
    service = dict(
        serviceRef=spec["service"],
        requires=[dict(name="data", protocol="s3")],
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


def run(spec, phase):
    provider = spec.get("provider", "aws")
    check(provider in ("aws", "cloudflare"), "provider")
    r2 = provider == "cloudflare"
    check(
        phase in ("read", "tenant-revoked", "r2-revoked" if r2 else "aws-revoked"),
        "phase",
    )
    size = spec["size"] if r2 else 64
    check(type(size) is int and 0 < size <= 1024, "size")

    if r2:
        check(
            "/" not in spec["bucket"] and _object_read("s3", requested_scope(spec)),
            "R2 object",
        )
    ns = (SA / "namespace").read_text().strip()
    check(ns == spec["namespace"], "namespace")
    principal = kube(
        "/apis/authentication.k8s.io/v1/selfsubjectreviews",
        dict(apiVersion="authentication.k8s.io/v1", kind="SelfSubjectReview"),
    )["status"]["userInfo"]
    check(principal["uid"] == spec["accountUID"], "subject")
    path = f"/api/v1/namespaces/{ns}/configmaps/{spec['name']}"
    print("PASS service account UID", flush=True)
    host = (
        r2_host(spec["owner"]) if r2 else f"{spec['bucket']}.s3.{REGION}.amazonaws.com"
    )
    client = http.client.HTTPSConnection(host, timeout=12)
    try:
        client.request(
            "HEAD", f"/{spec['bucket']}/{spec['key']}" if r2 else "/pilot/fixture"
        )
        response = client.getresponse()
        if r2:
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
            return
        if phase == "aws-revoked" and error.response["Error"]["Code"] == "AccessDenied":
            print("PASS revoked GetObject AccessDenied")
            return
        raise
    with obj["Body"] as body:
        data = body.read(1025)
    check(
        phase == "read"
        and len(data) == size
        and hashlib.sha256(data).hexdigest() == spec["digest"],
        "content",
    )
    check(match(kube(path), spec, principal["username"]) == scope, "grant changed")
    print(f"PASS GetObject {size} bytes SHA256 and grant recheck")


if __name__ == "__main__":
    try:
        run(json.loads(os.environ["BINDING"]), os.environ["PHASE"])
    except Exception as error:
        raise SystemExit("FAIL " + type(error).__name__) from None

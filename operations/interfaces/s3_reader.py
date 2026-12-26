"""One-object consumer. Require both live namespace RBAC and a matching AWS session."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
from datetime import datetime, timezone

from resources import match_attachments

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
    grant = json.loads(binding["data"]["grant"])
    expiry = datetime.fromisoformat(grant.pop("expiresAt"))
    check(expiry > datetime.now(timezone.utc), "expiry")
    check(
        principal == f"system:serviceaccount:{namespace}:{spec['account']}", "principal"
    )
    scope = dict(
        tenant=spec["tenant"],
        principal=spec["account"],
        provider="aws",
        providerAccount=spec["owner"],
        resource=f"arn:aws:s3:::{spec['bucket']}/pilot/fixture",
        operation="s3:GetObject",
        epoch=spec["epoch"],
    )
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


def run(spec, phase):

    ns = (SA / "namespace").read_text().strip()
    check(ns == spec["namespace"], "namespace")
    principal = kube(
        "/apis/authentication.k8s.io/v1/selfsubjectreviews",
        dict(apiVersion="authentication.k8s.io/v1", kind="SelfSubjectReview"),
    )["status"]["userInfo"]
    check(principal["uid"] == spec["accountUID"], "subject")
    path = f"/api/v1/namespaces/{ns}/configmaps/{spec['name']}"
    print("PASS service account UID", flush=True)
    host = f"{spec['bucket']}.s3.{REGION}.amazonaws.com"
    client = http.client.HTTPSConnection(host, timeout=12)
    try:
        client.request("HEAD", "/pilot/fixture")
        response = client.getresponse()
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
    import boto3
    from botocore.exceptions import ClientError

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
    try:
        obj = s3.get_object(**args)
    except ClientError as error:
        if phase == "aws-revoked" and error.response["Error"]["Code"] == "AccessDenied":
            print("PASS revoked GetObject AccessDenied")
            return
        raise
    with obj["Body"] as body:
        data = body.read(1025)
    check(
        phase == "read"
        and len(data) == 64
        and hashlib.sha256(data).hexdigest() == spec["digest"],
        "content",
    )
    check(match(kube(path), spec, principal["username"]) == scope, "grant changed")
    print("PASS GetObject 64 bytes SHA256 and grant recheck")


if __name__ == "__main__":
    try:
        run(json.loads(os.environ["BINDING"]), os.environ["PHASE"])
    except Exception as error:
        raise SystemExit("FAIL " + type(error).__name__) from None

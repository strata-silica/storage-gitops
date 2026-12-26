"""One-object, create-only relay. No list, sync, delete or overwrite operation."""

import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

from resources import _object_read, parse_grant
from s3_job import sandbox, secret_volume, wif_volume
from s3_reader import (
    REGION,
    check,
    gcs_read,
    kube,
    live_grant,
    r2_host,
    r2_error,
    subject,
    wif_audience,
)


def endpoint(item):
    provider = item["provider"]
    required = {"provider", "bucket", "key", "owner"}
    if provider == "gcp":
        required |= {"audience", "generation"}
        check(set(item) in (required, required | {"stsRegion"}), "GCS fields")
        wif_audience(item)
        check(re.fullmatch("[1-9][0-9]{0,19}", item["generation"]), "generation")
        check(item["key"] == "favicon.svg", "source")
    else:
        check(set(item) == required, "endpoint fields")
        check(
            re.fullmatch(r"pilot/strata-250/[a-f0-9]{32}/favicon\.svg", item["key"]),
            "pilot key",
        )
    prefix = {"gcp": "gs://", "cloudflare": "r2://", "aws": "arn:aws:s3:::"}[provider]
    scope = dict(
        provider=provider,
        providerAccount=item["owner"],
        resource=prefix + item["bucket"] + "/" + item["key"],
        operation="storage.objects.get" if provider == "gcp" else "s3:GetObject",
    )
    check(
        "/" not in item["bucket"]
        and _object_read("gcs" if provider == "gcp" else "s3", scope),
        "endpoint",
    )
    return scope["operation"]


def grant(spec):
    src, dst = spec["source"], spec["destination"]
    pair = (src["provider"], dst["provider"])
    check(pair in (("gcp", "cloudflare"), ("cloudflare", "aws")), "direction")
    if pair[0] == "cloudflare":
        check(src["key"] == dst["key"], "pilot mismatch")
    check(type(spec["size"]) is int and spec["size"] == 227, "size")
    check(re.fullmatch("[a-f0-9]{64}", spec["digest"]), "digest")
    check(type(spec["epoch"]) is int and spec["epoch"] > 0, "epoch")
    return dict(
        serviceRef=spec["service"],
        tenant=spec["tenant"],
        namespace=spec["namespace"],
        principal=spec["account"],
        accountUID=spec["accountUID"],
        epoch=spec["epoch"],
        expiresAt=spec["expiry"],
        active=True,
        source=dict(src, operations=[endpoint(src)]),
        destination=dict(
            dst, operations=["s3:PutObject", endpoint(dst)], ifNoneMatch="*"
        ),
        size=spec["size"],
        digest=spec["digest"],
    )


def job(spec, phase, code, r2Secret, awsSecret=None):
    grant(spec)
    check(phase in ("copy", "replay", "verify"), "phase")
    identities = []
    if phase != "verify":
        if spec["source"]["provider"] == "gcp":
            identities.append(wif_volume(spec["source"]))
        else:
            check(r2Secret != awsSecret, "shared secret")
            identities.append(secret_volume("cloudflare", r2Secret))
    if spec["destination"]["provider"] == "aws":
        identities.append(secret_volume("aws", awsSecret))
    else:
        identities.append(secret_volume("cloudflare", r2Secret))
    return sandbox(
        spec, phase, code, "strata-object-relay", "/code/relay.py", identities, sdk=True
    )


def client(item):
    import boto3
    from botocore.config import Config

    provider = item["provider"]
    aws = provider == "aws"
    host = f"s3.{REGION}.amazonaws.com" if aws else r2_host(item["owner"])

    def credential(key):
        value = (Path("/") / provider / key).read_text().strip()
        check(value, "temporary credential")
        return value

    return boto3.client(
        "s3",
        endpoint_url="https://" + host,
        region_name=REGION if aws else "auto",
        aws_access_key_id=credential("accessKeyId"),
        aws_secret_access_key=credential("secretAccessKey"),
        aws_session_token=credential("sessionToken"),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"total_max_attempts": 1},
            connect_timeout=10,
            read_timeout=15,
            request_checksum_calculation="when_required",
        ),
    )


def args(item):
    options = dict(Bucket=item["bucket"], Key=item["key"])
    if item["provider"] == "aws":
        options["ExpectedBucketOwner"] = item["owner"]
    return options


def read(item, spec):
    if item["provider"] == "gcp":
        path = (
            f"/download/storage/v1/b/{item['bucket']}/o/{quote(item['key'], safe='')}"
        )
        data = gcs_read(
            dict(item, size=spec["size"]),
            path + "?alt=media&generation=" + item["generation"],
            "read",
        )
    else:
        response = client(item).get_object(**args(item))
        with response["Body"] as stream:
            check(response["ContentLength"] == spec["size"], "length")
            data = stream.read(spec["size"] + 1)
    check(
        len(data) == spec["size"]
        and hashlib.sha256(data).hexdigest() == spec["digest"],
        "content",
    )
    print("PASS", item["provider"], "GET 227 bytes SHA256", flush=True)
    return data


def create(dst, data, phase):
    from botocore.exceptions import ClientError

    try:
        response = client(dst).put_object(**args(dst), Body=data, IfNoneMatch="*")
    except ClientError as exc:
        status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
        print("Conditional PUT", status)
        check(
            phase == "replay"
            and status == 412
            and exc.response["Error"]["Code"] == "PreconditionFailed",
            "replay",
        )
        return
    check(
        phase == "copy" and response["ResponseMetadata"]["HTTPStatusCode"] == 200,
        "create",
    )
    print("Conditional PUT 200", flush=True)


def run(spec, phase):
    check(phase in ("copy", "replay", "verify"), "phase")
    requested = json.dumps(grant(spec))
    principal, path = subject(spec)

    def authorize():
        binding = kube(path)
        actual = live_grant(binding, spec, principal["username"])
        # Both time bounds apply, even when the live grant lasts longer.
        expected = parse_grant(requested, require_expiry=True)
        check(
            json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "grant",
        )

    authorize()
    print("PASS live relay binding", flush=True)
    if phase == "verify":
        read(spec["destination"], spec)
    else:
        data = read(spec["source"], spec)
        authorize()
        create(spec["destination"], data, phase)
    authorize()
    print("PASS relay", phase, "and grant recheck")


if __name__ == "__main__":
    try:
        run(json.loads(os.environ["BINDING"]), os.environ["PHASE"])
    except Exception as error:
        response = getattr(error, "response", None)
        if isinstance(response, dict):
            print("S3 API", *r2_error(response))
        raise SystemExit("FAIL " + type(error).__name__) from None

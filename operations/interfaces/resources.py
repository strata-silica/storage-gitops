"""Customer operations. No GitHub or Kubernetes desired-state writes."""

import argparse
from datetime import datetime, timezone
import json
import re
import subprocess
from urllib.parse import quote

CEPH_VERSIONS = {"volume list": "2.0", "bucket list": "1.1"}
IMAGE = "/api/block/image"
SUB = "/api/cephfs/subvolume"
ART = "/api/v2.0/projects/{project}/repositories/{repository}/artifacts/{reference}"
OVERVIEW = "?with_scan_overview=true&with_sbom_overview=true&with_signature=true&with_accessory=true"
# provider, native path, required input fields, native body (None means GET)
OPS = {
    "volume list": (
        "ceph",
        IMAGE + "?pool_name={pool}&limit=100&offset={offset}",
        "pool offset",
        None,
    ),
    "volume create": (
        "ceph",
        IMAGE,
        "pool name size",
        {"pool_name": "pool", "name": "name", "size": "size"},
    ),
    "volume inspect": ("ceph", IMAGE + "/{pool}%2F{name}", "pool name", None),
    "snapshot create": (
        "ceph",
        IMAGE + "/{pool}%2F{name}/snap",
        "pool name snapshot",
        {"snapshot_name": "snapshot", "mirrorImageSnapshot": False},
    ),
    "snapshot clone": (
        "ceph",
        IMAGE + "/{pool}%2F{name}/snap/{snapshot}/clone",
        "pool name snapshot targetPool target",
        {"child_pool_name": "targetPool", "child_image_name": "target"},
    ),
    "filesystem list": ("ceph", "/api/cephfs", "", None),
    "filesystem shares": ("ceph", SUB + "/{filesystem}", "filesystem", None),
    "filesystem create-share": (
        "ceph",
        SUB,
        "filesystem name",
        {"vol_name": "filesystem", "subvol_name": "name"},
    ),
    "filesystem snapshot": (
        "ceph",
        SUB + "/snapshot",
        "filesystem name snapshot",
        {"vol_name": "filesystem", "subvol_name": "name", "snap_name": "snapshot"},
    ),
    "filesystem clone": (
        "ceph",
        SUB + "/snapshot/clone",
        "filesystem name snapshot target",
        {
            "vol_name": "filesystem",
            "subvol_name": "name",
            "snap_name": "snapshot",
            "clone_name": "target",
        },
    ),
    "bucket list": ("ceph", "/api/rgw/bucket?stats=true&uid={owner}", "owner", None),
    "bucket create": (
        "ceph",
        "/api/rgw/bucket",
        "name owner",
        {"bucket": "name", "uid": "owner"},
    ),
    "capacity inspect": ("ceph", "/api/health/get_cluster_capacity", "", None),
    "task list": ("ceph", "/api/task", "", None),
    "pool list": (
        "rook",
        "/apis/ceph.rook.io/v1/namespaces/{namespace}/cephblockpools",
        "namespace",
        None,
    ),
    "registry health": ("harbor", "/api/v2.0/health", "", None),
    "registry create": (
        "harbor",
        "/api/v2.0/projects",
        "project",
        {"project_name": "project", "public": False},
    ),
    "registry summary": (
        "harbor",
        "/api/v2.0/projects/{project}/summary",
        "project",
        None,
    ),
}
for action, suffix, body in [
    ("inspect", OVERVIEW, None),
    ("scan", "/scan", {"scan_type": "=vulnerability"}),
    ("generate-sbom", "/scan", {"scan_type": "=sbom"}),
    ("sbom", OVERVIEW, None),
    ("vulnerabilities", "/additions/vulnerabilities", None),
    ("accessories", "/accessories", None),
]:
    OPS["artifact " + action] = (
        "harbor",
        ART + suffix,
        "project repository reference",
        body,
    )
for action in ["plan", "copy", "verify", "backup", "restore"]:
    OPS["transfer " + action] = ("rclone", "", "source destination", {})

NAME = r"^[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127}$"
PATTERNS = {
    "repository": r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$",
    "reference": r"^(sha256:[a-f0-9]{64}|[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127})$",
    "size": r"^[1-9][0-9]{0,17}(Ki|Mi|Gi|Ti)?$",
    "offset": r"^(0|[1-9][0-9]{0,8})$",
}
for key in ("source", "destination"):
    PATTERNS[key] = (
        r"^[a-zA-Z0-9_][a-zA-Z0-9_-]*:[a-zA-Z0-9_][a-zA-Z0-9_.-]*(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$"
    )


def route(op):
    return "/v1/" + op.replace(" ", "/")


ROUTES = {route(op): op for op in OPS}


SCHEMAS = {
    "StorageResult": {
        "type": "object",
        "required": ["state", "nativeStatus", "result"],
        "properties": {
            "state": {"type": "string", "enum": ["submitted", "completed"]},
            "nativeStatus": {"type": "integer"},
            "result": {"nullable": True},
        },
    },
    "TransferResult": {
        "type": "object",
        "required": ["state", "source", "destination", "sourceRetained"],
        "properties": {
            "state": {"type": "string", "enum": ["preview", "verified"]},
            "source": {"type": "string"},
            "destination": {"type": "string"},
            "sourceRetained": {"type": "boolean"},
        },
    },
    "StorageError": {
        "type": "object",
        "required": ["error"],
        "properties": {
            "error": {"type": "string"},
            "provider": {"type": "string"},
            "nativeStatus": {"type": "integer"},
        },
    },
}


def operation_id(op):
    return "storage_" + op.replace(" ", "_").replace("-", "_")


def contracts():
    paths = {}
    for op, (provider, _, fields, body) in OPS.items():
        props = {
            k: {"type": "string", "pattern": PATTERNS.get(k, NAME), "maxLength": 1024}
            for k in fields.split()
        }
        item = {
            "tags": [op.split()[0]],
            "operationId": operation_id(op),
            "summary": op + " via " + provider,
            "responses": {
                "200": {
                    "description": "Provider result or verified transfer",
                    "content": {
                        "application/json": {
                            "schema": {"type": "object", "additionalProperties": True}
                        }
                    },
                },
                "202": {
                    "description": "Submitted only. Inspect the resource or native task before proceeding."
                },
                "default": {
                    "description": "Invalid input or provider failure. Do not replay ambiguous writes."
                },
            },
        }

        def response(name):
            return {
                "application/json": {"schema": {"$ref": "#/components/schemas/" + name}}
            }

        item["responses"]["200"]["content"] = response(
            "TransferResult" if provider == "rclone" else "StorageResult"
        )
        item["responses"]["default"]["content"] = response("StorageError")
        if (provider == "ceph" and body is not None) or op in (
            "artifact scan",
            "artifact generate-sbom",
        ):
            item["responses"]["202"]["content"] = response("StorageResult")
        else:
            del item["responses"]["202"]
        if provider == "rclone":
            item["description"] = (
                "Use configured remote:directory paths in the operator context. Plan runs a dry run. Copy, backup and restore use immutable copy and one-way download verification. Verify only checks. Destination extras are retained."
            )
        if "size" in props:
            props["size"]["example"] = "32Gi"
        if body is None:
            item["parameters"] = [
                {"name": k, "in": "query", "required": True, "schema": v}
                for k, v in props.items()
            ]
        else:
            item["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": list(props),
                            "properties": props,
                        }
                    }
                },
            }
        paths[route(op)] = {"get" if body is None else "post": item}
    return paths


def validate(op, values):
    provider, _, fields, _ = OPS[op]
    if not isinstance(values, dict) or set(values) != set(fields.split()):
        raise ValueError("required fields: " + fields)
    for k, v in values.items():
        if (
            not isinstance(v, str)
            or len(v) > 1024
            or not re.fullmatch(PATTERNS.get(k, NAME), v)
        ):
            raise ValueError("invalid " + k)
    if provider == "rclone":
        src, dst = values["source"], values["destination"]
        if any((a + "/").startswith(b + "/") for a, b in [(src, dst), (dst, src)]):
            raise ValueError("overlapping paths")
    if "size" in values:
        size_bytes(values["size"])


def size_bytes(value):
    number, unit = re.fullmatch(r"([0-9]+)(.*)", value).groups()
    size = int(number) * 1024 ** ["", "Ki", "Mi", "Gi", "Ti"].index(unit)
    if size >= 2**63:
        raise ValueError("size overflow")
    return size


def run(bridge, op, values):
    validate(op, values)
    provider, path, _, mapping = OPS[op]
    if provider == "rclone":
        action = op.split()[1]
        if action != "verify":
            bridge.command(
                dict(
                    values,
                    command="copy",
                    options={"dryRun": action == "plan", "immutable": True},
                )
            )
        if action != "plan":
            bridge.command(
                dict(
                    values, command="check", options={"download": True, "oneWay": True}
                )
            )
        return 200, dict(
            values,
            state="preview" if action == "plan" else "verified",
            sourceRetained=True,
        )
    path = path.format(
        **{
            k: quote(quote(v, safe=""), safe="")
            if k == "repository"
            else quote(v, safe=":")
            for k, v in values.items()
        }
    )
    data = None
    if mapping is not None:
        payload = {
            k: (values[v] if v in values else v[1:] if isinstance(v, str) else v)
            for k, v in mapping.items()
        }
        if "size" in payload:
            payload["size"] = size_bytes(payload["size"])
        data = json.dumps(payload).encode()

    def call(url):
        status, headers, raw = bridge.native(
            provider,
            url,
            "GET" if data is None else "POST",
            data,
            {
                "Content-Type": "application/json",
                "Accept": f"application/vnd.ceph.api.v{CEPH_VERSIONS.get(op, '1.0')}+json"
                if provider == "ceph"
                else "application/json",
            },
        )
        if not 200 <= status < 300:
            return (status if status >= 400 else 502), {
                "error": "provider_rejected",
                "provider": provider,
                "nativeStatus": status,
            }
        result = json.loads(raw) if raw.strip() else None
        pending = (
            status == 202
            or op in ("artifact scan", "artifact generate-sbom")
            or (provider == "ceph" and data is not None)
        )
        return (202 if pending else 200), {
            "state": "submitted" if pending else "completed",
            "nativeStatus": status,
            "result": result,
        }

    status, response = call(path)
    if op == "artifact sbom" and status == 200:
        digest = ((response["result"] or {}).get("sbom_overview") or {}).get(
            "sbom_digest", ""
        )
        if not re.fullmatch("sha256:[a-f0-9]{64}", digest or ""):
            return 409, {"error": "sbom_not_ready"}
        return call(path.rsplit("/", 1)[0] + "/" + digest + "/additions/sbom")
    return status, response


def http(bridge, path, method, query, data):
    op = ROUTES[path]
    if OPS[op][3] is None:
        if method != "GET" or data or any(len(v) != 1 for v in query.values()):
            raise ValueError("GET with unique parameters required")
        values = {k: v[0] for k, v in query.items()}
    else:
        if method != "POST" or query:
            raise ValueError("POST with JSON required")
        values = json.loads(data or b"{}")
    return run(bridge, op, values)


def main(argv):
    import console

    p = argparse.ArgumentParser(prog="storagectl " + argv[0])
    actions = p.add_subparsers(dest="action", required=True)
    for op, (_, _, fields, _) in OPS.items():
        group, action = op.split()
        if group != argv[0]:
            continue
        a = actions.add_parser(action)
        for field in fields.split():
            a.add_argument(
                "--" + re.sub("[A-Z]", lambda m: "-" + m[0].lower(), field),
                dest=field,
                required=field != "offset",
                default="0",
            )
        provider = OPS[op][0]
        if provider in ("rclone", "rook"):
            a.add_argument("--context", required=True)
        else:
            target = a.add_mutually_exclusive_group(required=True)
            target.add_argument("--" + provider + "-url")
            a.add_argument("--ca-file")
            a.set_defaults(allow_http=False, context=None)
            if provider == "ceph":
                target.add_argument("--context")
                a.add_argument("--ceph-token-env", default="CEPH_API_TOKEN")
            else:
                a.add_argument("--harbor-user-env", default="HARBOR_ROBOT_USER")
                a.add_argument("--harbor-password-env", default="HARBOR_ROBOT_PASSWORD")
    args = p.parse_args(argv[1:])
    op = argv[0] + " " + args.action
    try:
        status, out = run(
            console.Bridge(args), op, {k: getattr(args, k) for k in OPS[op][2].split()}
        )
    except console.InterfaceError as e:
        status, out = e.status, {"error": e.category, "status": e.status, "operation": op}
    except (ValueError, TypeError, OSError, subprocess.SubprocessError):
        status, out = (
            400,
            {"error": "invalid_input_or_unknown_outcome", "operation": op},
        )
    print(json.dumps(out))
    return int(status >= 400)


# Only consumption requirements select storage. A published endpoint does not.
# Catalog ServiceRef is opaque metadata, never a provider resource name.
SERVICE_REF = r"^[a-z0-9][a-z0-9._/-]{2,127}$"
STORAGE_PROTOCOLS = {
    "s3": "bucket create",
    "posix": "filesystem create-share",
    "block": "volume create",
    "oci": "registry create",
}


def _requirements(service):
    if not isinstance(service, dict) or set(service) != {"serviceRef", "requires"}:
        raise ValueError("expected serviceRef and requires")
    ref, needs = service["serviceRef"], service["requires"]
    if not isinstance(ref, str) or not re.fullmatch(SERVICE_REF, ref):
        raise ValueError("invalid serviceRef")
    if not isinstance(needs, list):
        raise ValueError("requires must be a list")
    names = set()
    for need in needs:
        if not isinstance(need, dict) or need.keys() - {"name", "protocol", "shared", "capacity"}:
            raise ValueError("unsupported requirement field")
        name = need.get("name")
        if not isinstance(name, str) or not re.fullmatch(NAME, name) or name in names:
            raise ValueError("invalid or duplicate requirement name")
        names.add(name)
    return ref, needs


def plan_service(service):
    ref, needs = _requirements(service)
    plans = {}
    for need in needs:
        name, protocol = need["name"], need["protocol"]
        if not isinstance(protocol, str) or protocol not in STORAGE_PROTOCOLS:
            raise ValueError("unsupported protocol")
        if "shared" in need and (protocol not in ("posix", "block")
                                 or type(need["shared"]) is not bool
                                 or (protocol == "block" and need["shared"])):
            raise ValueError("incompatible sharing requirement")
        op = STORAGE_PROTOCOLS[protocol]
        provider, _, fields, _ = OPS[op]
        supplied = {}
        plan = dict(requirement=need, operation=op, provider=provider, arguments=supplied)
        if "capacity" in need:
            size = need["capacity"]
            if not isinstance(size, str) or not re.fullmatch(PATTERNS["size"], size):
                raise ValueError("invalid capacity")
            plan["capacityBytes"] = size_bytes(size)
            if "size" in fields.split():
                supplied["size"] = size
            else:
                # Never misrepresent an unbounded create as enforcing a quota.
                plan["requiresQuotaBinding"] = True
        plan["requiresBinding"] = [f for f in fields.split() if f not in supplied]
        plans[name] = plan
    return dict(serviceRef=ref, plans=[plans[k] for k in sorted(plans)])


def bind_service(service, bindings):
    """Resolve provider arguments without granting authority or writing resources."""
    result = plan_service(service)
    plans = result["plans"]
    if not isinstance(bindings, dict) or set(bindings) != {"serviceRef", "resources"}:
        raise ValueError("expected serviceRef and resources")
    entries = bindings["resources"]
    if bindings["serviceRef"] != result["serviceRef"] or not isinstance(entries, dict):
        raise ValueError("invalid service binding")
    if set(entries) != {plan["requirement"]["name"] for plan in plans}:
        raise ValueError("bindings must match requirements")
    for plan in plans:
        if plan.get("requiresQuotaBinding"):
            raise ValueError("provider quota binding required")
        entry = entries[plan["requirement"]["name"]]
        if not isinstance(entry, dict) or set(entry) != set(plan["requiresBinding"]):
            raise ValueError("invalid resource binding fields")
        plan["arguments"].update(entry)
        validate(plan["operation"], plan["arguments"])
        plan["requiresBinding"] = []
    return result


# Attachment protocols never select provisioning operations.
_OBJECT_READS = {
    "aws": ("s3", "s3:GetObject", r"[0-9]{12}", "arn:aws:s3:::"),
    "gcp": ("gcs", "storage.objects.get", r"[a-z][a-z0-9-]{4,28}[a-z0-9]", "gs://"),
    "cloudflare": ("s3", "s3:GetObject", r"[0-9a-f]{32}", "r2://"),
    "azure": ("blob", "Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read",
              r"[a-z0-9]{3,24}", "https://{account}.blob.core.windows.net/"),
}


def _object_read(protocol, scope):
    provider, account, resource = (scope[k] for k in ("provider", "providerAccount", "resource"))
    if not all(isinstance(x, str) for x in (provider, account, resource)) or provider not in _OBJECT_READS:
        return False
    expected, operation, pattern, base = _OBJECT_READS[provider]
    if protocol != expected or scope["operation"] != operation or not re.fullmatch(pattern, account):
        return False
    prefix = base.format(account=account)
    if not resource.startswith(prefix):
        return False
    bucket, *parts = resource[len(prefix):].split("/")
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket)
                and (provider != "azure" or "--" not in bucket)
                and parts and all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.-]+", part)
                                  for part in parts))


def match_attachments(service, snapshot):
    """Compare proposed reads with an independent grant snapshot. Never issue access."""
    if not isinstance(service, dict) or set(service) != {"serviceRef", "requires", "attachments"}:
        raise ValueError("expected attachment requirements")
    ref, needs = _requirements({k: service[k] for k in ("serviceRef", "requires")})
    names = {need["name"] for need in needs}
    requested = service["attachments"]
    if not names or not isinstance(requested, dict) or set(requested) != names:
        raise ValueError("attachments must cover every requirement")
    if (not isinstance(snapshot, dict) or set(snapshot) != {"serviceRef", "grants"}
            or snapshot["serviceRef"] != service["serviceRef"]
            or not isinstance(snapshot["grants"], dict) or set(snapshot["grants"]) != names):
        raise ValueError("grant scope mismatch")
    matches = []
    for need in sorted(needs, key=lambda item: item["name"]):
        if set(need) != {"name", "protocol"}:
            raise ValueError("only existing object reads are supported")
        name = need["name"]
        scope, grant = requested[name], snapshot["grants"][name]
        fields = {"tenant", "principal", "provider", "providerAccount", "resource", "epoch", "operation"}
        if not isinstance(scope, dict) or set(scope) != fields:
            raise ValueError("invalid attachment scope")
        if (any(not isinstance(scope[k], str) or not re.fullmatch(NAME, scope[k])
                for k in ("tenant", "principal"))
                or not _object_read(need["protocol"], scope)
                or type(scope["epoch"]) is not int or scope["epoch"] < 1):
            raise ValueError("unsupported attachment scope")
        if (not isinstance(grant, dict) or set(grant) != (fields - {"operation"}) | {"operations", "active"}
                or grant["active"] is not True or type(grant["epoch"]) is not int
                or grant["operations"] != [scope["operation"]]
                or any(grant[k] != scope[k] for k in fields - {"operation"})):
            raise ValueError("missing, inactive or mismatched delegation")
        matches.append(dict(name=name, **scope))
    return dict(serviceRef=ref, matches=matches, activated=False, retainOnDetach=True)


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def parse_grant(raw, *, require_expiry):
    snapshot = json.loads(raw, object_pairs_hook=unique_fields)
    if not isinstance(snapshot, dict):
        raise ValueError("invalid grant snapshot")
    if require_expiry or "expiresAt" in snapshot:
        value = snapshot.pop("expiresAt", None)
        if not isinstance(value, str):
            raise ValueError("missing or invalid expiry")
        expiry = datetime.fromisoformat(value)
        if expiry.utcoffset() is None or expiry <= datetime.now(timezone.utc):
            raise ValueError("expired or timezone missing")
    return snapshot


def plan_cli(argv):
    import sys

    parser = argparse.ArgumentParser(prog="storagectl plan")
    parser.add_argument("--file", default="-", help="Service requirements JSON, default stdin")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--attach-only", help="Compare existing object reads with an offline grant snapshot")
    modes.add_argument("--bindings", help="Validate provider bindings from JSON file")
    args = parser.parse_args(argv)

    try:
        if args.file == "-":
            raw = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8") as source:
                raw = source.read()
        service = json.loads(raw, object_pairs_hook=unique_fields)
        if args.attach_only is not None:
            with open(args.attach_only, encoding="utf-8") as source:
                result = match_attachments(service, parse_grant(source.read(), require_expiry=False))
        elif args.bindings:
            with open(args.bindings, encoding="utf-8") as source:
                result = bind_service(service, json.load(source, object_pairs_hook=unique_fields))
        else:
            result = plan_service(service)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))

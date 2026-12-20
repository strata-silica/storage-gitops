"""Customer operations. No GitHub or Kubernetes desired-state writes."""

import argparse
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

"""Runtime Harbor administration. Only operator-configured delivery aliases are accepted."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from urllib.parse import urlsplit
import threading
import sys
from uuid import UUID

from console import exchange, InterfaceError
from harbor_identity import inspect_identity, REGISTRY, HUB

ROLES = {
    "guest": 3,
    "developer": 2,
    "maintainer": 4,
    "project-admin": 1,
    "limited-guest": 5,
}
OPS = {
    "project list": "",
    "project create": "project",
    "account list": "",
    "account create": "name email sink",
    "account inspect": "id",
    "account delete": "id confirm",
    "member list": "project",
    "member grant": "project user role",
    "member update": "project id role",
    "member revoke": "project id confirm",
    "robot list": "project page",
    "robot create": "project name plan days sink",
    "robot inspect": "project id",
    "robot rotate": "project id plan sink confirm",
    "robot revoke": "project id confirm",
    "robot enable": "project id confirm",
    "robot delete": "project id confirm",
    "access verify": "project repository digest sink",
    "access audit": "project page",
}
PREFIX = "/v1/harbor/access/"
LOCK = threading.Lock()


def scopes(plan):
    access = [("repository", "pull"), ("repository", "list")]
    if plan in ("build-push", "build-tools"):
        access.extend(
            [
                ("repository", "push"),
                ("artifact", "list"),
                ("artifact", "read"),
                ("artifact-addition", "read"),
                ("accessory", "list"),
                ("project", "read"),
            ]
        )
    if plan == "build-tools":
        access.extend([("sbom", "create"), ("sbom", "read"), ("tag", "create"),
                       ("tag", "list"), ("tag", "delete"), ("log", "list")])
    return [dict(resource=r, action=a, effect="allow") for r, a in access]


def validate(op, args):
    if not isinstance(args, dict) or set(args) != set(OPS[op].split()):
        raise ValueError("unexpected arguments")
    for k, v in args.items():
        if k in ("id", "user", "days", "page"):
            if type(v) is not int or not 1 <= v <= (90 if k == "days" else 2147483647):
                raise ValueError("invalid number")
        elif k == "digest":
            if not isinstance(v, str) or not re.fullmatch("sha256:[a-f0-9]{64}", v):
                raise ValueError()
        elif k == "confirm":
            if v is not True:
                raise ValueError("explicit confirmation required")
        elif (
            not isinstance(v, str)
            or not re.fullmatch(
                r"[^\s@]{1,64}@[^\s@]{1,189}"
                if k == "email"
                else r"[a-z0-9][a-z0-9_.-]{0,62}",
                v,
            )
            or ".." in v
        ):
            raise ValueError("invalid field")
    if "role" in args and args["role"] not in ROLES:
        raise ValueError("invalid role")
    if args.get("plan", "pull") not in ("pull", "build-push", "build-tools"):
        raise ValueError("invalid plan")


def destination(alias, origin, project, plan):
    sink = json.loads(os.environ.get("STORAGE_HARBOR_SINKS", "{}"))[alias]
    if (sink["registry"], sink["project"], sink["plan"]) != (origin, project, plan):
        raise ValueError("destination scope mismatch")
    path = Path(sink["directory"])
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("invalid path")
    meta = path.stat()
    if (
        not stat.S_ISDIR(meta.st_mode)
        or meta.st_uid != os.geteuid()
        or meta.st_mode & 0o077
    ):
        raise ValueError("protected operator directory required")
    return path


def deliver(path, host, username, password, account=False):
    if not username or not password:
        raise ValueError("missing credential")
    if account:
        payload = {"username": username, "password": password}
    else:
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
        payload = {"auths": {host: {"auth": encoded}}}
    target = path / ("account.json" if account else "config.json")
    with tempfile.NamedTemporaryFile(dir=path, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(json.dumps(payload).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def fields(row, keys):
    return {k: row[k] for k in keys.split() if k in row}


def verify_release(origin, args):
    """Verify an already published artifact using only the delegated pull identity."""
    import hashlib
    import subprocess
    import check_history
    from urllib.parse import urlencode
    from urllib.request import parse_http_list, parse_keqv_list

    project, repository = args["project"], args["repository"]
    host = urlsplit(origin).netloc
    ref = project + "/" + repository
    digest = args["digest"]
    run = check_history.Run(
        "harbor", origin + "/" + ref + "@" + digest, "release-acceptance"
    )
    result = {"passed": False, "phase": "pull-binding", "cleanup": "verified"}
    try:
        path = destination(args["sink"], origin, project, "pull")
        binding = json.loads(os.environ["STORAGE_HARBOR_SINKS"])[args["sink"]]
        if binding["repository"] != repository:
            raise ValueError("repository outside delivery scope")
        cfg = path / "config.json"
        if cfg.is_symlink() or not cfg.is_file() or cfg.stat().st_mode & 0o077:
            raise ValueError("invalid pull destination")
        auth = json.loads(cfg.read_bytes())["auths"][host]["auth"]
        result["phase"] = "authenticate"
        code, headers, _ = exchange(origin, "/v2/", "GET", None, {})
        challenge = {k.lower(): v for k, v in headers.items()}.get(
            "www-authenticate", ""
        )
        if code != 401 or not challenge.startswith("Bearer "):
            raise ValueError()
        opts = parse_keqv_list(parse_http_list(challenge[7:]))
        if opts["realm"] != origin + "/service/token":
            raise ValueError()
        query = urlencode(
            {"service": opts["service"], "scope": "repository:" + ref + ":pull,push"}
        )
        code, _, raw = exchange(
            origin,
            "/service/token?" + query,
            "GET",
            None,
            {"Authorization": "Basic " + auth},
        )
        if code != 200:
            raise ValueError()
        grant = json.loads(raw)
        token = grant.get("token") or grant.get("access_token")
        if not token:
            raise ValueError()
        headers = {"Authorization": "Bearer " + token}
        result["phase"] = "manifest"
        base = "/v2/" + ref
        code, _, raw = exchange(
            origin,
            base + "/manifests/" + digest,
            "GET",
            None,
            {
                **headers,
                "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json",
            },
        )
        if code != 200 or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError()
        verified_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        result["digest"] = verified_digest
        result["phase"] = "deny-push"
        code, h, _ = exchange(origin, base + "/blobs/uploads/", "POST", b"", headers)
        if code == 202:
            result["cleanup"] = "unknown"
            location = {k.lower(): v for k, v in h.items()}.get("location", "")
            if location.startswith(origin + "/"):
                location = location[len(origin) :]
            if location.startswith(base + "/blobs/uploads/") and ".." not in location:
                if exchange(origin, location, "DELETE", None, headers)[0] == 204:
                    result["cleanup"] = "verified"
            raise ValueError()
        if code not in (401, 403):
            raise ValueError()
        result["denied"] = code
        result["phase"] = "signature"
        signer = binding["signer"]
        if not re.fullmatch(
            r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/\.github/workflows/[A-Za-z0-9_.-]+@refs/heads/main",
            signer,
        ):
            raise ValueError()
        with tempfile.TemporaryDirectory() as tmp:
            env = {"PATH": os.environ["PATH"], "HOME": tmp, "DOCKER_CONFIG": str(path)}
            image = (
                host
                + "/"
                + binding["project"]
                + "/"
                + binding["repository"]
                + "@"
                + verified_digest
            )
            for phase, cmd in [
                (
                    "signature",
                    [
                        "cosign",
                        "verify",
                        "--certificate-identity",
                        signer,
                        "--certificate-oidc-issuer",
                        "https://token.actions.githubusercontent.com",
                        image,
                    ],
                ),
                (
                    "download",
                    [
                        "crane",
                        "pull",
                        "--platform=linux/amd64",
                        "--format=oci",
                        image,
                        tmp + "/image",
                    ],
                ),
            ]:
                result["phase"] = phase
                subprocess.run(
                    cmd,
                    check=True,
                    env=env,
                    timeout=900,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            if not (Path(tmp) / "image/index.json").is_file():
                raise ValueError()
        result.update(passed=True, phase="complete")
    except (
        ValueError,
        KeyError,
        OSError,
        TypeError,
        InterfaceError,
        subprocess.SubprocessError,
    ):
        pass
    run.finish(result)
    return result


def operator_origin():
    if not os.environ.get("STORAGE_HARBOR_URL"):
        raise InterfaceError(503, "operator_binding_missing")
    origin = os.environ["STORAGE_HARBOR_URL"].rstrip("/")
    url = urlsplit(origin)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username
        or url.password
        or url.path
        or url.query
        or url.fragment
    ):
        raise ValueError("operator HTTPS origin required")
    return origin


def operator_client():
    origin = operator_origin()
    caller = os.environ.get("STORAGE_HARBOR_CALLER", "operator")
    if caller == "personal":
        if origin != REGISTRY:
            raise InterfaceError(403, "personal_registry_mismatch")
        username, secret = "HARBOR_PERSONAL_USER", "HARBOR_CLI_SECRET"
    elif caller == "operator":
        username, secret = "STORAGE_HARBOR_USER", "STORAGE_HARBOR_PASSWORD"
    else:
        raise InterfaceError(400, "unknown_harbor_caller")
    if not os.environ.get(username) or not os.environ.get(secret):
        raise InterfaceError(503, caller + "_binding_missing")
    auth = os.environ[username] + ":" + os.environ[secret]
    headers = {
        "Authorization": "Basic " + base64.b64encode(auth.encode()).decode(),
        "Content-Type": "application/json",
    }

    def call(method, path, body=None):
        code, _, raw = exchange(
            origin,
            "/api/v2.0/" + path,
            method,
            json.dumps(body).encode() if body is not None else None,
            headers,
        )
        if os.environ.get("STORAGE_HARBOR_TRACE") == "1":
            print(
                json.dumps(
                    dict(
                        registry=origin,
                        caller=caller,
                        method=method,
                        path=path.split("?")[0],
                        status=code,
                    )
                ),
                file=sys.stderr,
            )
        if code not in (200, 201, 204):
            raise InterfaceError(code, "harbor_" + str(code))
        return json.loads(raw) if raw.strip() else {}

    if caller == "personal":
        current = call("GET", "users/current")
        if (
            current.get("username") != os.environ[username]
            or current.get("sysadmin_flag") is not False
            or type(current.get("user_id")) is not int
            or current["user_id"] <= 0
        ):
            raise InterfaceError(403, "personal_identity_mismatch")
    return origin, call


def cleanup(argv):
    """Local-only: reviewed operator inventory comes from stdin, never the API."""
    import hashlib
    import sys

    parser = argparse.ArgumentParser(prog="storagectl harbor robot cleanup")
    parser.add_argument("--apply-sha256")
    opts = parser.parse_args(argv)
    done = absent = eligible = 0
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        fingerprint = hashlib.sha256(raw).hexdigest()
        apply = opts.apply_sha256 is not None
        if apply and opts.apply_sha256 != fingerprint:
            raise ValueError()
        plan = json.loads(raw)
        if set(plan) != {"registry", "project", "owner", "protected", "disabled"}:
            raise ValueError()
        project = plan["project"]
        validate("member list", {"project": project})
        owner = plan["owner"]
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError()
        keep, batch = plan["protected"], plan["disabled"]
        for ids in (keep, batch):
            if (
                not isinstance(ids, list)
                or not ids
                or any(type(i) is not int or i <= 0 for i in ids)
            ):
                raise ValueError()
        if (
            len(batch) > 100
            or len(set(batch)) != len(batch)
            or set(keep).intersection(batch)
        ):
            raise ValueError()
        origin, call = operator_client()
        if origin != plan["registry"]:
            raise ValueError()
        meta = call("GET", "projects/" + project)
        if (
            meta["name"] != project
            or str(meta["metadata"]["public"]).lower() != "false"
        ):
            raise ValueError()

        def inspect(i, disabled):
            row = call("GET", f"robots/{i}")
            if (
                row["id"] != i
                or row["disable"] is not disabled
                or row["level"] != "project"
                or row["description"] != owner
                or not row["permissions"]
                or any(
                    p["kind"] != "project" or p["namespace"] != project
                    for p in row["permissions"]
                )
            ):
                raise ValueError()

        for i in keep:
            inspect(i, False)
        candidates = []
        for i in batch:
            try:
                inspect(i, True)
            except InterfaceError as e:
                if e.status != 404:
                    raise
                absent += 1
                continue
            candidates.append(i)
        eligible = len(candidates)
        if apply:
            for i in candidates:
                inspect(i, True)
                call("DELETE", f"robots/{i}")
                try:
                    call("GET", f"robots/{i}")
                except InterfaceError as e:
                    if e.status != 404:
                        raise
                    done += 1
                else:
                    raise ValueError()
        print(
            json.dumps(
                dict(sha256=fingerprint, eligible=eligible, absent=absent, deleted=done)
            )
        )
        return 0
    except (
        InterfaceError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
    ) as e:
        print(
            json.dumps(
                dict(
                    error=e.category
                    if isinstance(e, InterfaceError)
                    else "cleanup_check_failed",
                    verifiedDeleted=done,
                    absent=absent,
                )
            )
        )
        return 1


def ensure_repository(binding, repository):
    """Trusted provider CLI only. A shared model ID is not a consumer binding."""
    uid = UUID(binding)
    if (
        not uid.int
        or str(uid) != binding
        or not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", repository)
        or len(repository) > 63
    ):
        raise ValueError("invalid binding or repository")
    project = "binding-" + uid.hex
    _, call = operator_client()
    user = call("GET", "users/current")
    owner = user.get("user_id")
    if user.get("sysadmin_flag") is not True or type(owner) is not int or owner <= 0:
        raise InterfaceError(403, "provider_admin_required")
    path = "projects/" + project
    try:
        row = call("GET", path)
    except InterfaceError as exc:
        if exc.status != 404:
            raise
        try:
            call(
                "POST",
                "projects",
                {"project_name": project, "metadata": {"public": "false"}},
            )
        except InterfaceError as conflict:
            if conflict.status != 409:
                raise
        row = call("GET", path)
    if (
        row.get("name") != project
        or type(row.get("owner_id")) is not int
        or row["owner_id"] != owner
        or row.get("deleted")
        or row.get("registry_id")
        or str((row.get("metadata") or {}).get("public")).lower() != "false"
    ):
        raise InterfaceError(409, "private_project_mismatch")
    # Harbor materializes the repository on the first manifest push.
    return {"project": project, "repository": repository, "private": True}


def execute(op, args):
    if op == "project ensure":
        return ensure_repository(**args)
    validate(op, args)
    if op == "access verify":
        return verify_release(operator_origin(), args)
    if op in ("account create", "account delete"):
        origin = operator_origin()
        code, _, raw = exchange(origin, "/api/v2.0/systeminfo", "GET", None, {})
        if code != 200:
            raise InterfaceError(code, "identity_discovery_failed")
        if json.loads(raw).get("auth_mode") != "db_auth":
            raise InterfaceError(409, "external_identity_required")
    origin, call = operator_client()
    url = urlsplit(origin)

    def rows(path):
        for page in range(1, 101):
            items = call("GET", path + f"?page={page}&page_size=100")
            if not isinstance(items, list):
                raise ValueError("invalid page")
            yield from items
            if len(items) < 100:
                return
        raise ValueError("incomplete inventory")

    project = args.get("project", "")
    ident = str(args.get("id", ""))
    if "sink" in args:
        target = destination(args["sink"], origin, project, args.get("plan", "account"))
        output = target / ("account.json" if op == "account create" else "config.json")
        if op.endswith(" create") and (output.exists() or output.is_symlink()):
            raise InterfaceError(409, "destination_already_bound")
    if op == "project list":
        return [fields(x, "project_id name") for x in rows("projects")]
    if op == "project create":
        call(
            "POST",
            "projects",
            {"project_name": project, "metadata": {"public": "false"}},
        )
        created = call("GET", "projects/" + project)
        if (
            created.get("name") != project
            or str((created.get("metadata") or {}).get("public")).lower() != "false"
        ):
            raise InterfaceError(502, "private_project_unconfirmed")
        return {"project": project, "private": True}
    if op == "account list":
        return [fields(x, "user_id username sysadmin_flag") for x in rows("users")]
    if op == "account create":
        password = "Aa1!" + secrets.token_urlsafe(20)
        call(
            "POST",
            "users",
            dict(
                username=args["name"],
                email=args["email"],
                realname=args["name"],
                password=password,
            ),
        )
        deliver(target, url.netloc, args["name"], password, True)
        return {"created": True, "delivered": True}
    if op == "account inspect":
        return fields(call("GET", "users/" + ident), "user_id username sysadmin_flag")
    if op == "account delete":
        call("DELETE", "users/" + ident)
        return {"deleted": True}
    base = "projects/" + project
    if op == "access audit":
        page = call("GET", base + "/auditlog-exts?page=" + str(args["page"]) + "&page_size=100")
        return [fields(x, "operation resource_type op_time") for x in page]
    members = base + "/members"
    if op == "member list":
        return [fields(x, "id entity_name entity_type role_id") for x in rows(members)]
    if op.startswith("member "):
        if op == "member revoke":
            call("DELETE", members + "/" + ident)
        elif op == "member update":
            call("PUT", members + "/" + ident, {"role_id": ROLES[args["role"]]})
        else:
            call(
                "POST",
                members,
                {
                    "role_id": ROLES[args["role"]],
                    "member_user": {"user_id": args["user"]},
                },
            )
        matches = [
            row
            for row in rows(members)
            if (
                row.get("entity_id") == args["user"] and row.get("entity_type") == "u"
                if op == "member grant"
                else row.get("id") == args["id"]
            )
        ]
        if op == "member revoke":
            if matches:
                raise InterfaceError(502, "revocation_unconfirmed")
        elif len(matches) != 1 or matches[0].get("role_id") != ROLES[args["role"]]:
            raise InterfaceError(502, "membership_unconfirmed")
        return {"applied": True, "membershipVerified": True}

    def scoped(row):
        perms = row.get("permissions") or []
        return (
            row.get("level") == "project"
            and perms
            and all(
                p.get("namespace") == project and p.get("kind") == "project"
                for p in perms
            )
        )

    safe = "name id level disable expires_at permissions"

    def verify_robot(row, robot_id, name):
        permissions = row.get("permissions") or []
        if (
            not scoped(row)
            or len(permissions) != 1
            or row.get("id") != robot_id
            or row.get("name") != name
            or row.get("disable") is not False
        ):
            raise InterfaceError(502, "robot_identity_unconfirmed")
        entries = permissions[0]["access"]
        expected = {(a["resource"], a["action"]) for a in scopes(args["plan"])}
        actual = {(a["resource"], a["action"]) for a in entries}
        if (
            len(entries) != len(expected)
            or expected != actual
            or any(a.get("effect", "") not in ("", "allow") for a in entries)
        ):
            raise InterfaceError(502, "robot_permissions_unconfirmed")

    def verify_secret(name, secret):
        auth = base64.b64encode(f"{name}:{secret}".encode()).decode()
        code, _, raw = exchange(
            origin,
            "/api/v2.0/" + base + "/repositories?page_size=1",
            "GET",
            None,
            {"Authorization": "Basic " + auth},
        )
        if code != 200 or not isinstance(json.loads(raw), list):
            raise InterfaceError(
                code if code >= 400 else 502, "robot_login_unconfirmed"
            )

    if op == "robot list":
        meta = call("GET", base)
        if meta.get("name") != project:
            raise ValueError("project mismatch")
        query = "robots?q=Level%3Dproject%2CProjectID%3D" + str(
            int(meta["project_id"])
        )
        page = call("GET", query + "&page=" + str(args["page"]) + "&page_size=100")
        return [fields(x, safe) for x in page if scoped(x)]
    if op == "robot create":
        meta = call("GET", base)
        if (
            meta.get("name") != project
            or str(meta.get("metadata", {}).get("public")).lower() != "false"
        ):
            raise ValueError("private project required")
        body = dict(
            name=args["name"],
            level="project",
            duration=args["days"],
            permissions=[
                dict(kind="project", namespace=project, access=scopes(args["plan"]))
            ],
        )
        robot = call("POST", "robots", body)
        deliver(target, url.netloc, robot["name"], robot["secret"])
        robot_id = int(robot["id"])
        verify_robot(call("GET", "robots/" + str(robot_id)), robot_id, robot["name"])
        verify_secret(robot["name"], robot["secret"])
        return {
            **fields(robot, "id name expires_at"),
            "delivered": True,
            "repositoryListVerified": True,
        }
    path = "robots/" + ident
    robot = call("GET", path)
    if not scoped(robot) or robot.get("id") != args["id"]:
        raise ValueError("wrong project")
    if op == "robot inspect":
        return fields(robot, safe)
    if op == "robot rotate":
        verify_robot(robot, args["id"], robot["name"])
        value = call("PATCH", path, {})
        deliver(target, url.netloc, robot["name"], value["secret"])
        verify_robot(call("GET", path), args["id"], robot["name"])
        verify_secret(robot["name"], value["secret"])
        return {"rotated": True, "delivered": True, "repositoryListVerified": True}
    if op == "robot delete":
        call("DELETE", path)
        try:
            call("GET", path)
        except InterfaceError as exc:
            if exc.status == 404:
                return {"applied": True, "absent": True}
            raise
        raise InterfaceError(502, "robot_deletion_unconfirmed")
    else:
        body = fields(robot, "id name level description duration permissions")
        body["disable"] = op == "robot revoke"
        call("PUT", path, body)
        observed = call("GET", path)
        if (
            not scoped(observed)
            or observed.get("id") != args["id"]
            or observed.get("disable") is not body["disable"]
            or observed.get("name") != robot["name"]
        ):
            raise InterfaceError(502, "robot_status_unconfirmed")
    return {"applied": True}


def request(op, args):
    try:
        with LOCK:
            result = execute(op, args)
            return (
                422 if op == "access verify" and not result["passed"] else 200
            ), result
    except InterfaceError as e:
        result = {"error": e.category, "status": e.status}
        if e.category == "external_identity_required" and operator_origin() == REGISTRY:
            result.update(login=REGISTRY + "/c/oidc/login", password=HUB)
        return e.status, result
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        return 400, {
            "error": "check request, operator binding and destination; inspect state before retry"
        }


def main(argv):
    if argv[:2] == ["robot", "cleanup"]:
        return cleanup(argv[2:])
    parser = argparse.ArgumentParser(prog="storagectl harbor")
    groups = parser.add_subparsers(required=True)
    subs = {}
    # Do not register provider credentials or provisioning on the HTTP console.
    for op, keys in {**OPS, "account login": "", "project ensure": "binding repository"}.items():
        group, action = op.split()
        if group not in subs:
            subs[group] = groups.add_parser(group).add_subparsers(required=True)
        cmd = subs[group].add_parser(action)
        cmd.set_defaults(op=op)
        for key in keys.split():
            if key == "confirm":
                cmd.add_argument("--confirm", action="store_true", required=True)
            else:
                cmd.add_argument(
                    "--" + key,
                    required=True,
                    type=int if key in ("id", "user", "days", "page") else str,
                )
    args = vars(parser.parse_args(argv))
    if args["op"] == "account login":
        result = inspect_identity()
        print(json.dumps(result))
        return int(not result["discoveryVerified"])
    status, result = request(args.pop("op"), args)
    print(json.dumps(result))
    return int(status != 200)

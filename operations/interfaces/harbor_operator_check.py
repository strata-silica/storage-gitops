"""Manually supervised RE8CH operator check. Never grant admin to storagectl."""

import base64
import json
import os
import subprocess
import sys
import uuid
import re
import time
from pathlib import Path
from console import exchange

ORIGIN = "https://registry.re8ch.com"
PROJECT = "strata-infrastructure"


BUILD_ACCESS = {
    ("repository", "list"), ("repository", "pull"), ("repository", "push"),
    ("artifact", "read"), ("artifact", "create"), ("artifact", "list"),
    ("scan", "create"), ("project", "read"), ("artifact-addition", "read"),
    ("accessory", "list"),
}


def scope_evidence(row, expected_robot, now):
    permissions = row.get("permissions") or []
    scoped = (len(permissions) == 1 and permissions[0].get("kind") == "project"
              and permissions[0].get("namespace") == "re8ch")
    exact = row.get("id") == expected_robot and row.get("level") == "project"
    expiry = row.get("expires_at")
    evidence = dict(idMatched=row.get("id") == expected_robot, projectLevel=row.get("level") == "project",
                    singleScope=len(permissions) == 1, projectKind=len(permissions) == 1 and permissions[0].get("kind") == "project",
                    exactProjectRobot=exact, privateScopeMatched=scoped,
                    enabled=row.get("disable") is False,
                    expiryKnown=type(expiry) is int,
                    validBeyondDay=type(expiry) is int and (expiry == -1 or expiry > now + 86400))
    if not (exact and scoped):
        return evidence
    entries = permissions[0].get("access") or []
    pairs = {(entry.get("resource"), entry.get("action")) for entry in entries}
    allowed = {(entry.get("resource"), entry.get("action")) for entry in entries
               if entry.get("effect") == "allow"}
    evidence.update(
        managed=str(row.get("description") or "").startswith("RE8CH tenant-owned robot for "),
        finiteExpiry=type(expiry) is int and expiry > 0,
        missingEffect=sum("effect" not in entry for entry in entries),
        defaultAllow=sum(entry.get("effect", "") == "" for entry in entries),
        denied=sum(entry.get("effect") == "deny" for entry in entries),
        duplicateCount=len(entries)-len(pairs), unexpectedCount=len(pairs-BUILD_ACCESS),
        missingRules=sorted(r + ":" + a for r, a in BUILD_ACCESS-pairs),
        explicitlyAllowed={r + ":" + a: (r, a) in allowed for r,a in sorted(BUILD_ACCESS)})
    return evidence


def customer_readiness(get, expected_robot=None):
    """Summarize provider state without exporting account names or audit records."""
    project = get("projects/re8ch")
    if project.get("name") != "re8ch" or str(
        (project.get("metadata") or {}).get("public")
    ).lower() != "false":
        raise RuntimeError("private project not verified")
    checks = dict(privateProject=True, tenantBuildPlan=False, buildPush=False, pullOnly=False,
                  expiringWithinDay=False, auditVisible=False, robotEvents=False)
    now = time.time()
    for page in range(1, 101):
        rows = ([get(f"robots/{expected_robot}")] if expected_robot is not None
                else get(f"robots?page={page}&page_size=100"))
        if not isinstance(rows, list):
            raise RuntimeError("invalid project inventory")
        for row in rows:
            if expected_robot is not None:
                print(json.dumps(dict(stage="native-robot-evidence",
                                      observed=scope_evidence(row, expected_robot, now))), flush=True)
            if expected_robot is not None and row.get("id") != expected_robot:
                continue
            if row.get("disable") is not False or row.get("level") != "project":
                continue
            expiry = int(row.get("expires_at") or 0)
            if expiry != -1 and expiry <= now:
                continue
            permissions = row.get("permissions") or []
            if (len(permissions) != 1 or permissions[0].get("kind") != "project"
                    or permissions[0].get("namespace") != "re8ch"
                    or any(a.get("effect", "") not in ("", "allow") for a in permissions[0].get("access", []))):
                continue
            if expiry != -1 and expiry <= now + 86400:
                checks["expiringWithinDay"] = True
            access = {(a["resource"], a["action"]) for p in permissions for a in p.get("access", [])}
            if len(access) != len(permissions[0].get("access", [])):
                continue
            if expected_robot is not None:
                checks["artifactList"] = ("artifact", "list") in access
                checks["artifactRead"] = ("artifact", "read") in access
                checks["projectRead"] = ("project", "read") in access
            if ("repository", "pull") in access:
                if ("repository", "push") in access:
                    checks["buildPush"] = True
                    if (str(row.get("description") or "").startswith("RE8CH tenant-owned robot for ")
                            and expiry > now + 86400 and access == BUILD_ACCESS):
                        checks["tenantBuildPlan"] = True
                elif access <= {("repository", "pull"), ("repository", "list"),
                                ("artifact", "read"), ("artifact", "list")}:
                    checks["pullOnly"] = True
        if len(rows) < 100:
            break
    else:
        raise RuntimeError("incomplete project inventory")
    if expected_robot is not None:
        print(json.dumps({"stage": "robot-scope", "project": "re8ch", "observed":
                          {k: v for k,v in checks.items() if k not in ("auditVisible", "robotEvents")}}), flush=True)
    logs = get("projects/re8ch/auditlog-exts?page=1&page_size=100")
    if not isinstance(logs, list):
        raise RuntimeError("invalid audit response")
    checks["auditVisible"] = bool(logs)
    checks["robotEvents"] = any("robot" in str(r.get("resource_type", "")).lower()
                                for r in logs)
    return checks


def repair_build(request, configured):
    if configured != "216021":
        raise RuntimeError("unapproved robot")
    project = request("GET", "projects/re8ch", 200)
    if project.get("name") != "re8ch" or (project.get("metadata") or {}).get("public") not in ("false", False):
        raise RuntimeError("private project required")
    path = "robots/" + configured
    row = request("GET", path, 200)
    evidence = scope_evidence(row, int(configured), time.time())
    if (not all(evidence.get(k) for k in ("exactProjectRobot", "privateScopeMatched", "enabled",
                                        "finiteExpiry", "validBeyondDay"))
            or row.get("description") != "RE8CH tenant-owned robot for 53164f9c-b019-4dde-84fa-85eafde6a42f"
            or not row.get("name") or evidence["duplicateCount"] or evidence["unexpectedCount"]
            or any(a.get("effect", "") not in ("allow", "") for a in row["permissions"][0]["access"])):
        raise RuntimeError("robot binding or policy mismatch")
    missing = evidence["missingRules"]
    if not missing:
        return
    if missing != ["accessory:list", "artifact-addition:read", "artifact:list", "project:read"]:
        raise RuntimeError("not the legacy build grant")
    body = {k: row[k] for k in ("name", "level", "description", "disable")}
    body["permissions"] = [dict(kind="project", namespace="re8ch", access=[
        dict(resource=r, action=a, effect="allow") for r, a in sorted(BUILD_ACCESS)])]
    request("PUT", path, 200, body)
    after = request("GET", path, 200)
    if any(row[k] != after.get(k) for k in ("name", "description", "expires_at", "id", "disable", "level")):
        raise RuntimeError("robot identity or expiry changed")


WORKLOAD_UID = "53164f9c-b019-4dde-84fa-85eafde6a42f"
SERVICE_SCOPES = {
    "issue-workload-pull": ("re8ch", "workload-pull-" + WORKLOAD_UID,
                            [("repository", "list"), ("repository", "pull")]),
    "issue-pull": ("image", "re8ch-tenant-pull-v1", [("repository", "pull")]),
    "issue-observer": ("re8ch", "re8ch-provider-read-v1",
                       [("project", "read"), ("quota", "read"), ("robot", "read")]),
}


def issue_service(request, mode, password):
    project, name, pairs = SERVICE_SCOPES[mode]
    if not re.fullmatch("[A-Za-z0-9]{32}", password):
        raise RuntimeError("missing staged service credential")
    live = request("GET", "projects/" + project, 200)
    workload = mode == "issue-workload-pull"
    if workload and (live.get("metadata") or {}).get("public") != "false":
        raise RuntimeError("expected private workload project")
    if live.get("name") != project:
        raise RuntimeError("project mismatch")
    access = [dict(resource=r, action=a, effect="allow") for r, a in pairs]
    if mode == "issue-observer":
        # Run 49672542187 stopped between creating this identity and initializing it.
        row = request("GET", "robots/217680", 200)
        perms = row.get("permissions") or []
        if (row.get("id") != 217680 or row.get("level") != "project"
                or not row["name"].endswith(project + "+" + name)
                or row.get("disable") is not False or row.get("duration") != 90
                or row.get("expires_at", 0) < time.time() + 89 * 86400
                or len(perms) != 1 or perms[0]["namespace"] != project or perms[0]["kind"] != "project"
                or sorted((a["resource"], a["action"]) for a in perms[0]["access"]) != sorted(pairs)
                or any(a.get("effect", "") not in ("", "allow") for a in perms[0]["access"])):
            raise RuntimeError("observer does not match interrupted enrollment")
        request("PATCH", "robots/217680", 200, dict(secret=password))
        print(json.dumps(dict(project=project, robotId=row["id"], login=row["name"], consumerVerified=False)))
        return
    spec = dict(name=name, level="project", duration=90,
                permissions=[dict(kind="project", namespace=project, access=access)])
    if workload:
        spec["description"] = "RE8CH tenant-owned robot for " + WORKLOAD_UID
    robot = request("POST", "robots", 201, spec)
    if (not robot["name"].endswith(project + "+" + name) or type(robot["id"]) is not int
            or robot["id"] <= 0 or (workload and robot["name"] != "robot$" + project + "+" + name)):
        raise RuntimeError("unexpected service robot")
    path = "robots/" + str(robot["id"])
    # Only a fresh POST result may receive the staged secret. Never adopt by name.
    try:
        if workload:
            row = request("GET", path, 200)
            permissions = row.get("permissions") or []
            entries = permissions[0].get("access", []) if len(permissions) == 1 else []
            if (row.get("id") != robot["id"] or row.get("name") != robot["name"]
                    or row.get("description") != spec["description"] or row.get("level") != "project"
                    or row.get("disable") is not False or row.get("duration") != 90
                    or not time.time() + 89 * 86400 < row.get("expires_at", 0) <= time.time() + 91 * 86400
                    or len(permissions) != 1 or permissions[0].get("namespace") != project
                    or permissions[0].get("kind") != "project" or len(entries) != len(pairs)
                    or {(a.get("resource"), a.get("action")) for a in entries} != set(pairs)
                    or any(a.get("effect", "") not in ("", "allow") for a in entries)):
                raise RuntimeError("unexpected workload robot scope")
        request("PATCH", path, 200, dict(secret=password))
    except Exception:
        request("DELETE", path, 200)
        raise
    print(json.dumps(dict(project=project, robotId=robot["id"], login=robot["name"],
                          durationDays=90, consumerVerified=False)))


def generate_sbom(request, digest):
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise RuntimeError("invalid manifest digest")
    base = "projects/re8ch/repositories/tool-recovery-acceptance/artifacts/" + digest
    for attempt in range(61):
        row = request("GET", base + "?with_sbom_overview=true", 200)
        if row.get("digest") != digest:
            raise RuntimeError("manifest identity mismatch")
        report = row.get("sbom_overview") or {}
        status = report.get("scan_status")
        if status == "Success":
            reports = {}
            if row.get("media_type") in ("application/vnd.oci.image.index.v1+json",
                                         "application/vnd.docker.distribution.manifest.list.v2+json"):
                for ref in row.get("references") or []:
                    platform = ref.get("platform") or {}
                    if platform.get("architecture") == "unknown" and platform.get("os") == "unknown":
                        continue
                    child = ref.get("child_digest", "")
                    if not re.fullmatch("sha256:[0-9a-f]{64}", child):
                        raise RuntimeError("invalid child digest")
                    item = request("GET", base.rsplit("/", 1)[0] + "/" + child + "?with_sbom_overview=true", 200)
                    child_report = item.get("sbom_overview") or {}
                    if item.get("digest") != child or child_report.get("scan_status") != "Success":
                        raise RuntimeError("child SBOM not verified")
                    reports[child] = child_report.get("sbom_digest")
            else:
                reports[digest] = report.get("sbom_digest")
            if not reports or any(not re.fullmatch("sha256:[0-9a-f]{64}", value or "") for value in reports.values()):
                raise RuntimeError("missing report digest")
            print(json.dumps(dict(manifest=digest, reports=reports, consumerVerified=False)))
            return
        if status in ("Error", "Stopped"):
            raise RuntimeError("native SBOM analysis failed")
        if not attempt and status not in ("Scheduled", "Pending", "Running"):
            request("POST", base + "/scan", 202, {"scan_type": "sbom"})
        time.sleep(5)
    raise RuntimeError("native SBOM not completed")


def membership_readiness(request):
    project = request("GET", "projects/31", 200)
    if (project.get("project_id") != 31 or project.get("name") != "re8ch"
            or project.get("metadata", {}).get("public") not in ("false", False)):
        raise RuntimeError("unexpected project")
    user = request("GET", "users/19", 200)
    meta = user.get("oidc_user_meta") or {}
    permissions = request("GET", "users/current/permissions?scope=%2Fproject%2F31&relative=true", 200)
    members = request("GET", "projects/31/members?page=1&page_size=100", 200)
    return dict(
        subjectVisible=user.get("user_id") == 19 and meta.get("user_id") == 19
        and bool(re.fullmatch(r"[0-9a-f-]{36}https://db-rw[.]re8ch[.]com/auth/v1",
                              meta.get("subiss") or "")),
        explicitCreate=any(p.get("resource") == "member" and p.get("action") == "create"
                           for p in permissions),
        memberOnFirstPage=any(m.get("entity_type") == "u" and m.get("entity_id") == 19
                              for m in members),
    )


def operator_check():
    binding = os.environ.pop("OPERATOR_BINDING", "")
    if not binding:
        raise RuntimeError("missing operator binding")
    if binding.lstrip().startswith("{"):
        data = json.loads(binding)
        if data.get("registry", ORIGIN).rstrip("/") != ORIGIN:
            raise RuntimeError("wrong registry")
        password = data["password"]
    else:
        password = binding
    headers = {
        "Authorization": "Basic "
        + base64.b64encode(("admin:" + password).encode()).decode(),
        "Content-Type": "application/json",
    }

    def observe(method, path, status):
        print(json.dumps(dict(caller="operator", registry=ORIGIN,
                              method=method, path=path.split("?")[0], status=status)), flush=True)

    def request(method, path, expected, body=None):
        status, _, raw = exchange(
            ORIGIN,
            "/api/v2.0/" + path,
            method,
            json.dumps(body).encode() if body else None,
            headers,
        )
        observe(method, path, status)
        # Only retry a rejected fixture read or deletion, never a creation.
        if (mode in ("robot-tools", "retire-tools") and method in ("GET", "DELETE")
                and status == 401):
            time.sleep(6)
            status, _, raw = exchange(ORIGIN, "/api/v2.0/" + path, method, None, headers)
            observe(method, path, status)
        if method == "GET" and status in (502, 503, 504):
            time.sleep(3)
            status, _, raw = exchange(
                ORIGIN, "/api/v2.0/" + path, method, None, headers
            )
            observe(method, path, status)
        if status != expected:
            raise RuntimeError(f"{method} {path} returned HTTP {status}")
        return json.loads(raw) if raw.strip() else {}

    mode = os.environ.get("CHECK_MODE", "probe")
    if mode == "membership-readiness":
        print(json.dumps(membership_readiness(request)))
        return
    if mode == "retire-tools":
        from harbor_lifecycle import retire_tools
        retire_tools(request)
        return
    if mode == "robot-tools":
        from harbor_lifecycle import robot_tools
        robot_tools(request)
        return
    if mode == "retire-identities":
        from harbor_lifecycle import retire_identities
        retire_identities(request)
        return
    if mode == "cleanup-fixture":
        from harbor_lifecycle import cleanup_fixture
        cleanup_fixture(request, os.environ.get("MANIFEST_DIGEST", ""))
        return
    if mode == "lifecycle":
        from harbor_lifecycle import exercise
        exercise(password)
        return
    if mode == "generate-sbom":
        generate_sbom(request, os.environ.get("MANIFEST_DIGEST", ""))
        return
    if mode in SERVICE_SCOPES:
        issue_service(request, mode, os.environ.pop("NEW_BINDING", ""))
        return
    if mode == "repair-re8ch-build":
        repair_build(request, os.environ.get("EXPECTED_ROBOT_ID"))
        mode = "readiness"
    if mode == "readiness":
        configured = os.environ.get("EXPECTED_ROBOT_ID", "")
        if configured and not re.fullmatch("[1-9][0-9]{0,15}", configured):
            raise RuntimeError("invalid expected robot")
        result = customer_readiness(lambda path: request("GET", path, 200),
                                    int(configured) if configured else None)
        result["scope"] = "exact-robot" if configured else "project-inventory"
        result["consumerVerified"] = False
        print(json.dumps(result, sort_keys=True))
        if not result["tenantBuildPlan"]:
            raise RuntimeError("Re8ch active build-push template not observed")
        return
    if mode != "probe":
        raise RuntimeError("invalid check mode")

    def verify_no_probes():
        for page in range(1, 101):
            robots = request("GET", f"robots?page={page}&page_size=100", 200)
            if not isinstance(robots, list):
                raise RuntimeError("invalid robot inventory")
            if any(
                re.fullmatch(
                    r".*" + re.escape(PROJECT) + r"\+hot-[0-9a-f]{16}", item["name"]
                )
                for item in robots
            ):
                raise RuntimeError("Previous disposable robot needs cleanup")
            if len(robots) < 100:
                print("Confirmed no disposable project robots remain")
                return
        raise RuntimeError("robot inventory truncated")

    project = request("GET", "projects/" + PROJECT, 200)
    if project["name"] != PROJECT:
        raise RuntimeError("unexpected project")
    verify_no_probes()
    name = "hot-" + uuid.uuid4().hex[:16]
    permissions = [
        {"resource": "label", "action": a}
        for a in ("list", "create", "read", "update", "delete")
    ]
    permissions.extend(
        {"resource": resource, "action": action}
        for resource, actions in (
            ("repository", ("list", "pull", "push")),
            ("artifact", ("read", "delete")),
        )
        for action in actions
    )
    robot = request(
        "POST",
        "robots",
        201,
        dict(
            name=name,
            level="project",
            duration=1,
            permissions=[dict(kind="project", namespace=PROJECT, access=permissions)],
        ),
    )
    if not robot["name"].endswith("+" + name):
        raise RuntimeError("unexpected robot identity")
    path = "robots/" + str(int(robot["id"]))
    try:
        env = {
            "PATH": os.environ["PATH"],
            "HARBOR_ROBOT_USER": robot["name"],
            "HARBOR_ROBOT_PASSWORD": robot["secret"],
        }
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("storagectl.py")),
                "doctor",
                "--hot-check",
                "--service",
                "harbor",
                "--harbor-url",
                ORIGIN,
                "--project-id",
                str(int(project["project_id"])),
            ],
            env=env,
            check=True,
            timeout=300,
        )
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("storagectl.py")),
                "doctor",
                "--hot-check",
                "--service",
                "artifact",
                "--harbor-url",
                ORIGIN,
                "--project",
                PROJECT,
            ],
            env=env,
            check=True,
            timeout=220,
        )
    finally:
        request("DELETE", path, 200)
        request("GET", path, 404)
        verify_no_probes()
        print("Temporary project probe robot removed and absence verified")


if __name__ == "__main__":
    try:
        operator_check()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None

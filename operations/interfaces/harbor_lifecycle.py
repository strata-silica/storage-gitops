"""Supervised native project lifecycle. Only mutate fresh, locally generated fixtures."""
import json
import os
import tempfile
import uuid
import time
from pathlib import Path

from console import exchange, InterfaceError
from harbor_access import execute, operator_client

ORIGIN = "https://registry.re8ch.com"


def exercise(password):
    project = "hot-" + uuid.uuid4().hex[:16]
    os.environ.update(STORAGE_HARBOR_URL=ORIGIN, STORAGE_HARBOR_CALLER="operator",
                      STORAGE_HARBOR_USER="admin", STORAGE_HARBOR_PASSWORD=password,
                      STORAGE_HARBOR_TRACE="1")
    _, call = operator_client()
    errors = []

    def record(op, caller, ok, status=None):
        print(json.dumps(dict(operation=op, caller=caller, project=project,
                              passed=ok, status=status)), flush=True)
        if not ok:
            errors.append(op)

    def run(op, **kw):
        try:
            result = execute(op, kw)
        except InterfaceError as exc:
            record(op, "operator", False, exc.status)
            raise
        record(op, "operator", True)
        return result

    def check(op, auth, path, codes, method="GET", body=None):
        status, _, raw = exchange(ORIGIN, "/api/v2.0/" + path, method,
                                  json.dumps(body).encode() if body is not None else None,
                                  {"Authorization": "Basic " + auth, "Content-Type": "application/json"})
        ok = status in codes
        if ok and status == 200 and method == "GET":
            ok = isinstance(json.loads(raw), list)
        record(op, "project-robot", ok, status)

    base = "projects/" + project
    run("project create", project=project)
    try:
        record("private project listed", "operator",
               any(x["name"] == project for x in run("project list")))
        run("member list", project=project)
        with tempfile.TemporaryDirectory() as folder:
            os.environ["STORAGE_HARBOR_SINKS"] = json.dumps({"temp": dict(
                project=project, plan="build-push", directory=folder, registry=ORIGIN)})
            def binding():
                return json.loads((Path(folder) / "config.json").read_text())["auths"]["registry.re8ch.com"]["auth"]
            robot = run("robot create", project=project, name="probe", plan="build-push", days=1, sink="temp")
            args = dict(project=project, id=robot["id"])
            try:
                run("robot inspect", **args)
                record("robot visible", "operator",
                       any(x["id"] == robot["id"] for x in run("robot list", project=project, page=1)))
                previous = binding()
                path = base + "/repositories"
                check("login", previous, path, {200})
                check("foreign project denied", previous, "projects/strata-infrastructure/repositories", {401, 403})
                run("robot rotate", **args, confirm=True, plan="build-push", sink="temp")
                current = binding()
                check("old secret rejected", previous, path, {401, 403})
                check("new secret accepted", current, path, {200})
                run("robot revoke", **args, confirm=True)
                try:
                    check("disabled rejected", current, path, {401, 403})
                finally:
                    run("robot enable", **args, confirm=True)
                check("restored accepted", current, path, {200})
                check("self rotation", current, "robots/" + str(robot["id"]), {200}, "PATCH", {})
            finally:
                run("robot delete", **args, confirm=True)
            check("deleted rejected", current, path, {401, 403})
            for delay in (0, 2, 5):
                time.sleep(delay)
                events = run("access audit", project=project, page=1)
                if any("robot" in str(e.get("resource_type","")).lower() for e in events):
                    break
            print(json.dumps({"nativeProjectEventCount": len(events)}), flush=True)
            record("robot audit event", "operator", any(
                "robot" in str(e.get("resource_type", "")).lower() for e in events))
    finally:
        if call("GET", base).get("name") != project:
            raise RuntimeError("fixture scope mismatch")
        call("DELETE", base)
        try:
            call("GET", base)
        except InterfaceError as exc:
            record("fixture removed", "operator", exc.status == 404, exc.status)
        else:
            record("fixture removed", "operator", False)
    if errors:
        raise RuntimeError("failed checks " + ", ".join(errors))


def cleanup_fixture(request, digest):
    # Reviewed one-use object from the tenant hot check in #186.
    if digest != "sha256:5a25b0304bd1b1e2ecbd2119ce4fefdb29929e65ae49fe1f18349d57a7a0e44e":
        raise RuntimeError("unapproved fixture")
    original = "hot-6292e8e2f0ea41"
    alias = original + "-alias"
    repository = "re8ch/storage-interface-smoke"
    root = "projects/re8ch/repositories/storage-interface-smoke/artifacts/"
    path = root + digest

    def verify():
        row = request("GET", path, 200)
        if (row.get("digest") != digest or row.get("repository_name") != repository
                or row["extra_attrs"]["config"]["Labels"]["strata.hot"] != original):
            raise RuntimeError("fixture identity mismatch")
        tags = {t["name"] for t in row["tags"]}
        if tags not in ({original}, {original, alias}):
            raise RuntimeError("fixture tag drift")
        return tags

    if alias not in verify():
        request("GET", root + alias, 404)
        request("POST", path + "/tags", 201, {"name": alias})
    if alias not in verify() or request("GET", root + alias, 200)["digest"] != digest:
        raise RuntimeError("alias unconfirmed")
    request("DELETE", path + "/tags/" + alias, 200)
    request("GET", root + alias, 404)
    if verify() != {original}:
        raise RuntimeError("unexpected aliases")
    request("DELETE", path, 200)
    request("GET", path, 404)
    request("GET", root + original, 404)

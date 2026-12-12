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

    def request(method, path, expected, body=None):
        status, _, raw = exchange(
            ORIGIN,
            "/api/v2.0/" + path,
            method,
            json.dumps(body).encode() if body else None,
            headers,
        )
        # A read may reach a transiently unauthenticated upstream. Never replay writes.
        if method == "GET" and status in (401, 502, 503, 504):
            time.sleep(3)
            status, _, raw = exchange(
                ORIGIN, "/api/v2.0/" + path, method, None, headers
            )
        if status != expected:
            raise RuntimeError(f"{method} {path} returned HTTP {status}")
        return json.loads(raw) if raw.strip() else {}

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

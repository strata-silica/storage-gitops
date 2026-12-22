"""Read-only Re8ch Catalog adapter. No provider credentials or billing writes."""

import hashlib
import http.client
import importlib
import json
from pathlib import Path
import re
import sys
import time
from uuid import UUID

VERSION = "0.5.0"
WHEEL = "bifurcate_collector-0.5.0-py3-none-any.whl"
SHA = "0a95491b4839373cff075451de5fb857f0fc044d97e21a60d8c4cf9e3c0d224a"
HOST = "catalog-runtime.service.re8ch.com"
PROJECT = "re8ch"
TOOLS = {"tenant_access_status", "service_instance_list", "runtime_image_catalog"}


def load_provider():
    path = Path(__file__).with_name(WHEEL)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise RuntimeError("unexpected Bifurcate distribution")
    sys.path.insert(0, str(path))
    provider = importlib.import_module("bifurcate_provider.harbor")
    if not provider.__file__.startswith(str(path) + "/"):
        raise RuntimeError("wrong Bifurcate module")
    return provider


class Catalog:
    def __init__(self, bearer):
        self.headers = {
            "Authorization": bearer,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self.seq = 0

    def rpc(self, method, params, notify=False):
        req = dict(jsonrpc="2.0", method=method, params=params)
        self.seq += 1
        if not notify:
            req["id"] = self.seq
        conn = http.client.HTTPSConnection(HOST, timeout=8)
        try:
            conn.request("POST", "/mcp", json.dumps(req), self.headers)
            res = conn.getresponse()
            if res.status in (401, 403):
                raise PermissionError()
            if notify and res.status in (200, 202, 204):
                return
            if res.status != 200:
                raise OSError()
            if method == "initialize" and res.getheader("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = res.getheader("Mcp-Session-Id")
            if res.getheader("Content-Type", "").startswith("text/event-stream"):
                budget = 2097152
                while budget > 0:
                    line = res.readline(budget)
                    if not line:
                        break
                    budget -= len(line)
                    if line.startswith(b"data:"):
                        event = json.loads(line[5:])
                        if event.get("id") == self.seq:
                            return event["result"]
                raise OSError()
            result = json.loads(res.read(2097153))
            if result.get("id") != self.seq:
                raise OSError()
            return result["result"]
        finally:
            conn.close()

    def call(self, name, **arguments):
        if name not in TOOLS:
            raise PermissionError()
        result = self.rpc("tools/call", dict(name=name, arguments=arguments))
        if result.get("isError"):
            raise OSError()
        return result["structuredContent"]

    def connect(self):
        hello = self.rpc(
            "initialize",
            dict(
                protocolVersion="2025-06-18",
                capabilities={},
                clientInfo=dict(name="strata-storage", version=VERSION),
            ),
        )
        if hello["protocolVersion"] not in ("2025-06-18", "2025-11-25", "2025-03-26"):
            raise OSError()
        self.headers["MCP-Protocol-Version"] = hello["protocolVersion"]
        self.rpc("notifications/initialized", {}, True)
        tools = self.rpc("tools/list", {})
        if tools.get("nextCursor") or not TOOLS.issubset(
            {t["name"] for t in tools["tools"]}
        ):
            raise OSError()
        status = self.call("tenant_access_status")
        if (
            status["authenticated"] is not True
            or status["tenantAuthorized"] is not True
            or status["organizationRef"] != PROJECT
        ):
            raise PermissionError()


def lookup(client, provider, subject, query, inspect):
    expected = {"project", "repository", "reference"} if inspect else {"project"}
    if (
        set(query) != expected
        or query["project"] != [PROJECT]
        or any(len(v) != 1 for v in query.values())
    ):
        return 400, {"error": "invalid_image_query"}
    if inspect:
        repo = query["repository"][0]
        ref = query["reference"][0]
        if (
            len(repo) > 200
            or not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", repo)
            or not re.fullmatch(
                r"sha256:[a-f0-9]{64}|[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", ref
            )
        ):
            return 400, {"error": "invalid_image_reference"}
    client.connect()
    listing = client.call("service_instance_list")
    if listing["tenantRef"] != PROJECT:
        raise PermissionError()
    matches = [
        item
        for item in listing["instances"]
        if item["metadata"]["name"] == "re8ch-build-registry"
    ]
    if len(matches) != 1:
        return 503, {"error": "registry_binding_required"}
    obj = matches[0]
    spec, status, meta = obj["spec"], obj["status"], obj["metadata"]
    if (spec["tenantRef"], spec["serviceClass"], spec["parameters"]["project"]) != (
        PROJECT,
        "registry.harbor.v1",
        PROJECT,
    ):
        raise PermissionError()
    result = dict(project=PROJECT, provider=VERSION, queryChargeAtoms="0")
    if (
        spec["lifecycle"] != "Requested"
        or status["phase"] != "Ready"
        or status["observedGeneration"] != meta["generation"]
    ):
        return 503, {
            **result,
            "error": "registry_unauthorized"
            if status.get("reason") == "unauthorized"
            else "registry_not_ready",
        }
    access = status["access"]
    if (
        access["project"] != PROJECT
        or access["credentialVerified"] is not True
        or not access["robotCredentialRef"]
    ):
        raise PermissionError()
    args = dict(credential_ref=access["robotCredentialRef"])
    if not inspect:
        page = client.call("runtime_image_catalog", action="list_repositories", **args)
        if page["tenant"] != PROJECT or page["project"] != PROJECT:
            raise PermissionError()
        result["repositories"] = [
            row["name"]
            for row in page["repositories"]
            if row["name"].startswith(PROJECT + "/")
        ]
    else:
        artifact = client.call(
            "runtime_image_catalog",
            action="get_artifact",
            repository=repo,
            reference=ref,
            **args,
        )
        digest = artifact["digest"]
        if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
            raise OSError()
        if ref != digest and not any(
            t["name"] == ref for t in artifact.get("tags") or []
        ):
            raise OSError()
        target = f"https://registry.re8ch.com/{PROJECT}/{repo}@{digest}"
        scope = provider.Scope("harbor", PROJECT, UUID(meta["uid"]), subject, target)
        now = int(time.time())
        # Active members have a non-transferable, request-local metadata read.
        from bifurcate_provider import authorize

        authorize(
            scope,
            provider.Grant(scope, "resource", "getArtifact", now + 1, True),
            "getArtifact",
            native=True,
            protected=False,
            now=now,
        )
        result.update(repository=repo, digest=digest, reference=ref)
    return 200, dict(state="completed", nativeStatus=200, result=result)

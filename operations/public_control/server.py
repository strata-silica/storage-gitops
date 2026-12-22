"""Public storage contract. Never mount the operator console or provider secrets."""

import hashlib
import http.client
import json
import os
import re
import threading
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from uuid import UUID

ROOT = Path(__file__).resolve().parent
ORG = os.environ.get("STORAGE_ORG", "")
READS = {"getOperatorCapabilities", "storage_registry_health"}


IMAGE_READS = {"storage_registry_summary", "storage_artifact_inspect"}
CATALOG_ORIGIN = "https://catalog.re8ch.com"


CATALOG_PATH = "/v1/catalog/capabilities"
CATALOG_AUDIENCE = "https://strata-storage.service.re8ch.com"
CATALOG_ISSUER = "https://tools.service.re8ch.com/invocation"
CATALOG_SCOPE = "storage:capabilities:read"


def catalog_contract():
    return {
        "openapi": "3.1.0",
        "info": {"title": "Strata Catalog", "version": "1.0.0"},
        "servers": [{"url": CATALOG_AUDIENCE}],
        "security": [{"invocation": []}],
        "components": {
            "securitySchemes": {
                "invocation": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                }
            }
        },
        "paths": {
            CATALOG_PATH: {
                "get": {
                    "operationId": "strata_capabilities",
                    "summary": "List supported storage interface families without operator state",
                    "x-re8ch-scopes": [CATALOG_SCOPE],
                    "responses": {
                        "200": {
                            "description": "Supported storage interfaces",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "required": ["interfaces"],
                                        "properties": {
                                            "interfaces": {
                                                "type": "array",
                                                "items": {"type": "string"},
                                            }
                                        },
                                    }
                                }
                            },
                        },
                        "401": {"description": "Invalid invocation token"},
                        "403": {
                            "description": "Invocation outside the registered binding"
                        },
                        "503": {"description": "No trusted binding available"},
                    },
                }
            }
        },
    }


def mount_catalog_dependency(root):
    wheel = root / "pyjwt-2.15.1-py3-none-any.whl"
    if not wheel.exists():
        return
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest != "42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193":
        raise RuntimeError("invalid PyJWT artifact")
    sys.path.insert(0, str(wheel))


def catalog_read(bearer, routes):
    # The operator's UserHub token and the delegated provider token are disjoint.
    unavailable = 503, {"error": "catalog_binding_unavailable"}
    invalid = 401, {"error": "invalid_invocation"}
    if not re.fullmatch(r"Bearer [A-Za-z0-9._-]{16,8192}", bearer):
        return invalid
    try:
        import jwt

        config = json.loads((ROOT / "catalog-binding.json").read_bytes())
        if (
            not ORG
            or ORG == "admin"
            or config["activeOrgRef"] != ORG
            or not all(
                isinstance(config[k], str) and config[k]
                for k in ("ownerOrgRef", "bindingRef", "toolRef")
            )
        ):
            return unavailable
        keys = jwt.PyJWKSet.from_dict(config["jwks"]).keys
    except (OSError, ImportError, KeyError, TypeError, ValueError, AttributeError):
        return unavailable
    except jwt.PyJWTError:
        return unavailable
    raw = bearer[7:]
    try:
        header = jwt.get_unverified_header(raw)
        kid = header.get("kid")
        trusted = [
            key
            for key in keys
            if kid and key.key_id == kid and key.algorithm_name == "RS256"
        ]
        if len(trusted) != 1 or trusted[0].key.key_size < 2048:
            return invalid
        claims = jwt.decode(
            raw,
            trusted[0].key,
            algorithms=["RS256"],
            issuer=CATALOG_ISSUER,
            audience=CATALOG_AUDIENCE,
            options={"strict_aud": True, "require": ["iat", "exp", "sub", "jti"]},
        )
        if (
            not claims["sub"]
            or not claims["jti"]
            or any(type(claims[k]) is not int for k in ("exp", "iat"))
            or not 0 < claims["exp"] - claims["iat"] <= 300
        ):
            return invalid
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError):
        return invalid
    expected = {
        "active_org_ref": ORG,
        "owner_org_ref": config["ownerOrgRef"],
        "binding_ref": config["bindingRef"],
        "tool_ref": config["toolRef"],
        "scopes": [CATALOG_SCOPE],
    }
    if any(claims.get(k) != value for k, value in expected.items()):
        return 403, {"error": "invocation_outside_binding"}
    families = {
        name.split("_")[1]
        for _, _, name in routes
        if policy(name) == "resource-binding"
    }
    return 200, {"interfaces": sorted(families)}


def policy(name):
    if name in IMAGE_READS:
        return "organization-member"
    if name in READS:
        return "identity"
    if name.startswith(
        (
            "storage_volume_",
            "storage_filesystem_",
            "storage_snapshot_",
            "storage_bucket_",
            "storage_artifact_",
            "storage_transfer_",
            "storage_registry_",
        )
    ):
        return "resource-binding"
    return "provider-only"


def contract(console, app):
    doc = {
        "openapi": "3.0.3",
        "info": {
            "title": "Strata Silica Storage Control",
            "version": "1.1.0",
            "description": "Use a biziops bearer session. Check x-access before calling. Provider operations require a separate management binding.",
        },
        "servers": [{"url": "/"}],
        "security": [{"biziops": []}],
        "components": {
            "securitySchemes": {"biziops": {"type": "http", "scheme": "bearer"}},
            "schemas": {},
        },
        "paths": {},
    }
    routes = []
    for source in (console, app):
        schemas = dict(source["components"]["schemas"])
        if source is console:
            schemas.pop("TaskReceipt", None)
        doc["components"]["schemas"].update(schemas)
        for path, methods in source["paths"].items():
            if source is console and path in {"/v1/tasks", "/v1/tasks/{id}"}:
                continue
            if path in doc["paths"] or not path.startswith("/v1/"):
                raise ValueError("invalid operation path")
            doc["paths"][path] = {}
            for method, spec in methods.items():
                name = spec["operationId"]
                op = {
                    k: v
                    for k, v in spec.items()
                    if k
                    in (
                        "operationId",
                        "parameters",
                        "requestBody",
                        "responses",
                        "tags",
                        "summary",
                    )
                }
                op["x-access"] = policy(name)
                op["x-bound"] = name in READS or (
                    ORG == "re8ch" and name in IMAGE_READS
                )
                op["responses"] = {
                    **op["responses"],
                    "401": {"description": "Bearer session required"},
                    "403": {"description": "Insufficient authority"},
                    "503": {"description": "Binding or dependency unavailable"},
                }
                doc["paths"][path][method] = op
                pattern = "/".join(
                    "[a-zA-Z0-9_-]{1,128}" if part.startswith("{") else re.escape(part)
                    for part in path.split("/")
                )
                routes.append((method.upper(), re.compile(pattern), name))
    if len(routes) != 61 or len(set(x[2] for x in routes)) != 61:
        raise ValueError("review storage contract changes")
    return doc, routes


def read(host, path, bearer=None):
    conn = http.client.HTTPSConnection(host, timeout=5)
    try:
        headers = {"Accept": "application/json"}
        if bearer:
            headers["Authorization"] = bearer
        conn.request("GET", path, headers=headers)
        res = conn.getresponse()
        if res.status in (401, 403) and bearer:
            raise PermissionError()
        if res.status != 200:
            raise OSError("upstream unavailable")
        value = json.loads(res.read(1048577))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    finally:
        conn.close()


def identity(bearer, member=False):
    if not re.fullmatch(r"Bearer [A-Za-z0-9._~-]{16,8192}", bearer):
        raise PermissionError()
    principal = read("api.re8ch.com", "/auth/v2/me", bearer)["identity"]["subject"]
    if not UUID(principal).int:
        raise PermissionError()
    ctx = read("api.re8ch.com", "/auth/v2/catalog-context", bearer)
    if (
        not ORG
        or ORG == "admin"
        or ctx["userId"] != principal
        or ctx["activeTenantRef"] != ORG
    ):
        return False
    active = [
        m
        for m in ctx["memberships"]
        if m["tenantRef"] == ORG and m["status"] == "active"
    ]
    if member:
        return principal if ORG == "re8ch" and len(active) == 1 else False
    return len(active) == 1 and active[0]["role"] in ("owner", "admin")


def control(name, bearer, query="", images=None, provider=None):
    try:
        if name in IMAGE_READS:
            subject = identity(bearer, member=True)
            if not subject:
                return 403, {"error": "active_re8ch_membership_required"}
            return images.lookup(
                images.Catalog(bearer),
                provider,
                subject,
                parse_qs(query, keep_blank_values=True, max_num_fields=4),
                name == "storage_artifact_inspect",
            )
        if not identity(bearer):
            return 403, {"error": "active_organization_manager_required"}
    except PermissionError:
        return 401, {"error": "invalid_session"}
    if name == "getOperatorCapabilities":
        return 200, {
            "organization": ORG,
            "bound": sorted(READS | (IMAGE_READS if ORG == "re8ch" else set())),
            "operatorCredentials": False,
        }
    if name == "storage_registry_health":
        state = read("registry.re8ch.com", "/api/v2.0/health").get("status")
        if state not in ("healthy", "unhealthy"):
            raise ValueError()
        return 200, {
            "state": "completed",
            "nativeStatus": 200,
            "result": {"status": state},
        }
    if policy(name) == "provider-only":
        return 403, {"error": "provider_authority_required"}
    return 503, {"error": "resource_binding_required"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def catalog_headers(self):
        if self.headers.get("Origin") == CATALOG_ORIGIN and urlsplit(
            self.path
        ).path in ("/v1/registry/summary", "/v1/artifact/inspect"):
            self.send_header("Access-Control-Allow-Origin", CATALOG_ORIGIN)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET")

    def do_OPTIONS(self):
        self.send_response(204)
        self.catalog_headers()
        self.end_headers()

    def respond(self, status, value):
        body = (
            value
            if isinstance(value, bytes)
            else json.dumps(value, separators=(",", ":")).encode()
        )
        self.send_response(status)
        self.catalog_headers()
        self.send_header(
            "Content-Type",
            "text/html; charset=utf-8"
            if isinstance(value, bytes)
            else "application/json",
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        if status == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="storage"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_request(self):
        path = urlsplit(self.path).path
        if self.command in ("GET", "HEAD"):
            if path == "/catalog/openapi.json":
                return self.respond(200, catalog_contract())
            if path == CATALOG_PATH and self.command == "GET":
                headers = self.headers.get_all("Authorization", [])
                if len(headers) != 1:
                    return self.respond(401, {"error": "bearer_required"})
                if self.path != path:
                    return self.respond(400, {"error": "no_parameters"})
                return self.respond(*catalog_read(headers[0], self.server.routes))
            if path == "/healthz":
                return self.respond(
                    200,
                    {
                        "service": "strata-storage",
                        "operations": len(self.server.routes),
                        "bifurcate": self.server.images.VERSION,
                    },
                )
            if path == "/openapi.json":
                return self.respond(200, self.server.doc)
            if path == "/":
                return self.respond(200, self.server.page)
        for method, pattern, name in self.server.routes:
            if pattern.fullmatch(path) and self.command == method:
                headers = self.headers.get_all("Authorization", [])
                if len(headers) != 1:
                    return self.respond(401, {"error": "bearer_required"})
                try:
                    status, value = control(
                        name,
                        headers[0],
                        urlsplit(self.path).query,
                        self.server.images,
                        self.server.provider,
                    )
                except (
                    ValueError,
                    OSError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    http.client.HTTPException,
                ):
                    status, value = 503, {"error": "dependency_unavailable"}
                return self.respond(status, value)
        return self.respond(404, {"error": "unknown_operation"})

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request


class Server(ThreadingHTTPServer):
    slots = threading.BoundedSemaphore(24)

    def process_request(self, request, address):
        request.settimeout(10)
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()


if __name__ == "__main__":
    if not ORG or ORG == "admin":
        raise SystemExit("application organization required")
    sys.path.insert(0, str(ROOT))
    import images

    # Existing installations mount wheel artifacts in the read-only contract volume.
    mount_catalog_dependency(ROOT)
    provider = images.load_provider()
    doc, routes = contract(
        *[
            json.loads((ROOT / (name + ".json")).read_text())
            for name in ("console", "app")
        ]
    )
    with Server(("", 8080), Handler) as server:
        server.doc, server.routes = doc, routes
        server.images, server.provider = images, provider
        server.page = (ROOT / "index.html").read_bytes()
        server.serve_forever()

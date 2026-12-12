"""A local, capability-scoped broker for one live application instance."""

import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time
import threading
import uuid

ROOT = Path(__file__).resolve().parents[2]
DRIVERS = {
    "redis": {"inspect", "purge", "hot-check"},
    "comfyui": {"inspect", "unload", "reclaim", "hot-check"},
}


class Failure(Exception):
    def __init__(self, message, status=409):
        self.status = status
        super().__init__(message)


def need(ok, message="invalid_request", status=400):
    if not ok:
        raise Failure(message, status)


class Pod:
    def __init__(self, a):
        for value in (a.namespace, a.pod, a.container):
            need(
                re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}", value) and ".." not in value
            )
        self.args = a
        self.prefix = ["kubectl", "--context", a.context, "--request-timeout=20s"]
        self.identity = self.current()
        self.name = f"{a.namespace}/{a.pod}/{a.container}"

    def run(self, *cmd, body=None):
        p = subprocess.run(
            self.prefix + list(cmd), input=body, capture_output=True, timeout=25
        )
        need(p.returncode == 0, "application_transport_failed", 502)
        return p.stdout

    def current(self):
        a = self.args
        fields = "{.metadata.uid} {.metadata.deletionTimestamp} {.status.phase} {range .status.containerStatuses[*]}{.name}={.ready}:{.restartCount} {end}"
        raw = (
            self.run("-n", a.namespace, "get", "pod", a.pod, "-o", "jsonpath=" + fields)
            .decode()
            .split()
        )
        need(len(raw) > 2 and raw[1] == "Running", "pod_not_running", 409)
        state = next((v for v in raw[2:] if v.startswith(a.container + "=true:")), None)
        need(state, "container_not_ready", 409)
        return raw[0], state

    def verify(self):
        need(self.current() == self.identity, "application_instance_changed", 409)

    def redis(self, *args):
        a = self.args
        out = self.run(
            "-n",
            a.namespace,
            "exec",
            "pod/" + a.pod,
            "-c",
            a.container,
            "--",
            "redis-cli",
            "--raw",
            *args,
        )
        return out.decode().rstrip("\r\n")

    def comfy(self, path, body=None):
        a = self.args
        url = f"/api/v1/namespaces/{a.namespace}/pods/{a.pod}:8188/proxy/{path}"
        if body is None:
            raw = self.run("get", "--raw", url)
        else:
            self.verify()
            raw = self.run(
                "create", "--raw", url, "-f", "-", body=json.dumps(body).encode()
            )
        return json.loads(raw) if raw.strip() else {}


class Redis:
    def __init__(self, pod):
        self.pod = pod

    def inspect(self):
        fields = dict(
            x.split(":", 1)
            for x in self.pod.redis("INFO", "memory").splitlines()
            if ":" in x
        )
        return {
            k: int(fields[k]) for k in ("used_memory", "used_memory_rss", "maxmemory")
        }

    def purge(self):
        before = self.inspect()
        self.pod.verify()
        need(self.pod.redis("MEMORY", "PURGE") == "OK", "purge_rejected", 502)
        return {"before": before, "after": self.inspect(), "acknowledged": True}

    def hot(self):
        # Atomic update/delete checks prevent acting on an expired or replaced key.
        key = "strata:hot:" + uuid.uuid4().hex
        r = self.pod.redis
        before = self.inspect()
        need(
            not before["maxmemory"]
            or before["maxmemory"] - before["used_memory"] > 1048576,
            "insufficient_headroom",
            409,
        )
        self.pod.verify()
        need(
            r("SET", key, "a" * 4096, "NX", "EX", "180") == "OK",
            "create_not_confirmed",
            409,
        )
        try:
            first = int(r("MEMORY", "USAGE", key))
            need(r("GET", key) == "a" * 4096, "initial_read_failed", 502)
            self.pod.verify()
            changed = r(
                "EVAL",
                "if redis.call('get',KEYS[1])==string.rep('a',4096) then redis.call('set',KEYS[1],string.rep('b',16384),'EX',180); return 1 end; return 0",
                "1",
                key,
            )
            need(changed == "1", "update_not_confirmed", 409)
            second = int(r("MEMORY", "USAGE", key))
            need(
                r("GET", key) == "b" * 16384 and second > first,
                "changed_read_failed",
                502,
            )
        finally:
            self.pod.verify()
            deleted = r(
                "EVAL",
                "local v=redis.call('get',KEYS[1]); if v==string.rep('a',4096) or v==string.rep('b',16384) then return redis.call('del',KEYS[1]) end; return 0",
                "1",
                key,
            )
            need(deleted == "1" and r("EXISTS", key) == "0", "cleanup_unconfirmed", 502)
        need(r("PING") == "PONG", "postcheck_failed", 502)
        return dict(
            passed=True,
            cleanup="verified",
            keyBytes=[first, second, 0],
            before=before,
            after=self.inspect(),
        )


class Comfy:
    def __init__(self, pod):
        self.pod = pod

    def idle(self):
        need(
            self.pod.comfy("prompt")["exec_info"]["queue_remaining"] == 0,
            "application_busy",
            409,
        )

    def inspect(self):
        stats = self.pod.comfy("system_stats")
        d = stats["devices"][0]
        need(d["type"] != "cpu", "no_accelerator", 409)
        return {
            k: d[k]
            for k in [
                "type",
                "vram_total",
                "vram_free",
                "torch_vram_total",
                "torch_vram_free",
            ]
        }

    def release(self, reset):
        before = self.inspect()
        self.idle()
        self.pod.comfy("free", {"unload_models": True, "free_memory": reset})
        for _ in range(8):
            time.sleep(1)
            after = self.inspect()
            if after["torch_vram_total"] < before["torch_vram_total"]:
                break
        return dict(
            before=before,
            after=after,
            observedDecrease=after["torch_vram_total"] < before["torch_vram_total"],
        )

    def task(self, side):
        # Fixed input, no customer prompts, no model loads and no output files.
        graph = {
            "1": {
                "class_type": "EmptyImage",
                "inputs": {
                    "width": side,
                    "height": side,
                    "batch_size": 1,
                    "color": side,
                },
            },
            "2": {
                "class_type": "Canny",
                "inputs": {
                    "image": ["1", 0],
                    "low_threshold": 0.2,
                    "high_threshold": 0.6,
                },
            },
            "3": {"class_type": "SaveImageWebsocket", "inputs": {"images": ["2", 0]}},
        }
        self.idle()
        pid = self.pod.comfy(
            "prompt", {"prompt": graph, "client_id": uuid.uuid4().hex}
        )["prompt_id"]
        need(str(uuid.UUID(pid)) == pid, "invalid_prompt_id", 502)
        for _ in range(60):
            time.sleep(0.25)
            entry = self.pod.comfy("history/" + pid).get(pid)
            if entry:
                sampled = self.inspect()
                self.pod.comfy("history", {"delete": [pid]})
                need(
                    pid not in self.pod.comfy("history/" + pid),
                    "history_cleanup_failed",
                    502,
                )
                need(
                    entry["status"]["status_str"] == "success",
                    "application_job_failed",
                    502,
                )
                return sampled
        raise Failure("job_not_confirmed", 504)

    def hot(self):
        self.idle()
        before = self.inspect()
        need(
            before["torch_vram_total"] == 0 and before["vram_free"] >= 1024**3,
            "requires_cold_idle_gpu",
            409,
        )
        for node, module in [
            ("EmptyImage", "nodes"),
            ("Canny", "comfy_extras.nodes_canny"),
            ("SaveImageWebsocket", "custom_nodes.websocket_image_save"),
        ]:
            need(
                self.pod.comfy("object_info/" + node)[node]["python_module"] == module,
                "unsupported_node",
                409,
            )
        try:
            # An idle Comfy worker can garbage-collect immediately after its first job.
            self.task(128)
            first = self.task(384)
            second = self.task(768)
        finally:
            release = self.release(True)
        self.idle()
        after = self.inspect()
        evidence = [x["torch_vram_total"] for x in (before, first, second, after)]
        verified = (
            evidence[1] > 0
            and evidence[2] > evidence[1]
            and evidence[3] == 0
            and release["observedDecrease"]
        )
        return dict(
            passed=verified,
            cleanup="verified" if evidence[3] == 0 else "unknown",
            torchReservedBytes=evidence,
            release=release,
            before=before,
            after=after,
        )


class Broker:
    def __init__(self, pod, driver, allowed, ttl):
        need(allowed and set(allowed) <= DRIVERS[driver] and 1 <= ttl <= 3600)
        if driver == "comfyui" and "hot-check" in allowed:
            need("reclaim" in allowed, "reclaim_scope_required", 403)
        self.pod = pod
        self.driver = driver
        self.app = (Redis if driver == "redis" else Comfy)(pod)
        self.allowed = set(allowed)
        self.secret = secrets.token_hex(32)
        self.deadline = time.monotonic() + ttl
        self.grant = None
        self.lock = threading.Lock()

    def call(self, token, method, path, body):
        need(re.fullmatch("[0-9a-f]{64}", token), "authorization_required", 401)
        with self.lock:
            now = time.monotonic()
            need(now < self.deadline, "operator_session_expired", 403)
            admin = secrets.compare_digest(token, self.secret)
            active = (
                self.grant
                and now < self.grant[2]
                and secrets.compare_digest(token, self.grant[0])
            )
            need(admin or active, "access_denied", 403)
            if path == "/v1/app/grant":
                need(admin, "operator_only", 403)
                if method == "DELETE":
                    self.grant = None
                    return {"revoked": True}
                need(
                    method == "POST"
                    and isinstance(body, dict)
                    and set(body) == {"scopes", "ttl"}
                )
                scopes, ttl = body["scopes"], body["ttl"]
                need(
                    type(ttl) is int
                    and 1 <= ttl <= 3600
                    and isinstance(scopes, list)
                    and scopes
                    and all(isinstance(k, str) for k in scopes)
                )
                need(set(scopes) <= self.allowed, "scope_denied", 403)
                if self.driver == "comfyui" and "hot-check" in scopes:
                    need("reclaim" in scopes, "reclaim_scope_required", 403)
                self.pod.verify()
                self.grant = (
                    secrets.token_hex(32),
                    set(scopes),
                    min(self.deadline, now + ttl),
                )
                return dict(
                    token=self.grant[0],
                    scopes=scopes,
                    app=self.pod.name,
                    driver=self.driver,
                    expiresIn=max(0, int(self.grant[2] - time.monotonic())),
                )
            action = path.removeprefix("/v1/app/")
            need(
                path == "/v1/app/" + action
                and action in self.allowed
                and (admin or action in self.grant[1]),
                "scope_denied",
                403,
            )
            need(not body and method == ("GET" if action == "inspect" else "POST"))
            if action == "hot-check":
                from check_history import Run

                run = Run(
                    self.driver,
                    dict(
                        context=self.pod.args.context,
                        identity=self.pod.identity,
                        app=self.pod.name,
                        scopes=sorted(self.allowed if admin else self.grant[1]),
                    ),
                )
                try:
                    self.pod.verify()
                    result = self.app.hot()
                    self.pod.verify()
                except Exception as exc:
                    run.finish(
                        dict(
                            passed=False,
                            error=str(exc)
                            if isinstance(exc, Failure)
                            else type(exc).__name__,
                            cleanup="unconfirmed",
                        )
                    )
                    raise
                run.finish(result)
                return dict(
                    app=self.pod.name,
                    driver=self.driver,
                    action=action,
                    instance=self.pod.identity[0],
                    **result,
                )
            self.pod.verify()
            result = {
                "inspect": self.app.inspect,
                "purge": getattr(self.app, "purge", None),
                "reclaim": lambda: self.app.release(True),
                "unload": lambda: self.app.release(False),
            }[action]()
            self.pod.verify()
            return dict(
                app=self.pod.name,
                driver=self.driver,
                action=action,
                instance=self.pod.identity[0],
                **result,
            )


def handler(broker):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def request_api(self):
            self.connection.settimeout(8)
            try:
                need(
                    self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                    and not self.headers.get("Origin"),
                    "local_client_required",
                    403,
                )
                need(not self.headers.get("Transfer-Encoding"))
                n = int(self.headers.get("Content-Length", "0"))
                need(0 <= n <= 4096)
                if self.command == "GET" and self.path == "/openapi.json":
                    result = json.loads((ROOT / "api/app/openapi.json").read_bytes())
                    result["servers"] = [{"url": "http://" + self.headers["Host"]}]
                else:
                    auth = self.headers.get("Authorization", "")
                    need(auth.startswith("Bearer "), "authorization_required", 401)
                    result = broker.call(
                        auth[7:],
                        self.command,
                        self.path,
                        json.loads(self.rfile.read(n)) if n else None,
                    )
                status = 502 if result.get("passed") is False else 200
            except Failure as e:
                status, result = e.status, dict(error=str(e))
            except (KeyError, ValueError, TypeError, IndexError):
                status, result = 400, dict(error="invalid_request_or_provider_response")
            except (OSError, subprocess.SubprocessError):
                status, result = 502, dict(error="transport_or_unknown_outcome")
            data = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = request_api

    return Handler


def save(path, value):
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as f:
        json.dump(value, f)


def serve(a):
    broker = Broker(Pod(a), a.driver, a.allow, a.ttl)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler(broker)) as server:
        server.daemon_threads = False
        server.timeout = 1
        save(a.admin_file, dict(port=server.server_port, token=broker.secret))
        try:
            print(
                json.dumps(
                    dict(
                        app=broker.pod.name,
                        driver=a.driver,
                        allowed=a.allow,
                        port=server.server_port,
                    )
                ),
                flush=True,
            )
            while time.monotonic() < broker.deadline:
                server.handle_request()
        finally:
            a.admin_file.unlink(missing_ok=True)


def client(a):
    path = a.admin_file if a.action in ("grant", "revoke") else a.access_file
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as f:
        st = os.fstat(f.fileno())
        need(
            stat.S_ISREG(st.st_mode)
            and not st.st_mode & 0o077
            and st.st_uid == os.getuid(),
            "private_access_file_required",
        )
        binding = json.load(f)
    port = binding["port"]
    need(type(port) is int and 0 < port < 65536)
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    grant = a.action == "grant"
    action = "grant" if a.action == "revoke" else a.action
    method = {"inspect": "GET", "revoke": "DELETE"}.get(a.action, "POST")
    body = json.dumps(dict(scopes=a.scope, ttl=a.ttl)) if grant else None
    c.request(
        method,
        "/v1/app/" + action,
        body,
        {
            "Authorization": "Bearer " + binding["token"],
            "Content-Type": "application/json",
        },
    )
    r = c.getresponse()
    out = json.loads(r.read())
    c.close()
    if grant and r.status == 200:
        save(a.access_file, dict(port=port, token=out.pop("token")))
    print(json.dumps(out))
    return int(r.status != 200)


def main(argv):
    p = argparse.ArgumentParser(prog="storagectl app")
    commands = p.add_subparsers(dest="action", required=True)
    for action in [
        "serve",
        "grant",
        "revoke",
        "inspect",
        "purge",
        "unload",
        "reclaim",
        "hot-check",
    ]:
        sub = commands.add_parser(action)
        if action in ("serve", "grant", "revoke"):
            sub.add_argument("--admin-file", type=Path, required=True)
        if action not in ("serve", "revoke"):
            sub.add_argument("--access-file", type=Path, required=True)
        if action in ("serve", "grant"):
            sub.add_argument("--ttl", type=int, default=900)
        if action == "serve":
            for field in ("context", "namespace", "pod", "container"):
                sub.add_argument("--" + field, required=True)
            sub.add_argument("--driver", choices=DRIVERS, required=True)
            sub.add_argument("--allow", action="append", required=True)
        if action == "grant":
            sub.add_argument("--scope", action="append", required=True)
    a = p.parse_args(argv)
    try:
        if a.action == "serve":
            serve(a)
            return 0
        return client(a)
    except KeyboardInterrupt:
        return 0
    except (
        Failure,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ) as e:
        print(
            json.dumps(
                {"error": str(e) if isinstance(e, Failure) else type(e).__name__}
            )
        )
        return 1

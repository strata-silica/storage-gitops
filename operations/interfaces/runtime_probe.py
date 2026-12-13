"""Run only pinned image pulls through customer-operated local CRI adapters."""

import concurrent.futures
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import secrets
import sys
from urllib.parse import urlsplit

from image_gate import LOCK, inventory, resolve, destination, probe, classify

CODES = {
    "authorization",
    "capacity",
    "dns",
    "integrity",
    "network",
    "not_found",
    "platform",
    "rate_limit",
    "registry",
    "runtime",
    "timeout",
    "tls",
    "passed",
}


def fingerprint():
    return hashlib.sha256(LOCK.read_bytes()).hexdigest()


def challenge(target, revision, mirror=""):
    return dict(
        target=target,
        revision=revision,
        nonce=secrets.token_hex(32),
        lock=fingerprint(),
        origin=destination(mirror),
    )


def check(response, request):
    if not isinstance(response, dict) or response.get("challenge") != request:
        raise ValueError("stale_or_wrong_target")
    states = response.get("states")
    if (
        not isinstance(states, dict)
        or set(states) != set(inventory().values())
        or any(v not in CODES for v in states.values())
    ):
        raise ValueError("incomplete_evidence")
    return states


def serve(args):
    if not re.fullmatch("[a-z0-9-]{1,64}", args.target or ""):
        raise SystemExit("private target alias required")
    token = os.environ.get("STORAGE_PROBE_AUTH", "")
    if len(token) < 32:
        raise SystemExit("probe authorization unavailable")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/storage/images/pull" or not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + token).encode(),
            ):
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 2048:
                    raise ValueError()
                body = json.loads(self.rfile.read(length))
                if (
                    not isinstance(body, dict)
                    or set(body) != {"nonce", "revision", "lock", "origin", "target"}
                    or body["target"] != args.target
                    or not re.fullmatch("[a-f0-9]{64}", body["nonce"])
                    or not re.fullmatch("[a-f0-9]{40}", body["revision"])
                    or body["lock"] != fingerprint()
                    or body["origin"] not in (destination(), destination(args.mirror))
                ):
                    raise ValueError()
            except (ValueError, TypeError):
                self.send_error(409)
                return
            cli = ["k3s", "crictl"] if args.k3s else ["crictl"]
            states = {
                d: probe(resolve(name, "" if body["origin"] == destination() else args.mirror), cli)
                for name, d in inventory().items()
            }
            data = json.dumps(dict(challenge=body, states=states)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


def contact(item):
    target, url = item
    alias = hashlib.sha256(target.encode()).hexdigest()[:16]
    result = {"targetHash": alias, "passed": False}
    try:
        addr = urlsplit(url)
        if (
            addr.scheme != "https"
            or not addr.hostname
            or addr.username
            or addr.password
            or addr.path
            or addr.query
            or addr.fragment
        ):
            raise ValueError()
        client = http.client.HTTPSConnection(
            addr.hostname, addr.port or 443, timeout=1200
        )
        req = challenge(target, os.environ["GITHUB_SHA"])
        client.request(
            "POST",
            "/v1/storage/images/pull",
            json.dumps(req),
            {
                "Authorization": "Bearer " + os.environ["STORAGE_PROBE_AUTH"],
                "Content-Type": "application/json",
            },
        )
        resp = client.getresponse()
        if resp.status != 200:
            return dict(result, error="probe_http_" + str(resp.status))
        states = check(json.loads(resp.read(16385)), req)
        result.update(states=states, passed=set(states.values()) == {"passed"})
    except (OSError, http.client.HTTPException) as exc:
        result.update(error=classify(str(exc)))
    except (KeyError, ValueError, TypeError):
        result.update(error="invalid_probe_evidence")
    return result


def main():
    targets = json.loads(os.getenv("STORAGE_PROBE_TARGETS") or "{}")
    if (
        not isinstance(targets, dict)
        or not targets
        or len(os.getenv("STORAGE_PROBE_AUTH", "")) < 32
        or not all(
            isinstance(v, str) and re.fullmatch("[a-z0-9-]{1,64}", k)
            for k, v in targets.items()
        )
    ):
        print('{"passed":false,"error":"target_binding_missing"}')
        return 1
    with concurrent.futures.ThreadPoolExecutor(4) as workers:
        reports = list(workers.map(contact, targets.items()))
    passed = all(row["passed"] for row in reports)
    print(
        json.dumps(
            dict(
                revision=os.environ["GITHUB_SHA"],
                lock=fingerprint(),
                targets=reports,
                passed=passed,
            )
        )
    )
    return int(not passed)


if __name__ == "__main__":
    sys.exit(main())

"""Public identity discovery without following a login redirect or reading a session."""

import http.client
import json
import sys
from urllib.parse import urlsplit

REGISTRY = "https://registry.re8ch.com"
HUB = "https://auth.re8ch.com/#access"
ISSUER = "db-rw.re8ch.com"


def inspect_identity():
    checks = []

    def get(host, path, check):
        connection = http.client.HTTPSConnection(host, timeout=12)
        item = dict(origin="https://" + host, path=path, verified=False)
        checks.append(item)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            item["status"] = response.status
            item["verified"] = bool(check(response))
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as exc:
            item["error"] = type(exc).__name__
        finally:
            connection.close()

    def redirect(response):
        url = urlsplit(response.getheader("Location", ""))
        return (
            response.status in (302, 303)
            and url.scheme == "https"
            and url.netloc == ISSUER
            and url.path == "/auth/v1/oauth/authorize"
        )

    def hub(response):
        body = response.read(2097152)
        return response.status == 200 and b'id="password-update"' in body

    host = urlsplit(REGISTRY).hostname
    get(
        host,
        "/api/v2.0/systeminfo",
        lambda r: (
            r.status == 200
            and json.loads(r.read(65536)).get("auth_mode") == "oidc_auth"
        ),
    )
    get(host, "/c/oidc/login", redirect)
    get(
        ISSUER,
        "/auth/v1/health",
        lambda r: r.status == 200 and bool(json.loads(r.read(65536)).get("version")),
    )
    get("auth.re8ch.com", "/index.html", hub)
    return dict(
        login=REGISTRY + "/c/oidc/login",
        password=HUB,
        checks=checks,
        discoveryVerified=all(item["verified"] for item in checks),
        personalLogin="unverified",
        passwordChange="unverified",
    )


if __name__ == "__main__":
    result = inspect_identity()
    print(json.dumps(result))
    sys.exit(int(not result["discoveryVerified"]))

"""Native Harbor operation discovery and direct HTTPS invocation."""

import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

SCHEMA = Path(__file__).resolve().parents[2] / "api/harbor/swagger.json"


def origin(url):
    parsed = urlsplit(url or "")
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not re.fullmatch(r"[a-zA-Z0-9.\-:\[\]]+", parsed.netloc)
    ):
        raise ValueError(
            "provide the Harbor HTTPS origin without a path or credentials"
        )
    return parsed.netloc


def pairs(values):
    result = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key or not value or key in result:
            raise ValueError("expected unique name=value arguments")
        result[key] = value
    return result


def resolve(args):
    spec = json.loads(SCHEMA.read_text())
    if args.context or args.allow_http:
        raise ValueError("use direct Harbor HTTPS")
    if args.method != "call" and (
        args.param or args.query or args.body_file or args.confirm
    ):
        raise ValueError("request arguments require call")
    if args.method == "openapi":
        if args.path:
            raise ValueError("unexpected operation")
        spec.update(host=origin(args.url), schemes=["https"])
        return spec
    operations = {
        op["operationId"]: (route, verb.upper(), op)
        for route, methods in spec["paths"].items()
        for verb, op in methods.items()
    }
    if args.method == "operations":
        return [
            {"id": key, "method": verb, "path": route, "summary": op.get("summary", "")}
            for key, (route, verb, op) in sorted(operations.items())
            if not args.path or args.path.lower() in (key + " " + route).lower()
        ]
    if args.path not in operations:
        raise ValueError("unknown operation; use harbor operations")
    route, verb, op = operations[args.path]
    parameters = [
        spec["parameters"][p["$ref"].split("/")[-1]] if "$ref" in p else p
        for p in op.get("parameters", [])
    ]
    if args.method == "describe":
        return dict(op, path=route, method=verb, parameters=parameters)
    origin(args.url)
    if args.path in ("CreateRobot", "RefreshSec"):
        raise ValueError(
            "use harbor robot create or rotate with a private delivery sink"
        )
    if verb not in ("GET", "HEAD") and not args.confirm:
        raise ValueError("review harbor describe and supply --confirm for writes")
    values, query = pairs(args.param), pairs(args.query)
    if set(values) != set(re.findall(r"{([^}]+)}", route)):
        raise ValueError("path parameters do not match operation")
    if set(query) - {p["name"] for p in parameters if p["in"] == "query"}:
        raise ValueError("unknown query parameter")
    for p in parameters:
        if p.get("required") and p["in"] == "query" and p["name"] not in query:
            raise ValueError("missing required query")
        if p.get("required") and p["in"] == "body" and not args.body_file:
            raise ValueError("missing --body-file")
    if args.body_file and not any(p["in"] == "body" for p in parameters):
        raise ValueError("unexpected request body")
    for key, value in values.items():
        if (
            "%" in value
            or "\\" in value
            or any(part in ("", ".", "..") for part in value.split("/"))
            or ("/" in value and key != "repository_name")
        ):
            raise ValueError("unsafe path parameter")
        encoded = quote(value, safe="")
        if key == "repository_name":
            encoded = encoded.replace("%2F", "%252F")
        route = route.replace("{" + key + "}", encoded)
    args.method = verb
    args.path = route + ("?" + urlencode(query) if query else "")
    return None

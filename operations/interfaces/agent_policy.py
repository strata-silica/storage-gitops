"""Discover native operations and freeze provider-owned credit rules at admission."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
METHODS = {"get", "put", "post", "patch", "delete", "head", "options"}
DEFAULTS = dict(reserve=0, success=1, failure=0, cancelled=0, query=0,
                refundPercent=100, billChildren=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def quote(operation_id, policy=None):
    """Use trusted configuration only. Amounts are whole Credits per event."""
    if not isinstance(operation_id, str) or not operation_id:
        raise ValueError("missing operation")
    policy = {} if policy is None else policy
    if not isinstance(policy, dict):
        raise ValueError("expected operation rules")
    for name, overrides in policy.items():
        if not isinstance(name, str) or not isinstance(overrides, dict):
            raise ValueError("invalid operation rule")
        for key, value in overrides.items():
            if key not in DEFAULTS or type(value) is not type(DEFAULTS[key]):
                raise ValueError("invalid credit parameter")
            if value < 0 or value > (100 if key == "refundPercent" else 2**53-1):
                raise ValueError("credit value out of range")
    rules = {**DEFAULTS, **policy.get(operation_id, {})}
    encoded = json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()
    return dict(operationId=operation_id, unit="Credit", version=digest(encoded), rules=rules)


def settlement(snapshot, binding, task, event, *, query_id=None, child=False):
    """Produce one scoped settlement intent, never debit a public client."""
    op = snapshot["operationId"]
    if snapshot != quote(op, {op: snapshot["rules"]}):
        raise ValueError("invalid quote")
    if not all(isinstance(x, str) and x for x in (binding, task)):
        raise ValueError("missing binding or task")
    if event not in ("success", "failure", "cancelled", "query"):
        raise ValueError("invalid event")
    if event == "query" and (not isinstance(query_id, str) or not query_id):
        raise ValueError("query identity required")
    rules = snapshot["rules"]
    # Terminal transitions share one ledger key. Conflicting outcomes must fail closed.
    key = [binding, task, op, "query" if event == "query" else "terminal",
           query_id if event == "query" else None]
    reserved = 0 if event == "query" else rules["reserve"]
    price = rules[event]
    if child and not rules["billChildren"]:
        price = reserved = 0
    refund = max(0, reserved - price) * rules["refundPercent"] // 100
    return dict(eventId=digest(json.dumps(key).encode()), outcome=event,
                version=snapshot["version"], refund=refund,
                additional=max(0, price - reserved), total=max(price, reserved) - refund)


def index():
    documents = {}
    for entry in json.loads((ROOT / "api/standard.json").read_text())["documents"]:
        path = entry["path"].replace("swagger.yaml", "swagger.json")
        raw = (ROOT / path).read_bytes()
        operations = []
        for route, methods in sorted(json.loads(raw)["paths"].items()):
            for method, spec in sorted(methods.items()):
                if method not in METHODS:
                    continue
                pointer = route.replace("~", "~0").replace("/", "~1")
                operations.append(dict(method=method.upper(), path=route,
                    operationId=spec.get("operationId"), pointer=f"/paths/{pointer}/{method}"))
        documents[entry["id"]] = dict(schema="../" + path, sha256=digest(raw), operations=operations)
    return dict(version=1, documents=documents, defaults=DEFAULTS,
                authority="Reference only. Resolve the authenticated installation and resource binding before execution. Defaults are not a live price quote.")

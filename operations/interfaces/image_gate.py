"""Resolve reviewed images and probe the local CRI without changing its configuration."""

import argparse
import json
import hashlib
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "operations/images/lock.json"
def category(name):
    if any(x in name for x in ("csiaddons/", "csi-driver-rclone", "registrar:v2.16", "livenessprobe")):
        return "extensions"
    return "core"


def inventory():
    data = json.loads(LOCK.read_bytes())
    if not data or any(
        not re.fullmatch(r"sha256:[a-f0-9]{64}", d)
        or not re.fullmatch(
            r"(?:ghcr\.io|quay\.io|docker\.io|registry\.k8s\.io)/[a-z0-9._/-]+(?::[\w.-]+)?",
            name,
        )
        for name, d in data.items()
    ):
        raise ValueError("invalid image inventory")
    return data


def destination(mirror=""):
    if not mirror:
        return "publisher"
    if (
        not re.fullmatch(
            r"[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)*",
            mirror,
        )
        or ".." in mirror
    ):
        raise ValueError("invalid mirror")
    return mirror


def classify(error):
    msg = error.lower()
    if any(
        x in msg
        for x in (
            "invalid value",
            "invalid duration",
            "flag provided but not defined",
            "unknown flag",
        )
    ):
        return "runtime"
    for code, tokens in [
        ("dns", ["no such host", "name resolution", "lookup "]),
        ("tls", ["certificate", "x509", "tls handshake"]),
        ("authorization", ["unauthorized", "denied", "forbidden", "401", "403"]),
        ("rate_limit", ["429", "too many requests"]),
        ("platform", ["no match for platform", "no matching manifest"]),
        ("not_found", ["manifest unknown", "not found", "404"]),
        (
            "integrity",
            ["digest mismatch", "unexpected digest", "failed size validation"],
        ),
        ("capacity", ["no space left"]),
        (
            "network",
            [
                "timeout",
                "connection refused",
                "unreachable",
                "deadline exceeded",
                "connection reset",
            ],
        ),
        ("registry", ["502 bad", "503 service", "504 gateway"]),
    ]:
        if any(t in msg for t in tokens):
            return code
    return "runtime"


def resolve(image, mirror=""):
    data = inventory()
    name, _, digest = image.partition("@")
    if name.startswith("goharbor/"):
        name = "docker.io/" + name
    prefix = destination(mirror) + "/" if mirror else ""
    if prefix and name.startswith(prefix):
        name = name[len(prefix):]
    matches = {
        prefix + ref.split(":")[0] + "@" + d
        for ref, d in data.items()
        if (name == ref or (digest and name == ref.split(":")[0]))
        and (not digest or digest == d)
    }
    if len(matches) != 1:
        raise ValueError("unreviewed image")
    return matches.pop()


def rewrite(obj, mirror=""):
    if isinstance(obj, list):
        for item in obj:
            rewrite(item, mirror)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str) and (
                key == "image"
                or key
                in {
                    "plugin",
                    "addons",
                    "attacher",
                    "registrar",
                    "provisioner",
                    "resizer",
                    "snapshotter",
                }
                and "/" in value
                and value.startswith(("quay.io/", "registry.k8s.io/", "ghcr.io/"))
            ):
                obj[key] = resolve(value, mirror)
            else:
                rewrite(value, mirror)


def probe(ref, cli):
    try:
        result = subprocess.run(
            [*cli, "pull", ref], capture_output=True, text=True, timeout=600
        )
        if result.returncode:
            return classify(result.stderr)
        info = subprocess.run(
            [*cli, "inspecti", ref],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        if ref not in json.loads(info.stdout)["status"]["repoDigests"]:
            return "integrity"
        return "passed"
    except subprocess.TimeoutExpired:
        return "timeout"
    except (ValueError, KeyError, subprocess.SubprocessError, OSError):
        return "runtime"


def main(argv=None):
    p = argparse.ArgumentParser(prog="storagectl images")
    p.add_argument("action", choices=["list", "pull", "render", "serve"])
    p.add_argument("--group", choices=["all", "core", "extensions"], default="all")
    p.add_argument("--mirror", default="")
    p.add_argument(
        "--phase", choices=["bootstrap", "recovery", "normal"], default="bootstrap"
    )
    p.add_argument("--k3s", action="store_true")
    p.add_argument("--target")
    p.add_argument("--port", type=int, default=9270)
    a = p.parse_args(argv)
    if a.action == "serve":
        from runtime_probe import serve

        return serve(a)
    mirror = a.mirror if a.phase == "normal" else ""
    if a.action == "render":
        import yaml

        docs = list(yaml.safe_load_all(sys.stdin))
        rewrite(docs, mirror)
        print(yaml.safe_dump_all(docs, sort_keys=False))
        return 0
    rows = []
    for name, digest in inventory().items():
        if a.group != "all" and category(name) != a.group:
            continue
        ref = resolve(name, mirror)
        if a.action == "list":
            print(ref)
            continue
        status = probe(ref, ["k3s", "crictl"] if a.k3s else ["crictl"])
        rows.append(dict(digest=digest, status=status))
    if rows:
        ok = all(row["status"] == "passed" for row in rows)
        print(
            json.dumps(
                dict(
                    lock=hashlib.sha256(LOCK.read_bytes()).hexdigest(),
                    phase=a.phase,
                    passed=ok,
                    images=rows,
                )
            )
        )
        return int(not ok)
    return 0


if __name__ == "__main__":
    sys.exit(main())

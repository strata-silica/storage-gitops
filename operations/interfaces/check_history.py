"""Private local audit trail. Stateful checks always run live."""

import argparse
import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import uuid

HERE = Path(__file__).resolve().parent


def encoded(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def fingerprint(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def folder():
    p = (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "strata-storage"
        / "hotcheck"
    )
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = p.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise PermissionError("private history directory required")
    return p


def seal(value):
    p = folder() / ".receipt-key"
    if not p.exists():
        fd, tmp = tempfile.mkstemp(dir=p.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, p)
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp)
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        s = os.fstat(f.fileno())
        if (
            s.st_uid != os.getuid()
            or s.st_mode & 0o077
            or not stat.S_ISREG(s.st_mode)
            or s.st_size != 32
        ):
            raise PermissionError("invalid receipt key")
        return hmac.digest(f.read(), encoded(value), "sha256").hex()


def write(record):
    directory = folder()
    fd, temp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(encoded(record) + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, directory / (record["id"] + ".json"))
        d = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        Path(temp).unlink(missing_ok=True)


class Run:
    def __init__(self, service, target, operation="hot-check"):
        files = (
            sorted(HERE.glob("*.py"))
            + sorted((HERE.parents[1] / "api").glob("*/openapi.json"))
            + [HERE.parents[1] / "api/standard.json"]
        )
        self.record = dict(
            id=uuid.uuid4().hex,
            service=service,
            operation=operation,
            started=now(),
            targetHash=fingerprint(target),
            behaviorHash=fingerprint(
                [
                    (
                        str(p.relative_to(HERE.parents[1])),
                        hashlib.sha256(p.read_bytes()).hexdigest(),
                    )
                    for p in files
                    if p.is_file()
                ]
            ),
            state="incomplete",
            reusable=False,
        )
        write(self.record)

    def finish(self, result):
        r = self.record
        passed = result.get("passed") is True and result.get("cleanup") == "verified"
        r.update(
            finished=now(), state="passed" if passed else "failed", result=dict(result)
        )
        if passed:
            r["hmac"] = seal(r)
        write(r)
        result["runId"] = r["id"]


def load(path):
    d = json.loads(path.read_bytes())
    tag = d.pop("hmac", "")
    ok = bool(tag and d["id"] == path.stem and hmac.compare_digest(tag, seal(d)))
    if d.get("state") == "passed" and not ok:
        raise ValueError("untrusted record")
    return dict(d, authenticated=ok)


def main(argv):
    p = argparse.ArgumentParser(prog="storagectl history")
    p.add_argument("--id")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--service")
    a = p.parse_args(argv)
    if a.id and not re.fullmatch("[0-9a-f]{32}", a.id):
        p.error("invalid run id")
    if not 1 <= a.limit <= 500:
        p.error("limit 1..500")
    try:
        if a.id:
            out = load(folder() / (a.id + ".json"))
        else:
            out = []
            for path in sorted(
                folder().glob("*.json"),
                key=lambda p: p.stat().st_mtime_ns,
                reverse=True,
            ):
                d = load(path)
                if a.service and d["service"] != a.service:
                    continue
                out.append({k: v for k, v in d.items() if k != "result"})
                if len(out) >= a.limit:
                    break
        print(json.dumps(out))
        return 0
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps(dict(error="history_unavailable_or_invalid")))
        return 1

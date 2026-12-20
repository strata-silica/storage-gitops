"""Offline evidence checks. No live service status or target equivalence implied."""

import argparse
import json
import re
from pathlib import Path

import check_history

SERVICES = ("bucket", "artifact", "cephfs", "rclone")
STEPS = "preflight create read update read_updated delete verify_absent".split()


def require(condition):
    if not condition:
        raise ValueError("incomplete evidence")


def receipt(service, run_id):
    require(re.fullmatch("[0-9a-f]{32}", run_id))
    record = check_history.load(check_history.folder() / (run_id + ".json"))
    result = record["result"]
    require(record["authenticated"] and record["state"] == "passed")
    require(record["operation"] == "hot-check")
    require(record["service"] == result["service"] == service)
    require(result["passed"] is True and result["stage"] == "complete")
    require(result["cleanup"] == "verified" and result["steps"] == STEPS)
    if service == "bucket":
        reads = result["roundtrips"]
        require([row["bytes"] for row in reads] == [262144, 524291])
        for row in reads:
            require(re.fullmatch("[0-9a-f]{64}", row["sha256"]))
        require(reads[0]["sha256"] != reads[1]["sha256"])


def csi(report):
    require(report["kind"] == "CSIIntegrationAcceptance")
    require(report["outcome"] == "passed")
    require(report["cleanup"] == "namespace, PVCs and Delete PVs removed")
    replacement = report["osdReplacement"]
    ids = [replacement["beforeUID"], replacement["afterUID"]]
    for mode in ("rbd", "cephfs"):
        profile = report["profiles"][mode]
        require(profile["outcome"] == "passed")
        require(profile["snapshotRestore"] == "original-sha256-after-source-modified")
        require(profile["expandedCapacity"] == "128Mi")
        require(profile["afterOSDReplacement"] == "sha256-matched")
        require(re.fullmatch("[0-9a-f]{64}", profile["markerSHA256"]))
        for key in (
            "sourcePVCUID",
            "writerUID",
            "readerUID",
            "snapshotUID",
            "restorePVCUID",
            "restoreReadPodUID",
        ):
            ids.append(profile[key])
    require(all(isinstance(uid, str) and uid.strip() for uid in ids))
    require(len(set(ids)) == len(ids))


def http_schema(schema):
    route = schema["paths"]["/transfer/{capability}"]
    upload, download = route["put"], route["get"]
    require(
        upload["operationId"] == "uploadFile"
        and upload["requestBody"]["required"] is True
    )
    require(download["operationId"] == "downloadFile")
    for method in (upload, download):
        require({"200", "403"} <= method["responses"].keys())
    for body in (upload["requestBody"], download["responses"]["200"]):
        binary = body["content"]["application/octet-stream"]["schema"]
        require(binary["type"] == "string" and binary["format"] == "binary")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in SERVICES:
        parser.add_argument("--" + name, metavar="RUN_ID")
    parser.add_argument("--csi", type=Path)
    args = parser.parse_args(argv)
    schema = Path(__file__).resolve().parents[2] / "api/rclone/openapi.json"
    checks = {s: lambda s=s: receipt(s, getattr(args, s)) for s in SERVICES}
    checks["csiLab"] = lambda: (
        csi(json.loads(args.csi.read_bytes())) if args.csi else require(False)
    )
    checks["httpSchemaOnly"] = lambda: http_schema(json.loads(schema.read_bytes()))
    results = {}
    for name, check in checks.items():
        try:
            check()
            results[name] = "verified"
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
        ):
            results[name] = "missing_or_invalid"
    print(json.dumps({"offline": results, "liveHTTP": "not_checked"}))
    return int("missing_or_invalid" in results.values())


if __name__ == "__main__":
    raise SystemExit(main())

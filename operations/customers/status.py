"""Report current readiness without invoking installation or opening any writer."""

import datetime
import json
import sys
import subprocess
import yaml

from reconcile_plan import ROOT, plan

sys.path.insert(0, str(ROOT / "operations/releases"))
from ssa_executor import Executor, READY_KINDS
from observe_runtime import mcp_health


def inspect(row):
    release = row["release"]
    if row["workflow"] == "ceph-static-release.yml":
        result = subprocess.check_output(
            [
                sys.executable,
                "operations/releases/ceph_health.py",
                "--observe",
                "--release",
                release,
            ]
        )
        return json.loads(result)["health"]["status"]
    contract = yaml.safe_load(
        (ROOT / json.loads(row["inputs"])["contract"]).read_text()
    )["spec"]
    objects = yaml.safe_load_all(
        (ROOT / contract["source"]["path"] / "resources.yaml").read_text()
    )
    results = []
    for obj in objects:
        if not obj:
            continue
        if obj["kind"] in READY_KINDS:
            results.append("healthy" if Executor().healthy(obj)[0] else "degraded")
        elif obj["kind"] == "MCPServer":
            live = subprocess.check_output(
                [
                    "kubectl",
                    "get",
                    "mcpservers.toolhive.stacklok.dev",
                    obj["metadata"]["name"],
                    "-n",
                    contract["target"]["namespace"],
                    "-o",
                    "json",
                ]
            )
            results.append(mcp_health(obj, json.loads(live))["status"])
    if "degraded" in results:
        return "degraded"
    return "healthy" if results and set(results) == {"healthy"} else "unknown"


if __name__ == "__main__":
    rows = plan(json.loads((ROOT / "customers/reconcile.json").read_text()), "re8ch")[
        "include"
    ]
    states = {}
    for row in rows:
        if (sys.argv[1] == "ceph-runtime") != (
            row["workflow"] == "ceph-static-release.yml"
        ):
            continue
        try:
            states[row["release"]] = inspect(row)
        except Exception:
            states[row["release"]] = "unknown"
    report = dict(
        customer="re8ch",
        observedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        readiness=states,
    )
    (ROOT / "status.json").write_text(json.dumps(report))
    print(json.dumps(report))
    sys.exit(set(states.values()) != {"healthy"})

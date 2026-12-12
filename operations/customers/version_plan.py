"""Select newly rendered bundles only for changed, invited customer sources."""

import json
import subprocess
import sys

import yaml

from reconcile_plan import ROOT, plan


def versioned(matrix, previous, changed):
    for row in matrix["include"]:
        inputs = json.loads(row["inputs"])
        if "contract" in inputs:
            contract = inputs["contract"]
            source = yaml.safe_load((ROOT / contract).read_text())["spec"]["source"][
                "path"
            ]
            if changed(previous, contract, source):
                inputs["mode"] = "publish"
                row["inputs"] = json.dumps(inputs, separators=(",", ":"))
    return matrix


def differs(previous, contract, source):
    result = subprocess.run(
        ["git", "diff", "--quiet", previous, "HEAD", "--", contract, source]
    )
    if result.returncode not in (0, 1):
        raise ValueError("release comparison unavailable")
    return result.returncode == 1


if __name__ == "__main__":
    data = json.loads((ROOT / "customers/version.json").read_text())
    if data["version"] != sys.argv[2]:
        raise ValueError("tag does not match reviewed version")
    previous = data["previousRevision"]
    subprocess.run(["git", "merge-base", "--is-ancestor", previous, "HEAD"], check=True)
    matrix = plan(
        json.loads((ROOT / "customers/reconcile.json").read_text()), sys.argv[1]
    )
    print(json.dumps(versioned(matrix, previous, differs), separators=(",", ":")))

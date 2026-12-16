"""Initialize the existing RE8CH admission environments from protected operator inputs."""
import argparse
import json
import os
import subprocess

import runtime_probe

REPO = "strata-silica/storage-gitops"
ENVIRONMENTS = ("release-executor-ceph-infra", "release-executor-data-storage",
                "release-reconciler-data-storage")
TARGETS = "STORAGE_PROBE_TARGETS"
AUTH = "STORAGE_PROBE_AUTH"


def gh(*args, data=None):
    env = {key: value for key, value in os.environ.items()
           if key not in (TARGETS, AUTH, "GH_DEBUG")}
    env["GH_HOST"] = "github.com"
    result = subprocess.run(["gh", *args], input=data, text=True, capture_output=True,
                            timeout=60, env=env)
    if result.returncode:
        raise SystemExit("GitHub operation failed. Inspect binding names before retrying.")
    return result.stdout.strip()


def names(environment, kind):
    path = f"repos/{REPO}/environments/{environment}/{kind}?per_page=100"
    return gh("api", "--paginate", path, "--jq", f".{kind}[].name").splitlines()


def checkout_revision():
    root = runtime_probe.LOCK.parents[2]
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=root):
        raise SystemExit("Use a clean reviewed checkout")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def initialize(apply):
    try:
        targets = json.loads(os.environ.get(TARGETS, "{}"))
    except ValueError:
        raise SystemExit("Invalid probe target configuration") from None
    if not isinstance(targets, dict) or not targets or len(os.environ.get(AUTH, "")) < 32:
        raise SystemExit("Protected probe targets and authorization are required")
    if any(not isinstance(url, str) for url in targets.values()) or len(set(targets.values())) != len(targets):
        raise SystemExit("Each target requires its own origin")
    revision = gh("api", f"repos/{REPO}/commits/main", "--jq", ".sha")
    if not revision or revision != checkout_revision():
        raise SystemExit("Run against the reviewed main revision")
    os.environ["GITHUB_SHA"] = revision
    if runtime_probe.main() != 0:
        raise SystemExit("Probe admission failed. No bindings created.")
    if not apply:
        return
    if gh("api", f"repos/{REPO}/commits/main", "--jq", ".sha") != revision:
        raise SystemExit("Main changed during the probe. Verify the new revision.")
    for environment in ENVIRONMENTS:
        if AUTH in names(environment, "secrets") or TARGETS in names(environment, "variables"):
            raise SystemExit(f"{environment} already has a binding. Review it before provisioning.")
    # Write the admission environment last. Never activate a target without auth.
    for environment in ENVIRONMENTS:
        gh("secret", "set", AUTH, "--repo", REPO, "--env", environment, data=os.environ[AUTH])
        gh("api", "--method", "POST", f"repos/{REPO}/environments/{environment}/variables",
           "--input", "-", data=json.dumps({"name": TARGETS, "value": json.dumps(targets)}))
        if AUTH not in names(environment, "secrets") or TARGETS not in names(environment, "variables"):
            raise SystemExit(f"Incomplete binding in {environment}. Stop before dispatch.")
        print(f"Verified binding names in {environment}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Initialize empty protected environments")
    initialize(parser.parse_args().apply)

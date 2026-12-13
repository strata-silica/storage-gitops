"""Copy complete OCI indexes by digest, then sign and verify each exact destination."""

import concurrent.futures
import json
from pathlib import Path
import os
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "interfaces"))
from image_gate import inventory, ORIGIN, SIGNER, classify

identity = [
    "--certificate-identity",
    SIGNER,
    "--certificate-oidc-issuer",
    "https://token.actions.githubusercontent.com",
]


def run(*args):
    return subprocess.run(
        args, capture_output=True, check=True, text=True, timeout=900
    ).stdout.strip()


def publish(pair):
    name, digest = pair
    source = name.split(":")[0] + "@" + digest
    target = ORIGIN + "@" + digest
    step = "copy"
    try:
        tag = ORIGIN + ":sha256-" + digest.split(":")[1]
        # A separately authorized publisher can stage a private source by digest.
        # Never accept a tag alone or skip verification of staged content.
        try:
            present = run("crane", "digest", tag) == digest
        except subprocess.CalledProcessError:
            present = False
        if not present:
            run("crane", "copy", source, tag)
        step = "integrity"
        if run("crane", "digest", tag) != digest:
            raise ValueError()
        step = "sign"
        run("cosign", "sign", "--yes", target)
        kind = "https://strata-silica.github.io/storage-gitops/runtime-image/v1"
        step = "attest"
        run(
            "cosign",
            "attest",
            "--yes",
            "--predicate",
            "operations/images/lock.json",
            "--type",
            kind,
            target,
        )
        run("cosign", "verify-attestation", *identity, "--type", kind, target)
        step = "verify"
        run("cosign", "verify", *identity, target)
        return {"digest": digest, "status": "verified"}
    except subprocess.CalledProcessError as e:
        return {"digest": digest, "status": step, "category": classify(e.stderr)}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {"digest": digest, "status": step, "category": "unconfirmed"}


if __name__ == "__main__":
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        results = list(pool.map(publish, inventory().items()))
    report = dict(revision=os.environ["GITHUB_SHA"], images=results)
    Path("publication.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))
    sys.exit(any(r["status"] != "verified" for r in results))

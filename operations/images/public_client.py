"""Check the customer path without a GitHub account or a pre-existing installation."""

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

REPO = "strata-silica/storage-gitops"
REGISTRY = "ghcr.io/" + REPO
VERSION = r"v[0-9]+\.[0-9]+\.[0-9]+"
ASSETS = ("strata-storage.json", "strata-storage.tar.gz", "scalar.js")


def download(url, path):
    subprocess.run(
        [
            "curl",
            "-q",
            "-fsSL",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--max-time",
            "180",
            "--retry",
            "2",
            "-o",
            str(path),
            url,
        ],
        check=True,
    )


def cli(prefix):
    return prefix / "bin/storagectl"


def version(prefix):
    return subprocess.check_output([cli(prefix), "--version"], text=True).strip()


def stage(root, tag):
    if not re.fullmatch(VERSION, tag):
        raise ValueError("invalid release")
    folder = Path(tempfile.mkdtemp(dir=root))
    for name in ASSETS:
        download(
            f"https://github.com/{REPO}/releases/download/{tag}/{name}", folder / name
        )
    meta = json.loads((folder / ASSETS[0]).read_bytes())
    archive = folder / ASSETS[1]
    if "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest() != meta[
        "digest"
    ] or not re.fullmatch("[a-f0-9]{40}", meta["revision"]):
        raise ValueError("invalid release digest")
    source = folder / "source.tar.gz"
    download(f"https://codeload.github.com/{REPO}/tar.gz/refs/tags/{tag}", source)
    with tarfile.open(source) as tree, tarfile.open(archive) as product:
        for item in product:
            if (
                not item.isfile()
                or not item.name.startswith("strata-storage/")
                or ".." in Path(item.name).parts
            ):
                raise ValueError("invalid archive entry")
            if item.name == "strata-storage/product-source.json":
                continue
            path = item.name.split("/", 1)[1]
            if (
                product.extractfile(item).read()
                != tree.extractfile(f"storage-gitops-{tag[1:]}/{path}").read()
            ):
                raise ValueError("release differs from source")
        product.extractall(folder, filter="data")
    prefix = folder / "install"
    subprocess.run(
        [
            sys.executable,
            folder / "strata-storage/operations/interfaces/install.py",
            "--prefix",
            prefix,
            "--scalar-bundle",
            folder / "scalar.js",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    if version(prefix) != "storagectl " + tag[1:]:
        raise ValueError("CLI version mismatch")
    print("Source, package, Scalar and CLI verified", tag, flush=True)
    return prefix, meta["revision"]


def pull(ref):
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(
            [
                "crane",
                "pull",
                "--format=oci",
                "--platform=linux/amd64",
                ref,
                tmp + "/image",
            ],
            capture_output=True,
            timeout=900,
        )
        if result.returncode:
            return (
                "login_required"
                if any(
                    m in result.stderr.lower()
                    for m in (b"unauthorized", b"denied", b"forbidden", b"401", b"403")
                )
                else "download_failed"
            )
        if not (Path(tmp) / "image/index.json").is_file():
            return "incomplete"
        return "ok"


def switch(active, prefix):
    link = active.with_suffix(".next")
    link.symlink_to(prefix, target_is_directory=True)
    os.replace(link, active)


def check(root, tag, previous, expected):
    active = root / "current"
    old, _ = stage(root, previous)
    switch(active, old)
    original = version(active)
    candidate, revision = stage(root, tag)
    if expected and expected != revision:
        raise ValueError("unexpected source revision")
    refs = subprocess.check_output(
        [cli(candidate), "images", "list", "--phase", "recovery"], text=True
    ).splitlines()
    lock = json.loads((candidate.parent / "strata-storage/operations/images/lock.json").read_bytes())
    expected_refs = [key.split(":")[0] + "@" + value for key, value in lock.items()]
    if not refs or sorted(refs) != sorted(expected_refs):
        raise ValueError("incomplete runtime inventory")
    installer = REGISTRY + "-installer:sha-" + revision
    target = candidate.parent / "oci"
    target.mkdir()
    subprocess.run(
        ["flux", "pull", "artifact", "oci://" + installer, "--output", target],
        check=True, timeout=180,
    )
    for name in ASSETS:
        if (target / name).read_bytes() != (candidate.parent / name).read_bytes():
            raise ValueError("installer differs from release")
    items = refs
    with concurrent.futures.ThreadPoolExecutor(3) as workers:
        results = dict(zip(items, workers.map(pull, items)))
    passed = set(results.values()) == {"ok"}
    if passed:
        switch(active, candidate)
    if not passed and (
        active.resolve() != old.resolve() or version(active) != original
    ):
        raise RuntimeError("previous version lost")
    print(
        json.dumps(
            dict(version=tag, active=version(active), downloads=results, passed=passed)
        ),
        flush=True,
    )
    return passed


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--version", required=True)
    p.add_argument("--previous", default="v1.3.1")
    p.add_argument("--revision")
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        path = os.environ["PATH"]
        os.environ.clear()
        os.environ.update(PATH=path, HOME=d, DOCKER_CONFIG=d, GH_CONFIG_DIR=d)
        os.chdir(d)
        sys.exit(not check(root, a.version, a.previous, a.revision))

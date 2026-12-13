"""Run bounded production CRUD checks using caller authority."""

import argparse
import datetime
import json
import os
import re
import subprocess
import uuid


def require(ok, message="unexpected_result"):
    if not ok:
        raise RuntimeError(message)


def exercise(adapter, name):
    steps = []
    result = dict(object=name, steps=steps, passed=False, cleanup="not_needed")

    def step(key, fn):
        result["stage"] = key
        value = fn()
        steps.append(key)
        return value

    try:
        step("preflight", lambda: require(adapter.absent(), "already_exists"))
        result["cleanup"] = "unknown"
        step("create", adapter.create)
        result["cleanup"] = "pending"
        try:
            step("read", lambda: require(adapter.read() == 1))
            step("update", adapter.update)
            step("read_updated", lambda: require(adapter.read() == 2))
        finally:
            failed = result["stage"]
            step("delete", adapter.delete)
            step("verify_absent", lambda: require(adapter.absent(), "still_present"))
            result["cleanup"] = "verified"
            result["stage"] = failed
        result.update(passed=True, stage="complete")
    except Exception as e:
        result["error"] = type(e).__name__
        if isinstance(e, subprocess.CalledProcessError):
            result["exitCode"] = e.returncode
    return result


class Native:
    def __init__(self, args, name):
        self.name = name
        self.base = ["kubectl", "--context", args.context]

    def run(self, *cmd, data=None):
        return subprocess.run(
            self.base + list(cmd),
            input=data,
            capture_output=True,
            timeout=60,
            check=True,
        ).stdout


class RBD(Native):
    def __init__(self, args, name):
        super().__init__(args, name)
        self.pool = args.pool
        self.image = args.pool + "/" + name
        self.base += [
            "-n",
            "rook-ceph",
            "exec",
            "deployment/rook-ceph-tools",
            "--",
            "timeout",
            "45",
            "rbd",
        ]

    def absent(self):
        return self.name not in json.loads(
            self.run("ls", "-p", self.pool, "--format", "json")
        )

    def create(self):
        self.run("create", self.image, "--size", "4M")

    def read(self):
        d = json.loads(self.run("info", self.image, "--format", "json"))
        require(d["name"] == self.name)
        return d["size"] / (4 * 1024 * 1024)

    def update(self):
        self.run("resize", self.image, "--size", "8M")

    def delete(self):
        self.run("rm", self.image)


class Files(Native):
    def __init__(self, args, name):
        super().__init__(args, name)
        self.remote = args.remote + ":"
        self.obj = self.remote + name
        self.base += [
            "-n",
            os.getenv("STORAGE_RCLONE_NAMESPACE", "storage-rclone"),
            "exec",
            "-i",
            ("deployment/" + os.getenv("STORAGE_RCLONE_DEPLOYMENT", "rclone")),
            "-c",
            "rclone",
            "--",
            "rclone",
            "--config",
            "/etc/rclone/rclone.conf",
            "--retries=1",
        ]

    def absent(self):
        require(self.remote in self.run("listremotes").decode().splitlines())
        return not self.run("lsf", self.remote, "--include", "/" + self.name).strip()

    def write(self, value):
        self.run("rcat", self.obj, data=(self.name + str(value)).encode())

    def create(self):
        self.write(1)

    def read(self):
        return [(self.name + str(i)).encode() for i in range(3)].index(
            self.run("cat", self.obj)
        )

    def update(self):
        self.write(2)

    def delete(self):
        self.run("deletefile", self.obj)


class Bucket(Files):
    """Use an existing S3 bucket or a configured bucket alias, never create a bucket."""

    def __init__(self, args, name):
        super().__init__(args, name)
        self.base.extend(["--s3-no-check-bucket", "--s3-no-head=false"])
        root = self.remote
        if args.bucket:
            root += args.bucket
        details = json.loads(self.run("backend", "features", root))
        remotes = {
            r[0].rstrip(":"): r[1]
            for r in (
                line.split()
                for line in self.run("listremotes", "--long").decode().splitlines()
            )
            if len(r) == 2
        }
        backend = details["Name"].split("{")[0]
        require(
            remotes.get(backend) == "s3" and details["Root"].strip("/"),
            "bucket_required",
        )
        if args.bucket:
            require(details["Root"].strip("/") == args.bucket, "unexpected_bucket")
        self.root = root.rstrip("/")
        self.obj = self.root + ("" if self.root.endswith(":") else "/") + name + ".bin"
        self.mirror = "cephfs:" + name + ".restore"
        self.payloads = [b"", os.urandom(262144), os.urandom(524291)]
        self.receipts = []

    def missing(self, path):
        # S3 stat can return a virtual directory for a missing key.
        parent = self.root if path == self.obj else "cephfs:"
        key = self.name + (".bin" if path == self.obj else ".restore")
        return not self.run(
            "lsf", parent, "--include", "/" + key, "--max-depth", "1"
        ).strip()

    def absent(self):
        return self.missing(self.obj) and self.missing(self.mirror)

    def create(self):
        self.run("rcat", self.obj, "--immutable", data=self.payloads[1])

    def update(self):
        self.run("rcat", self.obj, data=self.payloads[2])

    def read(self):
        import hashlib

        data = self.run("cat", self.obj)
        version = self.payloads.index(data)
        require(self.missing(self.mirror))
        self.run("copyto", self.obj, self.mirror, "--immutable", "--no-traverse")
        try:
            require(self.run("cat", self.mirror) == data)
            self.receipts.append(
                {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            )
        finally:
            self.run("deletefile", self.mirror)
        return version

    def delete(self):
        self.run("deletefile", self.obj)


class Harbor:
    def __init__(self, args, name):
        import console

        self.bridge = console.Bridge(args)
        self.name = name
        self.project = args.project_id
        self.path = "/api/v2.0/labels"

    def api(self, method, url, body=None):
        return self.bridge.native(
            "harbor",
            url,
            method,
            json.dumps(body).encode() if body else None,
            {"Content-Type": "application/json"},
        )

    def absent(self):
        if hasattr(self, "url"):
            return self.api("GET", self.url)[0] == 404
        status, _, raw = self.api(
            "GET",
            self.path
            + "?scope=p&project_id="
            + str(self.project)
            + "&name="
            + self.name,
        )
        require(status == 200)
        return not json.loads(raw)

    def body(self, i):
        return dict(
            name=self.name,
            description=str(i),
            scope="p",
            project_id=self.project,
            color="#336699",
        )

    def create(self):
        status, headers, _ = self.api("POST", self.path, self.body(1))
        require(status == 201)
        label = (
            next(v for k, v in headers.items() if k.lower() == "location")
            .rstrip("/")
            .split("/")[-1]
        )
        require(label.isdigit())
        self.url = self.path + "/" + label

    def read(self):
        status, _, raw = self.api("GET", self.url)
        require(status == 200)
        obj = json.loads(raw)
        require(obj["name"] == self.name and obj["project_id"] == self.project)
        return int(obj["description"])

    def update(self):
        require(self.api("PUT", self.url, self.body(2))[0] in (200, 204))

    def delete(self):
        self.read()
        require(self.api("DELETE", self.url)[0] in (200, 204))


class Artifact(Harbor):
    def __init__(self, args, name):
        super().__init__(args, name)
        self.credential = dict(
            registry=args.harbor_url,
            project=args.project,
            username=os.environ["HARBOR_ROBOT_USER"],
            password=os.environ["HARBOR_ROBOT_PASSWORD"],
        )
        self.path = (
            "/api/v2.0/projects/"
            + args.project
            + "/repositories/storage-interface-smoke/artifacts/"
        )
        self.digests = []

    def absent(self):
        return all(
            self.api("GET", self.path + ref)[0] == 404
            for ref in [self.name, *self.digests]
        )

    def push(self, version):
        from verify_harbor import verify

        proof = verify(
            self.credential, self.name, probe_revision=self.name + "-" + str(version)
        )
        digest = proof["manifestDigest"]
        require(
            re.fullmatch("sha256:[0-9a-f]{64}", digest) and digest not in self.digests
        )
        self.digests.append(digest)

    def create(self):
        self.push(1)

    def update(self):
        self.push(2)

    def read(self):
        status, _, raw = self.api("GET", self.path + self.name)
        require(status == 200)
        return self.digests.index(json.loads(raw)["digest"]) + 1

    def delete(self):
        for digest in reversed(self.digests):
            status, _, raw = self.api("GET", self.path + digest)
            require(status == 200)
            artifact = json.loads(raw)
            require(
                artifact["digest"] == digest
                and all(t["name"] == self.name for t in artifact.get("tags") or [])
            )
            require(self.api("DELETE", self.path + digest)[0] == 200)


class RGW:
    def __init__(self, args, name):
        import boto3
        from botocore.config import Config

        self.name = name
        self.client = boto3.client(
            "s3",
            endpoint_url=args.s3_url,
            region_name=args.region,
            config=Config(
                s3={"addressing_style": "path"},
                retries={"total_max_attempts": 1},
                connect_timeout=8,
                read_timeout=35,
            ),
        )

    def absent(self):
        try:
            self.client.head_bucket(Bucket=self.name)
        except self.client.exceptions.ClientError as e:
            if e.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return True
            raise
        return False

    def create(self):
        self.client.create_bucket(Bucket=self.name)
        try:
            self.write(1)
        except Exception:
            self.client.delete_bucket(Bucket=self.name)
            raise

    def write(self, i):
        self.client.put_object(Bucket=self.name, Key="proof", Body=str(i).encode())

    def read(self):
        return int(self.client.get_object(Bucket=self.name, Key="proof")["Body"].read())

    def update(self):
        self.write(2)

    def delete(self):
        self.client.delete_object(Bucket=self.name, Key="proof")
        require(self.client.list_objects_v2(Bucket=self.name)["KeyCount"] == 0)
        self.client.delete_bucket(Bucket=self.name)


SERVICES = {
    "bucket": Bucket,
    "artifact": Artifact,
    "rbd": RBD,
    "cephfs": Files,
    "rclone": Files,
    "rgw": RGW,
    "harbor": Harbor,
}


def main(argv):
    p = argparse.ArgumentParser(prog="storagectl doctor")
    p.add_argument(
        "--hot-check",
        required=True,
        action="store_true",
        help="Write and delete only generated probe objects on the selected live service",
    )
    p.add_argument("--service", choices=[*SERVICES, "ram", "vram"], required=True)
    p.add_argument("--context")
    p.add_argument("--pool")
    p.add_argument("--remote")
    p.add_argument(
        "--bucket", help="Existing S3 bucket, omit for a configured bucket alias"
    )
    p.add_argument("--gpu-index", type=int, default=0)
    p.add_argument("--s3-url")
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--harbor-url")
    p.add_argument("--project")
    p.add_argument("--project-id", type=int)
    p.add_argument("--ca-file")
    p.set_defaults(
        allow_http=False,
        harbor_user_env="HARBOR_ROBOT_USER",
        harbor_password_env="HARBOR_ROBOT_PASSWORD",
    )
    a = p.parse_args(argv)
    if a.service == "cephfs":
        a.remote = "cephfs"
    if a.service in ("cephfs", "rbd", "rclone", "bucket"):
        if not a.context or not re.fullmatch(
            "[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,100}",
            (a.pool if a.service == "rbd" else a.remote) or "",
        ):
            p.error("explicit context and configured pool or remote required")
    if a.bucket is not None and (
        a.service != "bucket"
        or not re.fullmatch("[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", a.bucket)
        or ".." in a.bucket
    ):
        p.error("invalid S3 bucket")
    if a.service == "rgw" and not (a.s3_url or "").startswith("https://"):
        p.error("supply --s3-url https://...")
    if a.service == "artifact" and (
        not re.fullmatch(r"https://[a-zA-Z0-9.-]+(:[0-9]+)?", a.harbor_url or "")
        or not re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", a.project or "")
    ):
        p.error("supply --harbor-url and --project")
    if a.service == "harbor" and (
        not (a.harbor_url or "").startswith("https://")
        or not a.project_id
        or a.project_id < 1
    ):
        p.error("supply --harbor-url https://... and --project-id")
    from check_history import Run

    run = Run(a.service, vars(a))
    name = "strata-hot-" + uuid.uuid4().hex
    try:
        if a.service in ("ram", "vram"):
            import buffers

            store = buffers.Store(
                "ram" if a.service == "ram" else f"opencl:{a.gpu_index}"
            )
            try:
                result = exercise(buffers.Probe(store, name), name)
                result.update(device=store.device, bytes=buffers.CHUNK)
                if store.gpu:
                    result.update(unifiedMemory=store.gpu.unified)
            finally:
                store.close()
        else:
            adapter = SERVICES[a.service](a, name)
            result = exercise(adapter, name)
            if a.service == "bucket":
                result.update(roundtrips=adapter.receipts)
    except Exception as e:
        result = dict(passed=False, stage="configure", error=type(e).__name__)
    result.update(
        service=a.service,
        finishedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    run.finish(result)
    print(json.dumps(result))
    return int(not result["passed"])

"""Run bounded production CRUD checks using caller authority."""

import argparse
import datetime
import json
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
            "cloud-disk",
            "exec",
            "-i",
            "deployment/cloud-disk",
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


SERVICES = {"rbd": RBD, "cephfs": Files, "rclone": Files, "rgw": RGW, "harbor": Harbor}


def main(argv):
    p = argparse.ArgumentParser(prog="storagectl doctor")
    p.add_argument(
        "--hot-check",
        required=True,
        action="store_true",
        help="Write and delete only generated probe objects on the selected live service",
    )
    p.add_argument("--service", choices=SERVICES, required=True)
    p.add_argument("--context")
    p.add_argument("--pool")
    p.add_argument("--remote")
    p.add_argument("--s3-url")
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--harbor-url")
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
    if a.service in ("cephfs", "rbd", "rclone"):
        if not a.context or not re.fullmatch(
            "[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,100}",
            (a.pool if a.service == "rbd" else a.remote) or "",
        ):
            p.error("explicit context and configured pool or remote required")
    if a.service == "rgw" and not (a.s3_url or "").startswith("https://"):
        p.error("supply --s3-url https://...")
    if a.service == "harbor" and (
        not (a.harbor_url or "").startswith("https://")
        or not a.project_id
        or a.project_id < 1
    ):
        p.error("supply --harbor-url https://... and --project-id")
    name = "strata-hot-" + uuid.uuid4().hex
    try:
        result = exercise(SERVICES[a.service](a, name), name)
    except Exception as e:
        result = dict(passed=False, stage="configure", error=type(e).__name__)
    result.update(
        service=a.service,
        finishedAt=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    )
    print(json.dumps(result))
    return int(not result["passed"])

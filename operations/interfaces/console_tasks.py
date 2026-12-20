"""Operator-local receipts for the existing storage resource executor."""

import fcntl
import hashlib
import json
import re
import threading

import agent_policy
import resources
import workflow

OPERATIONS = {resources.operation_id(op): op for op in resources.OPS}


def review_migration(request):
    # This operator-only task never writes a device, even with a receipt.
    import sys
    directory = str(agent_policy.ROOT / "scripts")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    from storage_migration import migration
    return migration(request)


OPERATIONS["storage_migration_review"] = "migration review"


class TaskStore:
    def __init__(self, bridge, directory, slots, prices=None):
        self.prices = prices
        self.bridge = bridge
        self.directory = directory
        self.slots = slots

    def status(self, task_id):
        if not re.fullmatch("[0-9a-f]{64}", task_id):
            raise ValueError("invalid task id")
        path = self.directory / (bytes.fromhex(task_id).hex() + ".json")
        if not path.exists():
            return 404, {"error": "unknown task"}
        record = json.loads(path.read_text())
        if record["state"] in ("pending", "running"):
            # A dead worker releases its lock. Its native mutation may still have run.
            with path.with_suffix(".lock").open("a") as owner:
                try:
                    fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    record = json.loads(path.read_text())
                    if record["state"] in ("pending", "running"):
                        record["state"] = "unknown"
                        workflow.save(path, record)
        record.pop("requestSHA256")
        return 200, record

    def submit(self, operation_id, parameters, key):
        if (
            not re.fullmatch("[A-Za-z0-9._-]{8,128}", key)
            or not isinstance(operation_id, str)
            or not isinstance(parameters, dict)
            or operation_id not in OPERATIONS
        ):
            raise ValueError("invalid task key or operation")
        op = OPERATIONS[operation_id]
        if op != "migration review":
            resources.validate(op, parameters)
        task_id = hashlib.sha256(key.encode()).hexdigest()
        body = json.dumps(
            [operation_id, parameters], sort_keys=True, separators=(",", ":")
        )
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        path = self.directory / (task_id + ".json")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (self.directory / "submit.lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            if path.exists():
                if json.loads(path.read_text())["requestSHA256"] != fingerprint:
                    return 409, {"error": "key already used for a different task"}
                return self.status(task_id)
            if not self.slots.acquire(blocking=False):
                return 429, {"error": "operator concurrency limit reached"}
            owner = None
            try:
                owner = path.with_suffix(".lock").open("a")
                fcntl.flock(owner, fcntl.LOCK_EX)
                receipt = {
                    "quote": agent_policy.quote(operation_id, self.prices),
                    "id": task_id,
                    "operationId": operation_id,
                    "state": "pending",
                    "statusURL": "/v1/tasks/" + task_id,
                }
                record = dict(receipt, requestSHA256=fingerprint)
                workflow.save(path, record)
                threading.Thread(
                    target=self._execute,
                    args=(op, dict(parameters), record, path, owner),
                    daemon=True,
                ).start()
                return 202, receipt
            except Exception:
                if owner:
                    owner.close()
                self.slots.release()
                raise

    def _execute(self, op, parameters, record, path, owner):
        try:
            with owner:
                record["state"] = "running"
                workflow.save(path, record)
                try:
                    if op == "migration review":
                        try:
                            plan = review_migration(parameters)
                        except ValueError:
                            result, code = {}, 400
                        else:
                            record["migration"] = plan
                            code = 200
                            result = {"state": "verified" if plan.get("verified") else "preview"}
                    else:
                        code, result = resources.run(self.bridge, op, parameters)
                    if "nativeStatus" in result:
                        record["nativeStatus"] = result["nativeStatus"]
                    if code >= 500 or code == 408:
                        record["state"] = "unknown"
                    elif code >= 400:
                        record["state"] = "failed"
                    else:
                        record["state"] = result["state"]
                except Exception:
                    record["state"] = "unknown"
                workflow.save(path, record)
        finally:
            self.slots.release()

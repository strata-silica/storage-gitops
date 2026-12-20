"""Offline migration planning and receipt review. No execution or source removal."""
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

if __package__:
    from .storage_inventory import inventory
else:
    from storage_inventory import inventory


SCHEMA = json.loads((Path(__file__).resolve().parents[1] / "schemas/storage-migration.schema.json").read_text())


def migration(request: dict) -> dict:
    """Use the same pre-copy inventory for preview and receipt verification."""
    if not Draft202012Validator(SCHEMA).is_valid(request):
        raise ValueError("invalid migration request")
    rows = request["records"]
    inventory(rows)
    index = {row["id"]: row for row in rows}
    source = index.get(request["source"])
    target = index.get(request["target"])
    if not source or source["kind"] not in ("cache", "retained"):
        raise ValueError("expected cache or retained source")
    if not target or target["kind"] != "filesystem":
        raise ValueError("expected filesystem destination")
    if any(source[k] != target[k] for k in ("owner", "costCenter", "recoveryAuthority")):
        raise ValueError("ownership mismatch")

    disks = {}
    for row in rows:
        disks[row["id"]] = ({row["id"]} if row["kind"] == "disk" else
                            set().union(*(disks[p] for p in row["parents"])))
    backing = disks[target["id"]]
    if backing & disks[source["id"]] or any(index[d]["medium"] != "hdd" for d in backing):
        raise ValueError("destination must use independent HDDs")
    if source["availableBytes"] is None or target["availableBytes"] is None:
        raise ValueError("availability required")
    size = source["capacityBytes"] - source["availableBytes"]
    reserve = max(request["reserveBytes"], target["reserveBytes"])
    rate = request["rateBytesPerSecond"]
    if any(type(request[k]) is not int for k in ("reserveBytes", "rateBytesPerSecond")):
        raise ValueError("integer policy required")
    if size <= 0 or target["availableBytes"] - size < reserve:
        raise ValueError("empty source or insufficient headroom")
    minimum = (size + rate - 1) // rate
    plan = dict(source=source["id"], target=target["id"], copyBytes=size,
                reserveBytes=reserve, rateBytesPerSecond=rate, minimumSeconds=minimum,
                projectedAvailableBytes=target["availableBytes"] - size,
                dryRun=request["dryRun"], verified=False)
    if not request["dryRun"]:
        receipt = request["result"]
        if (any(receipt[k] != plan[k] for k in ("source", "target"))
                or any(type(receipt[k]) is not int for k in ("copiedBytes", "availableBytes", "elapsedSeconds"))
                or receipt["copiedBytes"] != size or receipt["elapsedSeconds"] < minimum
                or not reserve <= receipt["availableBytes"] <= plan["projectedAvailableBytes"]
                or receipt["sourceSha256"] != receipt["targetSha256"]):
            raise ValueError("migration receipt mismatch")
        plan["verified"] = True
    return plan


if __name__ == "__main__":
    try:
        print(json.dumps(migration(json.load(sys.stdin))))
    except ValueError:
        sys.exit("invalid inventory, migration policy or receipt")

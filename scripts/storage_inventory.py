"""Validate a private R640 inventory snapshot offline. Never discover or adopt devices."""
import json
import re
import sys

# Ordered records keep every backing reference verifiable in one pass.
BACKING = {
    "disk": set(), "raid": {"disk"}, "partition": {"raid"},
    "lvm": {"partition"}, "root": {"lvm"}, "runtime": {"partition", "lvm"},
    "ceph": {"lvm"}, "filesystem": {"partition", "lvm", "ceph"}, "cube-loop": {"root", "runtime", "ceph", "filesystem"},
    "cache": {"root", "runtime", "ceph", "filesystem", "cube-loop"},
    "database": {"ceph", "lvm"}, "retained": {"root", "runtime", "ceph", "filesystem", "cube-loop"},
}
REFS = {"id", "owner", "costCenter", "monitor", "recoveryAuthority"}
FIELDS = REFS | {"kind", "parents", "capacityBytes", "availableBytes", "reserveBytes"}
REF = re.compile(r"[a-z][a-z0-9-]{0,62}")


def inventory(records):
    if not isinstance(records, list):
        raise ValueError("expected ordered records")
    seen = {}
    totals = {}
    pressure = []
    unknown = []
    headroom = {}
    for index, row in enumerate(records):
        def require(ok):
            if not ok:
                raise ValueError(f"invalid inventory record {index}")

        require(isinstance(row, dict) and isinstance(row.get("kind"), str))
        kind = row["kind"]
        require(kind in BACKING)
        require(set(row) == (FIELDS | {"medium"} if kind == "disk" else FIELDS))
        if kind == "disk":
            require(row["medium"] in ("ssd", "hdd"))
        require(all(isinstance(row[k], str) and REF.fullmatch(row[k]) for k in REFS))
        require(row["id"] not in seen)
        parents = row["parents"]
        require(isinstance(parents, list) and all(isinstance(p, str) for p in parents))
        require(bool(parents) == bool(BACKING[kind]) and len(set(parents)) == len(parents))
        require(all(p in seen and seen[p] in BACKING[kind] for p in parents))
        capacity, available, reserve = (row[k] for k in ("capacityBytes", "availableBytes", "reserveBytes"))
        require(type(capacity) is int and capacity > 0)
        require(type(reserve) is int and 0 <= reserve <= capacity)
        require(available is None or (type(available) is int and 0 <= available <= capacity))
        seen[row["id"]] = kind
        totals[kind] = totals.get(kind, 0) + capacity
        if available is None:
            unknown.append(row["id"])
        else:
            headroom[row["id"]] = available - reserve
            if available < reserve:
                pressure.append(row["id"])
    if set(BACKING) - {"filesystem"} - set(totals):
        raise ValueError("missing inventory layers")
    # Parent and child capacities overlap. Never add rollups across layers.
    return {"capacityByKindBytes": totals, "belowReserve": pressure,
            "unknownAvailability": unknown, "headroomBytes": headroom}


if __name__ == "__main__":
    print(json.dumps(inventory(json.load(sys.stdin))))

"""Offline consistency check for synthetic bucket HOT CHECK observations.

The caller supplies a fresh, independent expectation and ordered observations
from one trusted adapter. Never derive the expectation from history. Run IDs
follow check_history.Run.id and are independent of the random object suffix.
Tenant, source and principal hashes are opaque fixture identifiers. targetHash
uses the history fingerprint convention. No authentication or replay store is
provided here. Historical records cannot establish a current observation.
"""

import re

SIZES = (262144, 524291)
HASH_FIELDS = ("sourceHash", "tenantHash", "targetHash", "ownerHash", "otherHash")


def require(condition):
    if not condition:
        raise ValueError("inconsistent bucket hot-check evidence")


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def verify(expected, events):
    """Return a redacted summary or raise ValueError on incomplete evidence.

    The two expected hashes come from the original create/update buffers.
    Read events use Bucket.receipts fields after mirror comparison. The extra
    denied read must concern the updated object before deletion. Both absence
    observations cover the object and its CephFS restore mirror.
    """
    require(type(expected) is dict and type(events) is list)
    require(set(expected) == {*HASH_FIELDS, "runId", "object", "digests"})
    require(matches(expected["runId"], r"[0-9a-f]{32}"))
    require(matches(expected["object"], r"strata-hot-[0-9a-f]{32}"))
    digests = expected["digests"]
    require(type(digests) is list and len(digests) == 2)
    for value in [expected[key] for key in HASH_FIELDS] + digests:
        require(matches(value, r"[0-9a-f]{64}"))
    owner, other = expected["ownerHash"], expected["otherHash"]
    require(owner != other and digests[0] != digests[1])

    scope = {
        key: expected[key]
        for key in ("runId", "object", "sourceHash", "tenantHash", "targetHash")
    }

    def event(step, principal=owner, **fields):
        return dict(
            scope,
            service="bucket",
            operation="hot-check",
            origin="current",
            principalHash=principal,
            step=step,
            **fields,
        )

    absent = dict(objectState="absent", mirrorState="absent")
    required = [event("preflight", **absent)]
    for index, (write, read) in enumerate(
        (("create", "read"), ("update", "read_updated"))
    ):
        version = dict(bytes=SIZES[index], sha256=digests[index])
        required.extend([event(write, **version), event(read, **version)])
    required.extend(
        [
            event("read_updated", other, outcome="denied"),
            event("delete", outcome="deleted"),
            event("verify_absent", cleanup="verified", **absent),
        ]
    )
    # Closed event shapes exclude contradictory statuses and archived envelopes.
    require(events == required)
    require(all(type(row.get("bytes")) is int for row in events[1:5]))
    return dict(service="bucket", evidence="consistent", cleanup="verified")

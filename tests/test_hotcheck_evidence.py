import hashlib
import unittest
from copy import deepcopy

from operations.hotcheck_evidence import verify


class BucketEvidence(unittest.TestCase):
    def setUp(self):
        scope = dict(
            runId="1" * 32,
            object="strata-hot-" + "2" * 32,
            sourceHash="a" * 64,
            tenantHash="b" * 64,
            targetHash="c" * 64,
        )
        owner, other = "d" * 64, "e" * 64
        payloads = [b"x" * 262144, b"y" * 524291]
        hashes = [hashlib.sha256(data).hexdigest() for data in payloads]
        self.expected = dict(scope, ownerHash=owner, otherHash=other, digests=hashes)
        base = dict(
            scope,
            service="bucket",
            operation="hot-check",
            origin="current",
            principalHash=owner,
        )
        absent = dict(objectState="absent", mirrorState="absent")
        first = dict(bytes=262144, sha256=hashes[0])
        second = dict(bytes=524291, sha256=hashes[1])
        self.events = [
            dict(base, step="preflight", **absent),
            dict(base, step="create", **first),
            dict(base, step="read", **first),
            dict(base, step="update", **second),
            dict(base, step="read_updated", **second),
            dict(base, step="read_updated", outcome="denied", principalHash=other),
            dict(base, step="delete", outcome="deleted"),
            dict(base, step="verify_absent", cleanup="verified", **absent),
        ]

    def reject(self, events):
        with self.assertRaisesRegex(
            ValueError, "^inconsistent bucket hot-check evidence$"
        ):
            verify(self.expected, events)

    def test_consistent_redacted(self):
        self.assertEqual(
            verify(self.expected, self.events),
            dict(service="bucket", evidence="consistent", cleanup="verified"),
        )

    def test_scope_per_step(self):
        for i in range(len(self.events)):
            for key, value in dict(
                runId="3" * 32,
                tenantHash="3" * 64,
                targetHash="3" * 64,
                sourceHash="3" * 64,
                object="strata-hot-" + "3" * 32,
                origin="archived",
                service="rbd",
            ).items():
                with self.subTest(step=i, field=key):
                    rows = deepcopy(self.events)
                    rows[i][key] = value
                    self.reject(rows)
            self.reject(self.events[:i] + self.events[i + 1 :])

    def test_incomplete_or_contradictory(self):
        for index, patch in [
            (1, dict(sha256="f" * 64)),
            (2, dict(bytes=262144.0)),
            (3, dict(sha256="bad")),
            (4, dict(sha256=self.expected["digests"][0])),
            (5, dict(principalHash=self.expected["ownerHash"])),
            (5, dict(outcome="timeout")),
            (5, dict(outcome="allowed")),
            (6, dict(outcome="pending")),
            (7, dict(cleanup="unknown")),
            (7, dict(mirrorState="present")),
            (7, dict(objectState="present")),
        ]:
            with self.subTest(step=index, patch=patch):
                rows = deepcopy(self.events)
                rows[index].update(patch)
                self.reject(rows)
        self.reject(dict(authenticated=True, state="passed", reusable=False))
        self.reject(self.events + self.events[-1:])
        self.reject(self.events[::-1])

    def test_matching_wrong_pair_and_replay(self):
        for key, value in [
            ("sha256", "0" * 64),
            ("runId", "4" * 32),
            ("origin", "archived"),
        ]:
            rows = deepcopy(self.events)
            for row in rows:
                if key in row:
                    row[key] = value
            self.reject(rows)

    def test_invalid_expectations(self):
        for patch in [
            dict(runId="../history"),
            dict(otherHash=self.expected["ownerHash"]),
            dict(digests=["a" * 64] * 2),
            dict(digests=[None, "b" * 64]),
        ]:
            with self.assertRaises(ValueError):
                verify(dict(self.expected, **patch), self.events)

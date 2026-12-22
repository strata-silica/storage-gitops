import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import check_history
import hotcheck
import protocol_evidence as evidence


class ProtocolEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, XDG_STATE_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(temp.name) / "lab.json"
        self.args = ["--csi", str(self.path)]
        for service in evidence.SERVICES:
            run = check_history.Run(service, {})
            adapter = Mock()
            adapter.read.side_effect = [1, 2]
            result = hotcheck.exercise(adapter, "private")
            result["service"] = service
            if service == "bucket":
                result["roundtrips"] = [
                    dict(bytes=262144, sha256="a" * 64),
                    dict(bytes=524291, sha256="b" * 64),
                ]
            run.finish(result)
            self.args.extend(["--" + service, result["runId"]])
        self.lab = dict(
            kind="CSIIntegrationAcceptance",
            outcome="passed",
            cleanup="namespace, PVCs and Delete PVs removed",
            osdReplacement=dict(beforeUID="before", afterUID="after"),
            profiles={},
        )
        for mode in ("rbd", "cephfs"):
            self.lab["profiles"][mode] = dict(
                outcome="passed",
                markerSHA256="c" * 64,
                expandedCapacity="128Mi",
                snapshotRestore="original-sha256-after-source-modified",
                afterOSDReplacement="sha256-matched",
                sourcePVCUID=mode + "1",
                writerUID=mode + "2",
                readerUID=mode + "3",
                snapshotUID=mode + "4",
                restorePVCUID=mode + "5",
                restoreReadPodUID=mode + "6",
            )

    def check(self, code):
        self.path.write_text(json.dumps(self.lab))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(evidence.main(self.args), code)
        self.assertNotIn("private", output.getvalue())
        self.assertNotIn(str(self.path), output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["liveHTTP"], "not_checked")

    def test_native_history_and_schema(self):
        self.check(0)

    def test_wrong_service_and_missing(self):
        self.args[3] = self.args[5]
        self.check(1)
        self.args = []
        self.check(1)

    def test_tamper_and_incomplete_mirror(self):
        path = check_history.folder() / (self.args[3] + ".json")
        record = json.loads(path.read_bytes())
        record["result"]["roundtrips"].pop()
        path.write_text(json.dumps(record))
        self.check(1)
        del record["hmac"]
        record["hmac"] = check_history.seal(record)
        path.write_text(json.dumps(record))
        self.check(1)

    def test_restored_volume_must_be_distinct(self):
        profile = self.lab["profiles"]["rbd"]
        profile["restorePVCUID"] = profile["sourcePVCUID"]
        self.check(1)

    def test_incomplete_cephfs(self):
        del self.lab["profiles"]["cephfs"]["afterOSDReplacement"]
        self.check(1)

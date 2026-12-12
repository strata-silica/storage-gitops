from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import ceph_health


class CephHealthTest(unittest.TestCase):
    cluster = {"status": {"phase": "Ready", "conditions": [{"type": "Ready", "status": "True"}],
                          "ceph": {"health": "HEALTH_WARN", "versions": {"mon": {"v": 1}, "osd": {"v": 1}, "mds": {"v": 1}}}}}
    filesystem = {"status": {"phase": "Ready"}}
    pool = {"status": {"phase": "Ready"}}

    def test_observation_retries_transient_exec_failure(self) -> None:
        failure = subprocess.CalledProcessError(1, ["kubectl"])
        with mock.patch.object(ceph_health, "command", side_effect=[failure, self.cluster, self.filesystem, self.pool]), \
                mock.patch.object(ceph_health.time, "monotonic", side_effect=[0, 1]), \
                mock.patch.object(ceph_health.time, "sleep") as sleep:
            cluster, filesystem, pool = ceph_health.converged_ceph_status(timeout_seconds=30, interval_seconds=1)
        self.assertEqual((cluster, filesystem, pool), (self.cluster, self.filesystem, self.pool))
        sleep.assert_called_once_with(1)

    def test_observation_times_out_without_ready_filesystem(self) -> None:
        filesystem = {"status": {"phase": "Progressing"}}
        with mock.patch.object(ceph_health, "command", side_effect=[self.cluster, filesystem, self.pool]), \
                mock.patch.object(ceph_health.time, "monotonic", side_effect=[0, 2]), \
                mock.patch.object(ceph_health.time, "sleep"):
            with self.assertRaisesRegex(SystemExit, "did not converge"):
                ceph_health.converged_ceph_status(timeout_seconds=1, interval_seconds=1)


if __name__ == "__main__":
    unittest.main()

class IndependentHealthTest(unittest.TestCase):
    def test_rook_observation_does_not_gate_on_other_release_csi_or_ceph(self):
        deployments = {'items': [{'metadata': {'name': name}, 'spec': {'replicas': 1},
                                  'status': {'readyReplicas': 1}}
                                 for name in ('rook-ceph-operator', 'ceph-csi-controller-manager')]}
        with mock.patch.object(ceph_health, 'command', return_value=deployments) as command:
            evidence = ceph_health.inspect('rook-ceph')
        self.assertEqual(evidence['ownedDeployments'], 2)
        command.assert_called_once()

    def test_observation_records_failure_without_reclassifying_execution(self):
        import io,json
        for observe, expected in ((True,0),(False,1)):
            argv=['ceph_health.py','--release','rook-ceph']+(['--observe'] if observe else [])
            output=io.StringIO()
            with mock.patch.object(sys,'argv',argv), mock.patch.object(sys,'stdout',output), \
                    mock.patch.object(ceph_health,'inspect',side_effect=SystemExit('deployment not ready: fixture')):
                self.assertEqual(ceph_health.main(),expected)
            self.assertEqual(json.loads(output.getvalue())['health']['status'],'degraded')

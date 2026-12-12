import copy
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
from observe_runtime import mcp_health

class MCPObservationTests(unittest.TestCase):
    def setUp(self):
        self.desired = {'spec': {'image': 'ghcr.io/supplier/gateway@sha256:' + 'a' * 64, 'backendReplicas': 1}}
        self.live = {'metadata': {'generation': 2}, 'spec': copy.deepcopy(self.desired['spec']),
            'status': {'observedGeneration': 2, 'phase': 'Ready', 'readyReplicas': 1,
                       'conditions': [{'type': 'Ready', 'status': 'True', 'observedGeneration': 2}]}}
    def test_bound_ready_is_healthy(self):
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'healthy')
    def test_stale_ready_is_unknown(self):
        self.live['status']['observedGeneration'] = 1
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'unknown')
    def test_unobserved_generation_is_unknown(self):
        del self.live['status']['observedGeneration']
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'unknown')
    def test_stale_ready_condition_is_unknown(self):
        self.live['status']['conditions'][0]['observedGeneration'] = 1
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'unknown')
    def test_old_image_is_degraded(self):
        self.live['spec']['image'] = 'ghcr.io/old/gateway@sha256:' + 'b' * 64
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'degraded')
    def test_missing_replicas_is_degraded(self):
        self.live['status']['readyReplicas'] = 0
        self.assertEqual(mcp_health(self.desired, self.live)['status'], 'degraded')

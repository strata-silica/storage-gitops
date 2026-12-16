import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/interfaces"))
import bind_customer_probes as binding


class ProbeBinding(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {binding.TARGETS: '{"test":"https://example.invalid"}',
                                     binding.AUTH: "x" * 40, "GITHUB_SHA": "a" * 40})
        checkout = patch.object(binding, "checkout_revision", return_value="a" * 40)
        checkout.start()
        self.addCleanup(checkout.stop)
        env.start()
        self.addCleanup(env.stop)

    @patch.object(binding, "gh", return_value="a" * 40)
    @patch.object(binding.runtime_probe, "main", return_value=1)
    def test_failure_stops_writes(self, probe, gh):
        with self.assertRaises(SystemExit):
            binding.initialize(True)
        self.assertEqual(gh.call_count, 1)

    @patch.object(binding, "gh", return_value="a" * 40)
    @patch.object(binding.runtime_probe, "main", return_value=0)
    def test_check_only_and_existing_bindings(self, probe, gh):
        binding.initialize(False)
        self.assertEqual(gh.call_count, 1)
        with patch.object(binding, "names", side_effect=[[], [], [binding.AUTH]]):
            with self.assertRaises(SystemExit):
                binding.initialize(True)
        self.assertEqual(gh.call_count, 3)

    @patch.object(binding, "gh", return_value="a" * 40)
    @patch.object(binding.runtime_probe, "main", return_value=0)
    def test_auth_before_targets_and_admission_last(self, probe, gh):
        with patch.object(binding, "names", side_effect=[[]] * 6 + [[binding.AUTH], [binding.TARGETS]] * 3):
            binding.initialize(True)
        writes = gh.call_args_list[2:]
        self.assertEqual(len(writes), 6)
        for index, env in enumerate(binding.ENVIRONMENTS):
            auth, targets = writes[index*2:index*2+2]
            self.assertEqual(auth.args[-1], env)
            self.assertIn(env, targets.args[3])
            self.assertNotIn("x" * 40, str(auth.args))
            self.assertNotIn("example.invalid", str(targets.args))

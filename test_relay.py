import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import relay_conc_test as runner


class RelayTests(unittest.TestCase):
    def test_worker_results(self):
        host = Mock()
        host.ensure_session.side_effect = lambda data: SimpleNamespace(**data, handle=None)
        self.assertEqual(runner.stress(host, 2, 4), 0)
        self.assertEqual(host.run_in_session.call_count, 16)
        host.run_in_session.side_effect = RuntimeError("simulated conflict")
        self.assertEqual(runner.stress(host, 1, 2), 1)

    def test_unrelated_init_error_is_failure(self):
        module = SimpleNamespace(RelayRuntime=Mock(side_effect=RuntimeError("simulated error")))
        with patch.dict(sys.modules, {"agent.relay_runtime": module, "nemo_relay": SimpleNamespace(__file__="mock")}):
            self.assertEqual(runner.main(["1", "1"]), 1)

    def test_noop_must_be_verified(self):
        registry = Mock()
        module = SimpleNamespace(RelayRuntime=Mock(), RelayHostRegistry=registry)
        with patch.dict(sys.modules, {"agent.relay_runtime": module, "nemo_relay": None}):
            self.assertEqual(runner.main([]), 1)
            registry.return_value.for_profile.return_value = type("NoopRelayRuntime", (), {})()
            self.assertEqual(runner.main([]), 0)

    def test_empty_runs_rejected(self):
        with self.assertRaises(SystemExit) as exit_code:
            runner.main(["0"])
        self.assertEqual(exit_code.exception.code, 2)

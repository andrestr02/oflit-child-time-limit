#!/usr/bin/python3

import importlib.machinery
import importlib.util
import tempfile
import unittest
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src" / "child-time-login-check"
loader = importlib.machinery.SourceFileLoader("child_time_login_check_test", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
login_check = importlib.util.module_from_spec(spec)
loader.exec_module(login_check)


class DisabledLoginGateTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.config = self.root / "child-time-limit.conf"
        self.config.write_text("ibrohim=1800\\n")
        self.disabled = self.root / "child-time-disabled.conf"
        self.access = self.root / "child-time-access.conf"
        self.daily = self.root / "child-time-daily.conf"
        self.schedule = self.root / "child-time-schedule.conf"
        self.state = self.root / "state"
        self.schedule_state = self.root / "schedule-state"
        self.state.mkdir()
        self.schedule_state.mkdir()
        self.now = datetime(2026, 12, 13, 10, 0)

    def tearDown(self):
        self.tempdir.cleanup()

    def check(self, username):
        return login_check.check_login(
            username,
            self.now,
            config_path=self.config,
            access_config_path=self.access,
            state_dir=self.state,
            schedule_config_path=self.schedule,
            schedule_state_dir=self.schedule_state,
            daily_config_path=self.daily,
        )

    def test_disabled_managed_user_is_denied(self):
        self.disabled.write_text("ibrohim\\n")
        result = self.check("ibrohim")
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "disabled")

    def test_malformed_disabled_policy_fails_closed_for_managed_user(self):
        self.disabled.write_text("ibrohim\\nibrohim\\n")
        result = self.check("ibrohim")
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "policy_error")

    def test_unconfigured_user_remains_allowed(self):
        self.disabled.write_text("not-configured\\n")
        result = self.check("administrator")
        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "unconfigured")


if __name__ == "__main__":
    unittest.main()

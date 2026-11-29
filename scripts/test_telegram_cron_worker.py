"""Regression tests for the independent half-hour forecast worker."""

import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPT = Path(__file__).parents[1] / "api" / "telegram-cron-worker.py"
SPEC = importlib.util.spec_from_file_location("telegram_cron_worker", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

KYIV = ZoneInfo("Europe/Kyiv")


class ForecastBoundaryWaitTests(unittest.TestCase):
    def at(self, hour, minute, second=0):
        return datetime(2026, 11, 30, hour, minute, second, tzinfo=KYIV)

    def test_pretrigger_at_59_15_waits_45_seconds(self):
        self.assertEqual(MODULE.forecast_boundary_wait_seconds(self.at(0, 59, 15)), 45)

    def test_pretrigger_near_boundary_waits_shorter(self):
        self.assertEqual(MODULE.forecast_boundary_wait_seconds(self.at(0, 59, 40)), 20)

    def test_exact_boundary_publishes_immediately(self):
        self.assertEqual(MODULE.forecast_boundary_wait_seconds(self.at(1, 0, 0)), 0)

    def test_boundary_fallback_within_first_minute(self):
        self.assertEqual(MODULE.forecast_boundary_wait_seconds(self.at(1, 0, 59)), 0)
        self.assertEqual(MODULE.forecast_boundary_wait_seconds(self.at(1, 30, 22)), 0)

    def test_stale_non_boundary_dispatch_is_skipped(self):
        self.assertIsNone(MODULE.forecast_boundary_wait_seconds(self.at(1, 1, 0)))

    def test_too_early_pretrigger_is_skipped_to_boundary_fallback(self):
        self.assertIsNone(MODULE.forecast_boundary_wait_seconds(self.at(0, 59, 10)))


if __name__ == "__main__":
    unittest.main()

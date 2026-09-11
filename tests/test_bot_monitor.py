"""Component health is derived from real timestamps, never hardcoded."""
import unittest
from datetime import datetime, timedelta

from app.telegram.monitor import DOWN, OK, UNKNOWN, WARN, freshness

NOW = datetime(2026, 9, 9, 12, 0, 0)


class FreshnessTests(unittest.TestCase):
    def test_recent_is_ok(self):
        self.assertEqual(freshness(NOW - timedelta(minutes=2), now=NOW,
                                   warn_after=1800, down_after=4800), OK)

    def test_stale_degrades_then_fails(self):
        self.assertEqual(freshness(NOW - timedelta(minutes=40), now=NOW,
                                   warn_after=1800, down_after=4800), WARN)
        self.assertEqual(freshness(NOW - timedelta(hours=4), now=NOW,
                                   warn_after=1800, down_after=4800), DOWN)

    def test_missing_timestamp_is_unknown_not_ok(self):
        self.assertEqual(freshness(None, now=NOW, warn_after=60, down_after=120), UNKNOWN)
        self.assertEqual(freshness('never', now=NOW), UNKNOWN)


if __name__ == '__main__':
    unittest.main()

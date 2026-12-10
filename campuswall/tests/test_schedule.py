"""When the daemon starts a run, and how soon it tries again. No display and no platform."""
import unittest
from datetime import datetime, timedelta

from collector.posts import CAMPUS_TIME
from recovery.schedule import BACKOFF, MAX_ATTEMPTS, is_due

ZONE = CAMPUS_TIME
DAY = datetime(2026, 12, 10, 8, 0, tzinfo=ZONE)          # the daily time is 08:00


class ScheduleTest(unittest.TestCase):
    def test_not_before_the_time_of_day(self):
        self.assertFalse(is_due(DAY - timedelta(minutes=1), "08:00", {}))
        self.assertTrue(is_due(DAY, "08:00", {}))

    def test_once_a_day_after_success(self):
        done = {"last_ok": DAY.isoformat()}
        self.assertFalse(is_due(DAY + timedelta(hours=3), "08:00", done))
        yesterday = {"last_ok": (DAY - timedelta(days=1)).isoformat()}
        self.assertTrue(is_due(DAY, "08:00", yesterday))

    def test_a_failed_run_waits_for_its_gap(self):
        first = {"attempts": 1, "last_attempt": DAY.isoformat()}
        self.assertFalse(is_due(DAY + timedelta(seconds=BACKOFF[0] - 10), "08:00", first))
        self.assertTrue(is_due(DAY + timedelta(seconds=BACKOFF[0] + 10), "08:00", first))
        third = {"attempts": 3, "last_attempt": DAY.isoformat()}
        self.assertFalse(is_due(DAY + timedelta(seconds=BACKOFF[2] - 10), "08:00", third))
        self.assertTrue(is_due(DAY + timedelta(seconds=BACKOFF[2] + 10), "08:00", third))

    def test_waiting_for_a_login_means_the_next_tick_not_an_hour(self):
        # A run that only waited for a person leaves the count at zero.
        waited = {"attempts": 0, "last_attempt": DAY.isoformat()}
        self.assertTrue(is_due(DAY + timedelta(seconds=BACKOFF[0] + 10), "08:00", waited))

    def test_it_stops_after_too_many_attempts(self):
        spent = {"attempts": MAX_ATTEMPTS, "last_attempt": (DAY - timedelta(hours=5)).isoformat()}
        self.assertFalse(is_due(DAY, "08:00", spent))


if __name__ == "__main__":
    unittest.main()

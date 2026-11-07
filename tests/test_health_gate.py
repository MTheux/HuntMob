import unittest
from datetime import datetime, timedelta, timezone

from huntmob import health_gate as hg

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


class BlockedReasonTests(unittest.TestCase):
    def test_no_quarantine_is_not_blocked(self):
        self.assertIsNone(hg.blocked_reason(None, now=T0))
        self.assertIsNone(hg.blocked_reason({}, now=T0))

    def test_blocked_while_inside_retry_window(self):
        q = hg.record_failure(None, reason="boot timed out", now=T0)
        reason = hg.blocked_reason(q, now=T0 + timedelta(seconds=5))
        self.assertIsNotNone(reason)
        self.assertIn("boot timed out", reason)

    def test_not_blocked_once_retry_window_passes(self):
        q = hg.record_failure(None, reason="boot timed out", now=T0)
        self.assertIsNone(hg.blocked_reason(q, now=T0 + timedelta(hours=1)))

    def test_stranded_is_always_blocked(self):
        q = {"stranded": True, "reason": "sigchain crash"}
        reason = hg.blocked_reason(q, now=T0 + timedelta(days=30))
        self.assertIn("sigchain crash", reason)


class RecordFailureTests(unittest.TestCase):
    def test_first_failure_arms_initial_backoff(self):
        q = hg.record_failure(None, reason="x", now=T0, initial=30, multiplier=3)
        self.assertEqual(q["attempts"], 1)
        self.assertFalse(q["stranded"])
        self.assertEqual(q["retry_at"], (T0 + timedelta(seconds=30)).isoformat())

    def test_backoff_grows_by_multiplier(self):
        q1 = hg.record_failure(None, reason="x", now=T0, initial=30, multiplier=3)
        q2 = hg.record_failure(q1, reason="x", now=T0, initial=30, multiplier=3)
        self.assertEqual(q2["attempts"], 2)
        self.assertEqual(q2["retry_at"], (T0 + timedelta(seconds=90)).isoformat())

    def test_backoff_is_capped(self):
        q = {"attempts": 9}
        out = hg.record_failure(q, reason="x", now=T0, initial=30, multiplier=3,
                                max_backoff=1800, max_retries=100)
        self.assertEqual(out["retry_at"], (T0 + timedelta(seconds=1800)).isoformat())

    def test_strands_after_max_retries(self):
        q = {"attempts": 3}
        out = hg.record_failure(q, reason="broken image", now=T0, max_retries=3)
        self.assertTrue(out["stranded"])
        self.assertEqual(out["attempts"], 4)
        self.assertNotIn("retry_at", out)

    def test_success_clears_quarantine(self):
        self.assertIsNone(hg.record_success())


if __name__ == "__main__":
    unittest.main()

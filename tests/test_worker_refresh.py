from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.sources import _retry_after_seconds
from app.worker import auto_refresh_due


class AutomaticRefreshSchedulingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

    def test_refresh_is_due_when_no_success_or_attempt_is_recorded(self) -> None:
        self.assertTrue(auto_refresh_due({}, self.now))

    def test_recent_success_prevents_automatic_refresh(self) -> None:
        sync = {"fetched_at": (self.now - timedelta(hours=11)).isoformat()}
        self.assertFalse(auto_refresh_due(sync, self.now))

    def test_recent_failed_attempt_prevents_repeated_requests(self) -> None:
        sync = {
            "fetched_at": (self.now - timedelta(days=2)).isoformat(),
            "last_attempt": (self.now - timedelta(hours=1)).isoformat(),
        }
        self.assertFalse(auto_refresh_due(sync, self.now))

    def test_old_success_and_attempt_allow_automatic_refresh(self) -> None:
        sync = {
            "fetched_at": (self.now - timedelta(hours=13)).isoformat(),
            "last_attempt": (self.now - timedelta(hours=13)).isoformat(),
        }
        self.assertTrue(auto_refresh_due(sync, self.now))

    def test_persisted_auto_reservation_prevents_duplicate_enqueue(self) -> None:
        sync = {"last_auto_attempt": (self.now - timedelta(minutes=5)).isoformat()}
        self.assertFalse(auto_refresh_due(sync, self.now))


class RateLimitRetryTests(unittest.TestCase):
    def test_retry_after_seconds_are_respected(self) -> None:
        response = SimpleNamespace(headers={"Retry-After": "12"})
        self.assertEqual(_retry_after_seconds(response, 0), 12)

    def test_missing_retry_after_uses_bounded_exponential_backoff(self) -> None:
        response = SimpleNamespace(headers={})
        self.assertEqual(_retry_after_seconds(response, 0), 2)
        self.assertEqual(_retry_after_seconds(response, 2), 8)

    def test_excessive_retry_after_is_not_retried_early(self) -> None:
        response = SimpleNamespace(headers={"Retry-After": "120"})
        self.assertIsNone(_retry_after_seconds(response, 0))


if __name__ == "__main__":
    unittest.main()

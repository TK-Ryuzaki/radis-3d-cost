from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app.sources import (catalog_rate_limit_delay, _is_rate_limited_response,
                         _retry_after_seconds, _worker_rate_limit_delay)
from app.worker import auto_refresh_due


class AutomaticRefreshSchedulingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

    def test_refresh_is_due_when_no_success_or_attempt_is_recorded(self) -> None:
        self.assertTrue(auto_refresh_due({}, self.now))

    def test_recent_success_prevents_automatic_refresh(self) -> None:
        sync = {"fetched_at": (self.now - timedelta(hours=23)).isoformat()}
        self.assertFalse(auto_refresh_due(sync, self.now))

    def test_recent_failed_attempt_prevents_repeated_requests(self) -> None:
        sync = {
            "fetched_at": (self.now - timedelta(days=2)).isoformat(),
            "last_attempt": (self.now - timedelta(hours=1)).isoformat(),
        }
        self.assertFalse(auto_refresh_due(sync, self.now))

    def test_success_and_attempt_older_than_24_hours_allow_automatic_refresh(self) -> None:
        sync = {
            "fetched_at": (self.now - timedelta(hours=25)).isoformat(),
            "last_attempt": (self.now - timedelta(hours=25)).isoformat(),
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

    def test_x_rate_limit_reset_epoch_is_respected(self) -> None:
        reset_at = datetime.now(timezone.utc).timestamp() + 120
        response = SimpleNamespace(status_code=429, headers={
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset_at),
        })
        delay = _worker_rate_limit_delay(response)
        self.assertGreaterEqual(delay, 119)
        self.assertLessEqual(delay, 120)

    def test_retry_after_and_rate_limit_reset_use_the_longer_pause(self) -> None:
        response = SimpleNamespace(status_code=429, headers={
            "Retry-After": "60", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800",
        })
        self.assertEqual(_worker_rate_limit_delay(response), 1800)

    def test_403_is_rate_limited_only_when_quota_is_explicitly_empty(self) -> None:
        self.assertTrue(_is_rate_limited_response(SimpleNamespace(status_code=403, headers={"X-RateLimit-Remaining": "0"})))
        self.assertFalse(_is_rate_limited_response(SimpleNamespace(status_code=403, headers={"X-RateLimit-Remaining": "1"})))

    def test_worker_delay_without_provider_headers_is_conservative(self) -> None:
        self.assertEqual(_worker_rate_limit_delay(SimpleNamespace(status_code=429, headers={})), 300)

    @patch("app.sources.random.uniform", return_value=30)
    def test_exponential_backoff_adds_jitter_after_provider_deadline(self, _uniform: object) -> None:
        self.assertEqual(catalog_rate_limit_delay(1, 1800), 1830)

    @patch("app.sources.random.uniform", return_value=120)
    def test_jittered_delay_grows_exponentially_without_beating_retry_after(self, _uniform: object) -> None:
        self.assertEqual(catalog_rate_limit_delay(3, 60), 1320)


if __name__ == "__main__":
    unittest.main()

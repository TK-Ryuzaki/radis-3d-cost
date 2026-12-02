from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import main as app_main
from app import releases


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.values:
            return False
        self.values[key] = value.encode("utf-8") if isinstance(value, str) else value
        return True

    def eval(self, _script: str, _numkeys: int, key: str, token: str) -> int:
        if self.values.get(key) == token.encode("utf-8"):
            del self.values[key]
            return 1
        return 0

    def close(self) -> None:
        pass


class PublicReleaseCheckTests(unittest.TestCase):
    def test_latest_release_can_be_checked_without_a_github_token(self) -> None:
        current = app_main._version_tuple(app_main.app.version)
        self.assertIsNotNone(current)
        newer = f"{current[0]}.{current[1]}.{current[2] + 1}"
        response = Mock()
        response.status_code = 200
        response.headers = {"ETag": '"release-etag"', "Last-Modified": "Tue, 01 Dec 2026 12:00:00 GMT"}
        response.json.return_value = {
            "tag_name": f"v{newer}",
            "html_url": f"https://github.com/{releases.PUBLIC_REPOSITORY}/releases/tag/v{newer}",
        }
        redis = FakeRedis()
        with patch.dict(os.environ, {"GITHUB_TOKEN": "test-secret-that-must-not-be-sent"}), \
             patch.object(releases.requests, "get", return_value=response) as get_release:
            self.assertTrue(releases.check_public_release(redis, now_epoch=1_000))
            cached = releases.read_public_release_cache(redis)

        self.assertEqual(cached["latest_version"], newer)
        args, kwargs = get_release.call_args
        self.assertEqual(args[0], releases.PUBLIC_RELEASES_API_URL)
        self.assertNotIn("Authorization", kwargs["headers"])

        with patch.object(app_main, "read_public_release_cache", return_value=cached):
            result = app_main.latest_app_release()
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["latest_version"], newer)

    def test_seed_state_has_no_demo_prices_or_business_contact_values(self) -> None:
        state = app_main.seed_state()

        self.assertEqual(state["machines"], {})
        self.assertEqual(state["catalog"], [])
        self.assertEqual(state["manual_tariffs"], [])
        self.assertEqual(state["electricity"]["rates"], {})
        self.assertEqual(state["electricity"]["annual_bill_eur"], {})
        self.assertEqual(state["app_settings"]["default_vat"], 0)
        self.assertEqual(state["app_settings"]["default_labor_eur_h"], 0)
        self.assertEqual(state["app_settings"]["default_failure_rate"], 0)
        for key in ("legal_name", "legal_address", "legal_vat_number", "contact_email", "contact_phone", "contact_website", "payment_iban"):
            self.assertEqual(state["app_settings"][key], "")
        self.assertNotIn("CHANGE_ME", Path(".env.example").read_text(encoding="utf-8"))

    def test_release_link_must_belong_to_public_repository(self) -> None:
        response = Mock()
        response.status_code = 200
        response.headers = {}
        response.json.return_value = {
            "tag_name": "v0.4.3",
            "html_url": "https://github.com/another-owner/private/releases/tag/v0.4.3",
        }
        redis = FakeRedis()
        with patch.object(releases.requests, "get", return_value=response):
            self.assertFalse(releases.check_public_release(redis, now_epoch=1_000))
            cached = releases.read_public_release_cache(redis)
        self.assertIsNone(cached)

        with patch.object(app_main, "read_public_release_cache", return_value=cached):
            result = app_main.latest_app_release()

        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()

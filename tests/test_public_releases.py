from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

from app import main as app_main


class PublicReleaseCheckTests(unittest.TestCase):
    def test_latest_release_can_be_checked_without_a_github_token(self) -> None:
        response = Mock()
        response.json.return_value = {
            "tag_name": "v0.4.2",
            "html_url": "https://github.com/TK-Ryuzaki/radis-3d-cost/releases/tag/v0.4.2",
        }
        with patch.dict(os.environ, {"GITHUB_TOKEN": ""}), \
             patch.object(app_main.requests, "get", return_value=response) as get_release:
            app_main.VERSION_CHECK_CACHE["expires_at"] = 0
            result = app_main.latest_app_release()

        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["latest_version"], "0.4.2")
        args, kwargs = get_release.call_args
        self.assertEqual(args[0], "https://api.github.com/repos/TK-Ryuzaki/radis-3d-cost/releases/latest")
        self.assertNotIn("Authorization", kwargs["headers"])


if __name__ == "__main__":
    unittest.main()

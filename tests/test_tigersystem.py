from __future__ import annotations

import threading
import unittest
from unittest.mock import patch

from app import tigersystem


class TigerSystemProductPriceTests(unittest.TestCase):
    def test_exact_product_id_wins_over_conflicting_sku_and_description(self) -> None:
        spool = {"id_product": "product-1", "sku": "SKU-1", "name": "Red", "series": "Basic"}
        products = [
            {"key": "tt:product-1", "buyPriceHt": "12.50"},
            {"sku": "SKU-1", "buyPriceHt": "17.00"},
            {"label": {"brand": "Brand", "material": "PLA", "colorName": "Red", "series": "Basic"},
             "buyPriceHt": "20.00"},
        ]
        self.assertEqual(tigersystem._product_price(spool, products, "Brand", "PLA"), 12.5)

    def test_ambiguous_exact_matches_do_not_fall_back_to_sku(self) -> None:
        spool = {"id_product": "product-1", "sku": "SKU-1", "name": "Red", "series": "Basic"}
        products = [
            {"key": "tt:product-1", "buyPriceHt": "12.50"},
            {"id_product": "product-1", "buyPriceHt": "13.00"},
            {"sku": "SKU-1", "buyPriceHt": "12.50"},
        ]
        self.assertIsNone(tigersystem._product_price(spool, products, "Brand", "PLA"))

    def test_sku_wins_over_conflicting_descriptive_matches(self) -> None:
        spool = {"id_product": "missing", "sku": "SKU-1", "name": "Red", "series": "Basic"}
        products = [
            {"sku": "SKU-1", "buyPriceHt": "12.50"},
            {"label": {"brand": "Brand", "material": "PLA", "colorName": "Red", "series": "Basic"},
             "buyPriceHt": "20.00"},
        ]
        self.assertEqual(tigersystem._product_price(spool, products, "Brand", "PLA"), 12.5)

    def test_conflicting_matches_at_the_same_descriptive_priority_are_ambiguous(self) -> None:
        spool = {"name": "Red", "series": "Basic"}
        products = [
            {"label": {"brand": "Brand", "material": "PLA", "colorName": "Red", "series": "Basic"},
             "buyPriceHt": "12.50"},
            {"label": {"brand": "Brand", "material": "PLA", "colorName": "Red", "series": "Basic"},
             "buyPriceHt": "20.00"},
        ]
        self.assertIsNone(tigersystem._product_price(spool, products, "Brand", "PLA"))


class TigerSystemCacheAndRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        tigersystem.clear_cache()

    def tearDown(self) -> None:
        tigersystem.clear_cache()

    def test_cache_pruning_removes_expired_entries_and_enforces_a_size_cap(self) -> None:
        tigersystem._TOKENS.update({
            "expired": {"expires_at": 10},
            "valid": {"expires_at": 200},
        })
        tigersystem._INVENTORIES.update({
            "expired": {"expires_at": 10},
            "valid": {"expires_at": 200},
        })
        tigersystem._prune_credential_caches(100)
        self.assertEqual(list(tigersystem._TOKENS), ["valid"])
        self.assertEqual(list(tigersystem._INVENTORIES), ["valid"])

        for index in range(tigersystem.MAX_CACHED_CREDENTIALS + 5):
            tigersystem._TOKENS[f"token-{index}"] = {"expires_at": 200}
            tigersystem._INVENTORIES[f"inventory-{index}"] = {"expires_at": 200}
        tigersystem._prune_credential_caches(100)
        self.assertLessEqual(len(tigersystem._TOKENS), tigersystem.MAX_CACHED_CREDENTIALS)
        self.assertLessEqual(len(tigersystem._INVENTORIES), tigersystem.MAX_CACHED_CREDENTIALS)

    def test_connection_test_can_clear_only_the_tested_credentials(self) -> None:
        tested = tigersystem._credential_key("one@example.test", "first-password")
        keep = tigersystem._credential_key("two@example.test", "second-password")
        tigersystem._TOKENS.update({tested: {"expires_at": 300}, keep: {"expires_at": 300}})
        tigersystem._INVENTORIES.update({tested: {"expires_at": 300}, keep: {"expires_at": 300}})
        tigersystem.clear_cached_credentials("one@example.test", "first-password")
        self.assertNotIn(tested, tigersystem._TOKENS)
        self.assertNotIn(tested, tigersystem._INVENTORIES)
        self.assertIn(keep, tigersystem._TOKENS)
        self.assertIn(keep, tigersystem._INVENTORIES)

    def test_session_does_not_hold_cache_lock_during_network_sign_in(self) -> None:
        acquired = []

        def fake_sign_in(_email, _password, _config):
            def try_lock():
                success = tigersystem._LOCK.acquire(timeout=0.5)
                acquired.append(success)
                if success:
                    tigersystem._LOCK.release()
            worker = threading.Thread(target=try_lock)
            worker.start()
            worker.join(timeout=1)
            return {"uid": "user-1", "id_token": "id", "refresh_token": "refresh", "expires_at": 1000}

        with (
            patch.object(tigersystem, "_firebase_config", return_value={"projectId": "test-project"}),
            patch.object(tigersystem, "_sign_in", side_effect=fake_sign_in),
            patch.object(tigersystem.time, "time", return_value=100),
        ):
            token, project_id = tigersystem._session("one@example.test", "password")
        self.assertEqual(project_id, "test-project")
        self.assertEqual(token["uid"], "user-1")
        self.assertEqual(acquired, [True])

    def test_json_request_refuses_redirects(self) -> None:
        response = type("Redirect", (), {"status_code": 302, "ok": False})()
        with patch.object(tigersystem.requests, "request", return_value=response) as request:
            with self.assertRaisesRegex(tigersystem.TigerSystemError, "redirigé"):
                tigersystem._request_json("POST", tigersystem.IDENTITY_URL, context="la connexion")
        self.assertIs(request.call_args.kwargs["allow_redirects"], False)

    def test_firestore_request_refuses_redirects_with_the_bearer_token(self) -> None:
        response = type("Redirect", (), {"status_code": 302, "ok": False})()
        with patch.object(tigersystem.requests, "get", return_value=response) as request:
            with self.assertRaisesRegex(tigersystem.TigerSystemError, "redirigé"):
                tigersystem._firestore_collection({"uid": "u", "id_token": "secret"}, "project", "inventory")
        self.assertIs(request.call_args.kwargs["allow_redirects"], False)


if __name__ == "__main__":
    unittest.main()

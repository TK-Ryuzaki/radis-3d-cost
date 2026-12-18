from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-stock-summary-tests-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app import main


class _Cursor:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class _StockConnection:
    def __init__(self, filament_rows=()):
        self.filament_rows = list(filament_rows)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, _params=()):
        query = str(query)
        if "FROM radis_stock_filaments" in query:
            return _Cursor(rows=self.filament_rows)
        return _Cursor(rows=[])


class _BudgetConnection:
    def __init__(self, local_stock_rows=(), material_stock_value=0):
        self.local_stock_rows = None if local_stock_rows is None else list(local_stock_rows)
        self.material_stock_value = material_stock_value
        self.responses = [
            _Cursor((0,)), _Cursor(rows=[]), _Cursor(rows=[]), _Cursor(rows=[]),
            _Cursor((0,)), _Cursor(rows=[]), _Cursor((0,)), _Cursor(rows=[]),
        ]
        if self.local_stock_rows is not None:
            self.responses.append(_Cursor(rows=self.local_stock_rows))
        self.calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, *_args, **_kwargs):
        if "FROM radis_stock_materials" in str(query):
            return _Cursor((self.material_stock_value,))
        response = self.responses[self.calls]
        self.calls += 1
        return response


class FilamentStockSummaryTests(unittest.TestCase):
    def test_summary_prorates_saved_local_purchase_cost(self):
        summary = main.filament_stock_summary([
            {"initial_weight_g": 1000, "remaining_weight_g": 500, "purchase_cost_eur": 20},
            {"initial_weight_g": 1000, "remaining_weight_g": 0, "purchase_cost_eur": 30},
        ])
        self.assertEqual(summary, {
            "spool_count": 2, "remaining_weight_g": 500.0,
            "estimated_value_eur": 10.0, "unpriced_spool_count": 0,
            "value_complete": True,
        })

    def test_summary_preserves_subgram_small_stock_in_grams(self):
        summary = main.filament_stock_summary([
            {"initial_weight_g": 1000, "remaining_weight_g": 0.5, "purchase_cost_eur": 20},
            {"initial_weight_g": 1000, "remaining_weight_g": 0.004, "purchase_cost_eur": 20},
        ])
        self.assertEqual(summary["remaining_weight_g"], 0.504)

    def test_stock_api_summarizes_local_table_when_tiger_system_is_disabled(self):
        received_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        row = ("a" * 32, "Marque", "PLA", "Noir", "", "SKU-1", 1000, 500, 20,
               "Étagère A", "LOT-1", "", received_at, "test", False, "spool", 0)
        state = {"app_settings": {"stock_source": "local", "language": "fr", "currency": "EUR"}}
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "connect_database", return_value=_StockConnection([row])),
        ):
            result = main.get_stock()
        self.assertEqual(result["source"], "local")
        self.assertEqual(result["stock_summary"]["spool_count"], 1)
        self.assertEqual(result["stock_summary"]["remaining_weight_g"], 500)
        self.assertEqual(result["stock_summary"]["estimated_value_eur"], 10)

    def test_stock_api_uses_tiger_values_and_marks_missing_prices_partial(self):
        state = {"app_settings": {"stock_source": "tigersystem", "language": "fr", "currency": "EUR"}}
        tiger_inventory = {"filaments": [
            {"id": "spool-1", "brand": "Tiger", "material": "PLA", "initial_weight_g": 1000,
             "remaining_weight_g": 500, "purchase_cost_eur": 24},
            {"id": "spool-2", "brand": "Tiger", "material": "PETG", "initial_weight_g": 1000,
             "remaining_weight_g": 1000, "purchase_cost_eur": None},
        ]}
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "read_tigersystem_inventory", return_value=tiger_inventory),
            patch.object(main, "decrypt_tigersystem_password", return_value="fictitious-password"),
            patch.object(main, "connect_database", return_value=_StockConnection()),
        ):
            result = main.get_stock()
        self.assertEqual(result["source"], "tigersystem")
        self.assertEqual(result["stock_summary"]["spool_count"], 2)
        self.assertEqual(result["stock_summary"]["remaining_weight_g"], 1500)
        self.assertEqual(result["stock_summary"]["estimated_value_eur"], 12)
        self.assertEqual(result["stock_summary"]["unpriced_spool_count"], 1)
        self.assertFalse(result["stock_summary"]["value_complete"])

    def test_stock_api_keeps_tiger_failure_from_breaking_local_materials_view(self):
        state = {"app_settings": {"stock_source": "tigersystem", "language": "fr", "currency": "EUR"}}
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "read_tigersystem_inventory", side_effect=main.TigerSystemError("Tiger indisponible")),
            patch.object(main, "decrypt_tigersystem_password", return_value="fictitious-password"),
            patch.object(main, "connect_database", return_value=_StockConnection()),
        ):
            result = main.get_stock()
        self.assertEqual(result["source"], "tigersystem")
        self.assertEqual(result["filaments"], [])
        self.assertIsNone(result["stock_summary"])
        self.assertIn("indisponible", result["stock_summary_error"])
        self.assertEqual(result["materials"], [])

    def test_budget_api_returns_local_filament_value(self):
        state = {"app_settings": {"stock_source": "local", "time_zone": "Europe/Brussels", "language": "fr", "currency": "EUR"},
                 "currency_rates": {"rates": {"EUR": 1}}, "machines": {}}
        connection = _BudgetConnection([(1000, 500, 20)], material_stock_value=37.5)
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "connect_database", return_value=connection),
        ):
            result = main.get_budget(period_start="2026-01", period_end="2026-01")
        self.assertEqual(result["stock_source"], "local")
        self.assertEqual(result["stock_summary"]["estimated_value_eur"], 10)
        self.assertEqual(result["material_stock_value_eur"], 37.5)

    def test_budget_api_does_not_wait_for_tigersystem_summary(self):
        state = {"app_settings": {"stock_source": "tigersystem", "time_zone": "Europe/Brussels", "language": "fr", "currency": "EUR"},
                 "currency_rates": {"rates": {"EUR": 1}}, "machines": {}}
        delayed_tiger_read = Mock(side_effect=AssertionError("Budget ne doit pas appeler TigerSystem"))
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "read_tigersystem_inventory", delayed_tiger_read),
            patch.object(main, "connect_database", return_value=_BudgetConnection(local_stock_rows=None)),
        ):
            result = main.get_budget(period_start="2026-01", period_end="2026-01")
        self.assertEqual(result["stock_source"], "tigersystem")
        self.assertIsNone(result["stock_summary"])
        self.assertEqual(result["stock_summary_status"], "pending")
        self.assertEqual(result["expense_total_eur"], 0)
        delayed_tiger_read.assert_not_called()

    def test_separate_budget_summary_endpoint_reports_tiger_value_or_unavailability(self):
        state = {"app_settings": {"stock_source": "tigersystem", "language": "fr"}}
        inventory = {"filaments": [{"initial_weight_g": 1000, "remaining_weight_g": 250, "purchase_cost_eur": 24}]}
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "read_tigersystem_inventory", return_value=inventory),
            patch.object(main, "decrypt_tigersystem_password", return_value="fictitious-password"),
        ):
            result = main.get_budget_stock_summary()
        self.assertEqual(result["stock_summary"]["estimated_value_eur"], 6)
        self.assertEqual(result["stock_summary_status"], "ready")
        self.assertTrue(result["stock_summary_updated_at"])

        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "read_tigersystem_inventory", side_effect=main.TigerSystemError("Tiger indisponible")),
            patch.object(main, "decrypt_tigersystem_password", return_value="fictitious-password"),
        ):
            unavailable = main.get_budget_stock_summary()
        self.assertIsNone(unavailable["stock_summary"])
        self.assertIn("indisponible", unavailable["stock_summary_error"])
        self.assertEqual(unavailable["stock_summary_status"], "error")


if __name__ == "__main__":
    unittest.main()

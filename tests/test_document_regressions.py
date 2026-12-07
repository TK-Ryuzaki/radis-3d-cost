from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import nullcontext
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from app import main


class _Cursor:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class QuoteUpdateSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory(prefix="radis-quote-update-tests-")
        self.root = Path(self.temp_dir.name)
        self.quote_id = "a" * 32
        self.spool_id = "b" * 32
        self.request = SimpleNamespace(state=SimpleNamespace(user={"username": "fictitious-test"}))
        self.settings = {"default_validity": "30 jours", "currency": "EUR", "language": "fr"}
        self.input_values = {
            "quantity": 1,
            "materials": [{"stock_filament_id": self.spool_id, "model_g": 10, "support_g": 0}],
        }
        self.pdf_path = self.root / f"{self.quote_id}.pdf"
        self.json_path = self.root / f"{self.quote_id}.json"
        self.old_pdf_bytes = b"pdf version 1"
        self.old_quote = {
            "id": self.quote_id, "number": "TEST-D-001", "version": 1,
            "date": "01/01/2026", "created_at": "2026-01-01T00:00:00+00:00",
            "created_by": "fictitious-test", "updated_by": "fictitious-test",
            "client": {"name": "Client fictif", "email": "", "validity": "30 jours"},
            "description": "Test isolé", "inputs": deepcopy(self.input_values),
            "calculation": {"sale_ttc_total": 10}, "currency": "EUR", "exchange_rate": 1,
            "language": "fr", "app_settings": self.settings, "versions": [],
            "quote_pdf_version": main.QUOTE_PDF_VERSION,
        }
        self.pdf_path.write_bytes(self.old_pdf_bytes)
        self.json_path.write_text(json.dumps(self.old_quote), encoding="utf-8")
        self.record = {
            "id": self.quote_id, "number": self.old_quote["number"], "version": 1,
            "pdf_path": str(self.pdf_path), "json_path": str(self.json_path),
        }
        self.state = {
            "quotes": [deepcopy(self.record)], "app_settings": self.settings,
            "currency_rates": {"rates": {"EUR": 1}},
        }
        self.saved_states = []

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _invoke(self, payload, *, consumed=False, fail_json=False, fail_pdf=False):
        state_holder = [deepcopy(self.state)]
        saved = self.saved_states
        saved.clear()

        class FakeConnection:
            def execute(_self, _query, _params=()):
                return _Cursor((1,) if consumed else None)

        def persist(state):
            state_holder[0] = deepcopy(state)
            saved.append(deepcopy(state))

        def prepare(inputs, _state):
            return {**deepcopy(inputs), "exchange_rate": 1}

        original_atomic_write = main.atomic_write_document

        def maybe_fail_json(path, content):
            if fail_json and path.suffix == ".json":
                raise OSError("fictional JSON write failure")
            return original_atomic_write(path, content)

        pdf_mock = patch.object(main, "make_pdf", side_effect=RuntimeError("fictional PDF failure")) if fail_pdf else patch.object(main, "make_pdf", return_value=b"pdf version 2")
        with (
            patch.object(main, "LOCK", nullcontext()),
            patch.object(main, "read_state", side_effect=lambda *args, **kwargs: deepcopy(state_holder[0])),
            patch.object(main, "write_state", side_effect=persist),
            patch.object(main, "prepare_calculation_inputs", side_effect=prepare),
            patch.object(main, "canonicalize_stock_materials"),
            patch.object(main, "calculate", return_value={"sale_ttc_total": 12}),
            patch.object(main, "current_connection", return_value=FakeConnection()),
            patch.object(main, "atomic_write_document", side_effect=maybe_fail_json),
            pdf_mock,
        ):
            result = main.update_quote(self.quote_id, payload, self.request)
        return result, state_holder[0], saved

    def _update_payload(self, *, grams=10, spool_id=None):
        inputs = deepcopy(self.input_values)
        inputs["materials"][0]["model_g"] = grams
        if spool_id:
            inputs["materials"][0]["stock_filament_id"] = spool_id
        return {"client": self.old_quote["client"], "description": "Test isolé", "inputs": inputs}

    def _assert_pdf_endpoint_uses(self, record, expected_path):
        with patch.object(main, "read_persisted_document", return_value=record):
            response = main.get_quote_pdf(self.quote_id)
        self.assertEqual(Path(response.path), expected_path)

    def test_pdf_generation_failure_keeps_v1_and_retry_succeeds(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "fictional PDF failure"):
            self._invoke(self._update_payload(), fail_pdf=True)
        self.assertEqual(self.pdf_path.read_bytes(), self.old_pdf_bytes)
        self.assertEqual(json.loads(self.json_path.read_text(encoding="utf-8"))["version"], 1)
        self.assertEqual(self.saved_states, [])
        self._assert_pdf_endpoint_uses(self.record, self.pdf_path)

        result, state, _ = self._invoke(self._update_payload())
        self.assertEqual(result["version"], 2)
        self.assertEqual(state["quotes"][0]["version"], 2)
        self.assertEqual(self.pdf_path.read_bytes(), self.old_pdf_bytes)
        self.assertTrue(Path(state["quotes"][0]["pdf_path"]).is_file())
        self.assertTrue(Path(state["quotes"][0]["json_path"]).is_file())
        self.assertEqual(json.loads(Path(state["quotes"][0]["json_path"]).read_text(encoding="utf-8"))["version"], 2)
        self.assertEqual(main.read_quote_file(state["quotes"][0])["version"], 2)
        self._assert_pdf_endpoint_uses(state["quotes"][0], Path(state["quotes"][0]["pdf_path"]))

    def test_json_write_failure_keeps_v1_and_retry_succeeds(self) -> None:
        with self.assertRaisesRegex(OSError, "fictional JSON write failure"):
            self._invoke(self._update_payload(), fail_json=True)
        self.assertEqual(self.pdf_path.read_bytes(), self.old_pdf_bytes)
        self.assertEqual(json.loads(self.json_path.read_text(encoding="utf-8"))["version"], 1)
        self.assertFalse(self.pdf_path.with_name(f"{self.quote_id}-v2.pdf").exists())
        self.assertEqual(self.saved_states, [])
        self._assert_pdf_endpoint_uses(self.record, self.pdf_path)

        result, state, _ = self._invoke(self._update_payload())
        self.assertEqual(result["version"], 2)
        self.assertEqual(state["quotes"][0]["version"], 2)
        self._assert_pdf_endpoint_uses(state["quotes"][0], Path(state["quotes"][0]["pdf_path"]))

    def test_consumed_quote_rejects_gram_or_spool_changes_before_writing(self) -> None:
        for label, payload in (
            ("grams", self._update_payload(grams=15)),
            ("spool", self._update_payload(spool_id="c" * 32)),
        ):
            with self.subTest(change=label):
                with self.assertRaises(HTTPException) as raised:
                    self._invoke(payload, consumed=True)
                self.assertEqual(raised.exception.status_code, 409)
                self.assertIn("consommation du stock", raised.exception.detail)
                self.assertEqual(self.pdf_path.read_bytes(), self.old_pdf_bytes)
                self.assertEqual(json.loads(self.json_path.read_text(encoding="utf-8"))["version"], 1)
                self.assertEqual(self.saved_states, [])


class StockPrecisionTests(unittest.TestCase):
    def test_filament_movement_below_centigram_is_rejected_without_database_write(self) -> None:
        class SpyConnection:
            calls = 0

            def execute(self, *_args, **_kwargs):
                self.calls += 1
                return _Cursor((Decimal("1.00"), "Test", "PLA", "Noir", "SKU-1"))

        connection = SpyConnection()
        with (
            patch.object(main, "LOCK", nullcontext()),
            patch.object(main, "current_connection", return_value=connection),
        ):
            with self.assertRaises(HTTPException) as raised:
                main.change_stock("filament", "d" * 32, {"type": "consume", "quantity": "0.004"}, "fictitious-test")
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("0,01 g", raised.exception.detail)
        self.assertEqual(connection.calls, 0)


class BudgetRoundingRegressionTests(unittest.TestCase):
    def test_budget_sums_per_invoice_rounded_legacy_values(self) -> None:
        payload = {
            "currency": "EUR",
            "quote_snapshot": {"inputs": {"quantity": 1, "vat_rate": 0.21}},
            "calculation": {"sale_ttc_total": 10.91, "sale_ttc_each": 10.91, "sale_ht_each": 9.02},
            "invoice_date": "2026-04-15", "due_date": "2026-05-15",
        }

        class FakeConnection:
            def __init__(self):
                self.queries = []
                self.responses = [
                    _Cursor((0,)),
                    _Cursor(rows=[("EUR", 0, 18.04, 0, 3.78)]),
                    _Cursor(rows=[("2026-04", "EUR", 0, 18.04)]),
                    _Cursor(rows=[]), _Cursor((2,)),
                    _Cursor(rows=[("TEST-1", "Client 1", "unpaid", payload), ("TEST-2", "Client 2", "unpaid", payload)]),
                    _Cursor((0,)), _Cursor(rows=[]),
                ]

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, query, _params=()):
                self.queries.append(query)
                return self.responses[len(self.queries) - 1]

        connection = FakeConnection()
        state = {"app_settings": {"time_zone": "Europe/Brussels", "language": "fr", "currency": "EUR"},
                 "currency_rates": {"rates": {"EUR": 1}}, "machines": {}}
        with (
            patch.object(main, "read_state", return_value=state),
            patch.object(main, "connect_database", return_value=connection),
        ):
            budget = main.get_budget(period_start="2026-04", period_end="2026-04")

        lines = budget["invoices"]
        self.assertEqual([(line["amount_ht"], line["vat"]) for line in lines], [(9.02, 1.89), (9.02, 1.89)])
        self.assertEqual(budget["invoice_totals"]["EUR"]["pending"], 18.04)
        self.assertEqual(budget["invoice_totals"]["EUR"]["vat"], 3.78)
        self.assertEqual(budget["monthly"]["invoices"]["EUR"]["pending"], [18.04])
        summary_sql = connection.queries[1].as_string(None)
        self.assertIn("sale_vat_total", summary_sql)
        self.assertIn("ROUND(amount_ht", summary_sql)
        self.assertIn("amount_ht_rounded", summary_sql)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import os
import json
import tempfile
import asyncio
import unittest
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from defusedxml.common import DefusedXmlException
from fastapi import HTTPException
from starlette.responses import Response

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-security-tests-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app import main as app_main
from app.database import initial_admin_password_from_env
from app.pricing import calculate, prepare_calculation_inputs, sale_totals
from app.sources import parse_currency_rates


class CalculationInputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = {
            "machines": {
                "Printer A": {
                    "power_w": 200,
                    "purchase_eur": 1000,
                    "life_hours": 5000,
                    "maintenance_eur_h": 0.2,
                }
            },
            "app_settings": {
                "currency": "USD",
                "language": "fr",
                "default_vat": 20,
                "default_labor_eur_h": 18,
                "default_failure_rate": 5,
            },
            "currency_rates": {"rates": {"EUR": 1, "USD": 1.25}},
            "electricity": {"rates": {"Wallonie": 0.3}},
            "manual_tariffs": [{"id": "tariff-a", "price_eur_kwh": 0.4}],
        }

    def test_protected_costs_and_defaults_come_from_saved_settings(self) -> None:
        submitted = {
            "machine_name": "Printer A",
            "machine": {"power_w": 0, "purchase_eur": 0, "life_hours": 1, "maintenance_eur_h": 0},
            "currency": "JPY",
            "exchange_rate": 0.01,
            "language": "en",
            "region": "Wallonie",
            "electricity_rate": 0,
            "labor_eur_h": 0,
            "vat_choice": "default",
            "vat_rate": 0,
            "failure_rate": 0.05,
            "materials": [],
        }

        trusted = prepare_calculation_inputs(submitted, self.state)

        self.assertEqual(trusted["machine"], {
            "power_w": 200,
            "purchase_eur": 1250,
            "life_hours": 5000,
            "maintenance_eur_h": 0.25,
        })
        self.assertEqual(trusted["currency"], "USD")
        self.assertEqual(trusted["exchange_rate"], 1.25)
        self.assertEqual(trusted["language"], "fr")
        self.assertEqual(trusted["labor_eur_h"], 22.5)
        self.assertEqual(trusted["electricity_rate"], 0.375)
        self.assertEqual(trusted["vat_rate"], 0.2)
        self.assertEqual(submitted["machine"]["purchase_eur"], 0)

    def test_only_default_or_zero_vat_can_be_selected(self) -> None:
        inputs = {"machine_name": "Printer A", "region": "Wallonie", "vat_choice": "zero", "materials": []}
        trusted = prepare_calculation_inputs(inputs, self.state)
        self.assertEqual(trusted["vat_rate"], 0)

        inputs["vat_choice"] = "0.01"
        with self.assertRaises(ValueError):
            prepare_calculation_inputs(inputs, self.state)

    def test_saved_quote_vat_is_preserved_when_the_global_default_changes(self) -> None:
        saved = {
            "machine_name": "Printer A", "region": "Wallonie", "quantity": 1,
            "materials": [{"product": "Filament fictif", "model_g": 1000, "price_eur_kg": 100}],
            "failure_rate": 0, "markup_rate": 0, "vat_choice": "saved", "vat_rate": 0.21,
        }
        for default_vat in (20, 0):
            with self.subTest(default_vat=default_vat):
                self.state["app_settings"]["default_vat"] = default_vat
                preserved = prepare_calculation_inputs(saved, self.state, allow_saved_vat=True)
                self.assertEqual(preserved["vat_rate"], 0.21)
                preserved_totals = calculate(preserved)
                self.assertEqual((preserved_totals["sale_ht_total"], preserved_totals["sale_vat_total"], preserved_totals["sale_ttc_total"]), (100.0, 21.0, 121.0))
                explicitly_changed = prepare_calculation_inputs(
                    {**saved, "vat_choice": "default"}, self.state, allow_saved_vat=True,
                )
                self.assertEqual(explicitly_changed["vat_rate"], default_vat / 100)
                changed_totals = calculate(explicitly_changed)
                expected_ttc = 120.0 if default_vat == 20 else 100.0
                self.assertEqual((changed_totals["sale_ht_total"], changed_totals["sale_vat_total"], changed_totals["sale_ttc_total"]), (100.0, expected_ttc - 100.0, expected_ttc))
        with self.assertRaises(ValueError):
            prepare_calculation_inputs(saved, self.state)

    def test_configured_personal_tariff_is_not_taken_from_request(self) -> None:
        inputs = {
            "machine_name": "Printer A",
            "region": "ignored label",
            "tariff_id": "tariff-a",
            "electricity_rate": 0,
            "vat_choice": "default",
            "materials": [],
        }
        trusted = prepare_calculation_inputs(inputs, self.state)
        self.assertEqual(trusted["electricity_rate"], 0.5)

    def test_supported_site_currencies_use_saved_ecb_rate_for_costs(self) -> None:
        rates = {
            "EUR": 1.0,
            "USD": 1.08,
            "GBP": 0.84,
            "CHF": 0.92,
            "CAD": 1.55,
            "AUD": 1.65,
            "JPY": 174.0,
        }
        self.state["currency_rates"]["rates"] = rates
        for currency, rate in rates.items():
            with self.subTest(currency=currency):
                self.state["app_settings"]["currency"] = currency
                trusted = prepare_calculation_inputs(
                    {"machine_name": "Printer A", "region": "Wallonie", "materials": []},
                    self.state,
                )
                self.assertEqual(trusted["currency"], currency)
                self.assertEqual(trusted["exchange_rate"], rate)
                self.assertAlmostEqual(trusted["machine"]["purchase_eur"], 1000 * rate)
                self.assertAlmostEqual(trusted["labor_eur_h"], 18 * rate)
                self.assertAlmostEqual(trusted["electricity_rate"], 0.3 * rate)


    def test_machine_must_be_configured_and_failure_rate_is_bounded(self) -> None:
        with self.assertRaises(ValueError):
            prepare_calculation_inputs({"machine_name": "forged"}, self.state)
        with self.assertRaises(ValueError):
            prepare_calculation_inputs({"machine_name": "Printer A", "failure_rate": 1}, self.state)

    def test_recalculated_price_uses_authoritative_machine_values(self) -> None:
        inputs = prepare_calculation_inputs(
            {
                "machine_name": "Printer A",
                "machine": {"power_w": 0, "purchase_eur": 0, "life_hours": 1, "maintenance_eur_h": 0},
                "region": "Wallonie",
                "hours": 10,
                "vat_choice": "zero",
                "materials": [],
            },
            self.state,
        )
        result = calculate(inputs)
        self.assertEqual(result["electricity"], 0.75)
        self.assertEqual(result["depreciation"], 2.5)
        self.assertEqual(result["maintenance"], 2.5)
        self.assertGreater(result["total"], 0)

    def test_other_fee_quantities_do_not_replace_piece_quantity(self) -> None:
        base = {
            "quantity": 3,
            "materials": [{"product": "Filament fictif", "model_g": 1000, "price_eur_kg": 10}],
            "markup_rate": 0,
            "vat_rate": 0,
        }
        cases = [
            ("one fee", [{"name": "Packaging", "price_eur": 5, "quantity": 1}], 15, 5),
            ("multiple fees", [
                {"name": "Shipping", "price_eur": 2, "quantity": 3},
                {"name": "Packaging", "price_eur": 1, "quantity": 2},
            ], 18, 6),
            ("zero quantity on last fee", [
                {"name": "Shipping", "price_eur": 2, "quantity": 1},
                {"name": "Packaging", "price_eur": 5, "quantity": 0},
            ], 12, 4),
            ("no fees", [], 10, 10 / 3),
        ]
        for label, fees, expected_total, expected_unit in cases:
            with self.subTest(case=label):
                result = calculate({**base, "other_fees": fees})
                self.assertEqual(result["total"], expected_total)
                self.assertAlmostEqual(result["sale_ht_each"], expected_unit, places=2)

    def test_lot_totals_keep_unrounded_unit_price_and_support_legacy_documents(self) -> None:
        inputs = {
            "quantity": 300,
            "materials": [{"product": "Filament fictif", "model_g": 1000, "price_eur_kg": 10}],
            "other_fees": [], "markup_rate": 0, "vat_rate": 0.21, "currency": "EUR",
        }
        result = calculate(inputs)
        self.assertEqual(result["sale_ht_each"], 0.03)
        self.assertEqual(result["sale_ht_total"], 10.0)
        self.assertEqual(result["sale_vat_total"], 2.1)
        self.assertEqual(result["sale_ttc_total"], 12.1)
        self.assertEqual(sale_totals(result, inputs, "EUR"), (10.0, 2.1, 12.1))

        legacy = {key: value for key, value in result.items() if key not in {"sale_ht_total", "sale_vat_total"}}
        self.assertEqual(sale_totals(legacy, inputs, "EUR"), (10.0, 2.1, 12.1))

        zero_vat_inputs = {**inputs, "vat_rate": 0}
        zero_vat_result = calculate(zero_vat_inputs)
        self.assertEqual(sale_totals(zero_vat_result, zero_vat_inputs, "EUR"), (10.0, 0.0, 10.0))


class StockArithmeticTests(unittest.TestCase):
    def test_stock_decimal_accepts_comma_and_dot_but_rejects_malformed_values(self) -> None:
        self.assertEqual(app_main.stock_decimal("0,5", "quantité"), Decimal("0.5"))
        self.assertEqual(app_main.stock_decimal("0.5", "quantité"), Decimal("0.5"))
        self.assertEqual(app_main.stock_decimal("2,50", "coût"), Decimal("2.50"))
        self.assertEqual(app_main.stock_decimal("2.50", "coût"), Decimal("2.50"))
        with self.assertRaises(HTTPException) as raised:
            app_main.stock_decimal("0,5,2", "quantité")
        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("nombre valide", raised.exception.detail)

    def test_document_consumption_is_exact_and_idempotent(self) -> None:
        item_id = "a" * 32
        document_id = "b" * 32
        quote = {
            "id": document_id,
            "number": "RADIS-D-TEST",
            "inputs": {"materials": [{"stock_filament_id": item_id, "model_g": 0.1, "support_g": 0.2}]},
        }

        class FakeCursor:
            def __init__(self, row=None):
                self.row = row

            def fetchone(self):
                return self.row

        class FakeConnection:
            def __init__(self, remaining):
                self.remaining = Decimal(str(remaining))
                self.movements = []
                self.updated = False

            def execute(self, query, params=()):
                if isinstance(query, str) and query.startswith("SELECT 1 FROM radis_stock_movements"):
                    return FakeCursor((1,) if any(row[9] == params[0] for row in self.movements) else None)
                if isinstance(query, str) and query.startswith("SELECT remaining_weight_g"):
                    return FakeCursor((self.remaining, "Test", "PLA", "Black", "SKU-1"))
                if isinstance(query, str) and query.startswith("INSERT INTO radis_stock_movements"):
                    self.movements.append(params)
                    return FakeCursor()
                if not isinstance(query, str):
                    self.remaining = params[0]
                    self.updated = True
                    return FakeCursor()
                raise AssertionError(f"Unexpected query: {query}")

        request = SimpleNamespace(state=SimpleNamespace(user={"username": "fictitious-test"}))
        connection = FakeConnection("0.30")
        with (
            patch.object(app_main, "LOCK", nullcontext()),
            patch.object(app_main, "current_connection", return_value=connection),
            patch.object(app_main, "read_persisted_document", return_value={"id": document_id}),
            patch.object(app_main, "read_quote_file", return_value=quote),
            patch.object(app_main, "audit_event"),
        ):
            result = app_main.consume_stock_for_document({"type": "quote", "id": document_id}, request)
            self.assertEqual(result["consumed_lots"], 1)
            self.assertEqual(connection.remaining, Decimal("0.00"))
            self.assertEqual(len(connection.movements), 1)
            self.assertEqual(connection.movements[0][3], Decimal("-0.3"))
            with self.assertRaises(HTTPException) as raised:
                app_main.consume_stock_for_document({"type": "quote", "id": document_id}, request)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertEqual(len(connection.movements), 1)

        short_connection = FakeConnection("0.29")
        with (
            patch.object(app_main, "LOCK", nullcontext()),
            patch.object(app_main, "current_connection", return_value=short_connection),
            patch.object(app_main, "read_persisted_document", return_value={"id": document_id}),
            patch.object(app_main, "read_quote_file", return_value=quote),
            patch.object(app_main, "audit_event"),
        ):
            with self.assertRaises(HTTPException) as raised:
                app_main.consume_stock_for_document({"type": "quote", "id": document_id}, request)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertEqual(short_connection.remaining, Decimal("0.29"))
            self.assertFalse(short_connection.updated)
            self.assertEqual(short_connection.movements, [])


class BudgetTotalsTests(unittest.TestCase):
    def test_budget_keeps_legacy_lot_totals_and_monthly_payment_state(self) -> None:
        legacy_payload = {
            "currency": "EUR",
            "quote_snapshot": {"inputs": {"quantity": 300, "vat_rate": 0.21}},
            "calculation": {"sale_ttc_total": 12.1, "sale_ht_each": 0.03},
            "invoice_date": "2026-01-15", "due_date": "2026-02-15",
        }
        state = {
            "app_settings": {"time_zone": "Europe/Brussels", "language": "fr", "currency": "EUR"},
            "currency_rates": {"rates": {"EUR": 1}}, "machines": {},
        }

        class FakeCursor:
            def __init__(self, one=None, many=None):
                self.one, self.many = one, many or []

            def fetchone(self):
                return self.one

            def fetchall(self):
                return self.many

        class FakeConnection:
            def __init__(self, status):
                self.status = status
                self.queries = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, query, _params=()):
                self.queries.append(query)
                if "FROM radis_stock_materials" in str(query):
                    return FakeCursor((0,))
                paid = self.status == "paid"
                results = [
                    FakeCursor((0,)),
                    FakeCursor(many=[("EUR", 10 if paid else 0, 0 if paid else 10, 0, 2.1)]),
                    FakeCursor(many=[("2026-01", "EUR", 10 if paid else 0, 0 if paid else 10)]),
                    FakeCursor(many=[]),
                    FakeCursor((1,)),
                    FakeCursor(many=[("RADIS-F-TEST", "Client fictif", self.status, legacy_payload)]),
                    FakeCursor((0,)),
                    FakeCursor(many=[]),
                    FakeCursor(many=[]),
                ]
                return results[len(self.queries) - 1]

        for status in ("unpaid", "paid"):
            with self.subTest(status=status):
                connection = FakeConnection(status)
                with (
                    patch.object(app_main, "read_state", return_value=state),
                    patch.object(app_main, "connect_database", return_value=connection),
                ):
                    result = app_main.get_budget(period_start="2026-01", period_end="2026-01")

                self.assertEqual((result["invoices"][0]["amount_ht"], result["invoices"][0]["vat"]), (10.0, 2.1))
                totals = result["invoice_totals"]["EUR"]
                monthly = result["monthly"]["invoices"]["EUR"]
                if status == "paid":
                    self.assertEqual((totals["paid"], totals["pending"]), (10.0, 0.0))
                    self.assertEqual((monthly["paid"], monthly["pending"]), ([10.0], [0.0]))
                else:
                    self.assertEqual((totals["paid"], totals["pending"]), (0.0, 10.0))
                    self.assertEqual((monthly["paid"], monthly["pending"]), ([0.0], [10.0]))

                cte_sql = connection.queries[1].as_string(None)
                self.assertIn("CASE WHEN gross > 0 AND vat_rate >= 0 THEN gross / (1 + vat_rate) END", cte_sql)
                self.assertLess(cte_sql.index("gross / (1 + vat_rate)"), cte_sql.index("ht_each * quantity"))


class SiteLocaleSettingsTests(unittest.TestCase):
    def test_settings_offer_english_and_all_supported_currencies(self) -> None:
        root = Path(__file__).resolve().parents[1]
        settings_html = (root / "app" / "static" / "settings.html").read_text(encoding="utf-8")
        settings_js = (root / "app" / "static" / "settings.js").read_text(encoding="utf-8")
        for currency in ("EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY"):
            with self.subTest(currency=currency):
                self.assertIn(f'<option value="{currency}">', settings_html)
        self.assertIn('<option value="en">English</option>', settings_html)
        self.assertIn("option.disabled = option.value !== 'EUR' && !settings.currency_rates?.rates?.[option.value]", settings_js)


class AuditFindingRegressionTests(unittest.TestCase):
    def test_document_settings_snapshot_uses_an_explicit_safe_allowlist(self) -> None:
        snapshot = app_main.document_settings_snapshot({
            "quote_title": "Devis fictif", "legal_name": "Société fictive", "payment_iban": "BE00000000000000",
            "oidc_client_secret_encrypted": "secret-oidc", "tigersystem_password_encrypted": "secret-tiger",
            "smtp_password": "secret-smtp", "future_credential": "secret-future",
        })
        self.assertEqual(snapshot, {
            "quote_title": "Devis fictif", "legal_name": "Société fictive", "payment_iban": "BE00000000000000",
        })

    def test_cancelled_invoices_are_not_listed_for_stock_consumption(self) -> None:
        state = {"quotes": [], "invoices": [
            {"id": "a" * 32, "status": "cancelled"},
            {"id": "b" * 32, "status": "unpaid"},
        ]}
        with (
            patch.object(app_main, "read_state", return_value=state),
            patch.object(app_main, "read_invoice_file", return_value={"status": "cancelled"}) as read_invoice,
        ):
            self.assertEqual(app_main.stock_documents(), [])
        read_invoice.assert_called_once_with(state["invoices"][1])

    def test_cancelled_invoice_rejection_happens_before_stock_changes(self) -> None:
        request = SimpleNamespace(state=SimpleNamespace(user={"username": "fictitious-test"}))
        with (
            patch.object(app_main, "LOCK", nullcontext()),
            patch.object(app_main, "read_persisted_document", return_value={"status": "cancelled"}),
            patch.object(app_main, "read_invoice_file") as read_invoice,
            patch.object(app_main, "change_stock") as change_stock,
        ):
            with self.assertRaises(HTTPException) as raised:
                app_main.consume_stock_for_document({"type": "invoice", "id": "c" * 32}, request)
        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("annulée", raised.exception.detail)
        read_invoice.assert_not_called()
        change_stock.assert_not_called()

    def test_archived_tiger_line_requires_reselection_or_explicit_manual_price(self) -> None:
        previous = [{
            "catalog_source": "stock", "format": "TigerSystem", "stock_external_source": "tigersystem",
            "stock_external_id": "spool-1", "stock_label": "Bambu · PLA · Rouge · SKU-1", "product": "PLA",
        }]
        submitted = [{
            "catalog_source": "stock", "stock_external_source": "tigersystem", "stock_external_id": "spool-1",
            "stock_label": "Bambu · PLA · Rouge · SKU-1", "product": "PLA", "model_g": 10,
            "support_g": 0, "price_eur_kg": 20, "price_is_manual": False,
        }]
        with self.assertRaises(HTTPException) as raised:
            app_main.validate_archived_tigersystem_materials(previous, submitted)
        self.assertEqual(raised.exception.status_code, 409)

        manual = {**submitted[0], "price_is_manual": True}
        app_main.validate_archived_tigersystem_materials(previous, [manual])
        self.assertNotIn("stock_external_id", manual)
        self.assertNotIn("stock_external_source", manual)
        self.assertTrue(manual["_preserve_tiger_snapshot"])
        self.assertEqual(manual["format"], "TigerSystem")
        manual_inputs = {"materials": [manual]}
        app_main.canonicalize_stock_materials(manual_inputs, 1)
        self.assertEqual(manual_inputs["materials"][0]["stock_label"], previous[0]["stock_label"])
        self.assertNotIn("_preserve_tiger_snapshot", manual_inputs["materials"][0])
        self.assertNotIn("stock_external_id", manual_inputs["materials"][0])

        selected = {**submitted[0], "stock_filament_id": "tigersystem:spool-2"}
        app_main.validate_archived_tigersystem_materials(previous, [selected])
        self.assertNotIn("stock_external_id", selected)

    def test_tigersystem_quote_material_never_persists_provider_identifier(self) -> None:
        inputs = {"materials": [{
            "stock_filament_id": "tigersystem:spool-1", "model_g": 20, "support_g": 0,
            "price_eur_kg": 12.5,
        }]}
        settings = {"stock_source": "tigersystem", "tigersystem_email": "person@example.test",
                    "tigersystem_password_encrypted": "encrypted"}
        inventory = {"filaments": [{
            "external_source": "tigersystem", "external_id": "spool-1", "remaining_weight_g": 500,
            "purchase_cost_eur": 12.5, "initial_weight_g": 1000, "brand": "Brand", "material": "PLA",
            "color": "Black", "sku": "SKU-1", "product_key": "product-1",
        }]}
        with patch.object(app_main, "read_state", return_value={"app_settings": settings}):
            app_main.canonicalize_stock_materials(
                inputs, 1, tigersystem_inventory=inventory,
                tigersystem_config=("tigersystem", settings["tigersystem_email"], settings["tigersystem_password_encrypted"]),
            )
        line = inputs["materials"][0]
        self.assertEqual(line["format"], "TigerSystem")
        self.assertEqual(line["stock_label"], "Brand · PLA · product-1 · Black · SKU-1")
        self.assertNotIn("stock_filament_id", line)
        self.assertNotIn("stock_external_id", line)
        self.assertNotIn("stock_external_source", line)


class DocumentMigrationTests(unittest.TestCase):
    def test_quote_migration_replaces_old_logo_with_current_site_logo(self) -> None:
        quote = {
            "quote_pdf_version": 3,
            "app_settings": {"logo_url": "/static/logo.svg", "site_title": "RADIS"},
        }

        migrated = app_main.migrate_quote_document(quote, {"logo_url": "/uploads/logo.webp"})

        self.assertEqual(migrated["quote_pdf_version"], 5)
        self.assertEqual(migrated["app_settings"]["logo_url"], "/uploads/logo.webp")
        self.assertEqual(migrated["app_settings"]["site_title"], "RADIS")

    def test_invoice_migration_replaces_old_logo_with_current_site_logo(self) -> None:
        invoice_number = "RADIS-F-2026-000001"
        invoice = {
            "invoice_pdf_version": 5,
            "invoice_number": invoice_number,
            "app_settings": {"logo_url": "/static/logo.svg"},
            "payment_details": {
                "iban": "BE68539007547034",
                "reference": invoice_number,
                "reference_type": "unstructured",
            },
        }

        migrated = app_main.migrate_invoice_document(
            invoice,
            {"logo_url": "/uploads/logo.webp", "payment_iban": "BE68539007547034"},
        )

        self.assertEqual(migrated["invoice_pdf_version"], 7)
        self.assertEqual(migrated["app_settings"]["logo_url"], "/uploads/logo.webp")

    def test_document_maintenance_regenerates_quote_and_archives_previous_pdf(self) -> None:
        with tempfile.TemporaryDirectory(prefix="radis-pdf-migration-") as temporary_dir:
            folder = Path(temporary_dir)
            quote_id = "a" * 32
            pdf_path = folder / f"{quote_id}.pdf"
            json_path = folder / f"{quote_id}.json"
            pdf_path.write_bytes(b"old-pdf")
            json_path.write_text("{}", encoding="utf-8")
            quote = {
                "id": quote_id,
                "number": "RADIS-D-202612-0001",
                "quote_pdf_version": 3,
                "app_settings": {"logo_url": "/static/logo.svg"},
            }
            record = {
                "id": quote_id,
                "number": quote["number"],
                "pdf_path": str(pdf_path),
                "json_path": str(json_path),
                "quote_pdf_version": 3,
            }
            state = {"app_settings": {"logo_url": "/uploads/logo.webp"}, "quotes": [record], "invoices": []}

            with (
                patch.object(app_main, "LOCK", nullcontext()),
                patch.object(app_main, "read_state", return_value=state),
                patch.object(app_main, "read_quote_file", return_value=quote),
                patch.object(app_main, "write_state") as write_state,
                patch.object(app_main, "make_pdf", return_value=b"new-pdf"),
            ):
                result = app_main.migrate_existing_documents()

            self.assertEqual(result["updated_quote_count"], 1)
            self.assertEqual(pdf_path.read_bytes(), b"new-pdf")
            self.assertEqual(pdf_path.with_name(f"{quote_id}-before-v5.pdf").read_bytes(), b"old-pdf")
            migrated_quote = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(migrated_quote["app_settings"]["logo_url"], "/uploads/logo.webp")
            write_state.assert_called_once()

    def test_pdf_renderer_uses_uploaded_site_logo(self) -> None:
        with tempfile.TemporaryDirectory(prefix="radis-logo-render-") as temporary_dir:
            logo_path = Path(temporary_dir) / "logo.webp"
            app_main.Image.new("RGB", (12, 12), color=(10, 90, 130)).save(logo_path, format="WEBP")
            with patch.object(app_main, "UPLOAD_DIR", Path(temporary_dir)):
                logo = app_main.site_logo_flowable({"logo_url": "/uploads/logo.webp"})

        self.assertNotIsInstance(logo, app_main.DefaultSiteLogo)


class XmlAndBootstrapTests(unittest.TestCase):
    def test_ecb_rates_parse_from_small_valid_xml(self) -> None:
        xml = b'''<Envelope xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
          <Cube><Cube time="2026-11-30"><Cube currency="USD" rate="1.15"/></Cube></Cube>
        </Envelope>'''
        result = parse_currency_rates(xml, "https://ecb.example/rates.xml")
        self.assertEqual(result["rates"]["USD"], 1.15)
        self.assertEqual(result["period"], "2026-11-30")

    def test_ecb_parser_rejects_doctypes_and_entities(self) -> None:
        malicious_inputs = (
            b'''<!DOCTYPE root><root/>''',
            b'''<!DOCTYPE root [<!ENTITY x "boom">]><root>&x;</root>''',
        )
        for xml in malicious_inputs:
            with self.subTest(xml=xml), self.assertRaises(DefusedXmlException):
                parse_currency_rates(xml, "https://ecb.example/rates.xml")

    def test_new_admin_requires_a_unique_initial_secret(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("INITIAL_ADMIN_PASSWORD", None)
            with self.assertRaises(RuntimeError):
                initial_admin_password_from_env()

        with patch.dict(os.environ, {"INITIAL_ADMIN_PASSWORD": "short"}):
            with self.assertRaises(RuntimeError):
                initial_admin_password_from_env()

        secret = "an-initial-admin-secret-26"
        with patch.dict(os.environ, {"INITIAL_ADMIN_PASSWORD": secret}):
            self.assertEqual(initial_admin_password_from_env(), secret)


class WebSecurityTests(unittest.TestCase):
    def test_printer_test_uses_saved_label_settings(self) -> None:
        settings = {"favicon_url": "/uploads/favicon.png", "language": "fr"}
        image = object()
        payload = {"format": "description", "printer_ip": "192.168.1.25", "model": "QL-820NWB"}
        with patch.object(app_main, "read_state", return_value={"app_settings": settings}) as read_state, \
             patch.object(app_main, "direct_test_label_image", return_value=(image, "17x54")) as render_label, \
             patch.object(app_main, "send_direct_label_to_printer") as send_label:
            result = app_main.test_label_printer(payload)

        read_state.assert_called_once_with(include_documents=False)
        render_label.assert_called_once_with("description", settings)
        send_label.assert_called_once_with(image, "17x54", "192.168.1.25", "QL-820NWB", ["192.168.1.25"])
        self.assertEqual(result["status"], "sent")

    def test_stock_spool_cost_and_description_are_loaded_from_database(self) -> None:
        class FakeCursor:
            def fetchone(self):
                return ("Bambu", "PLA", "Rouge", "SKU-1", "LOT-1", 25.0, 1000.0)

        class FakeConnection:
            def execute(self, query, params):
                self.query = query
                self.params = params
                return FakeCursor()

        connection = FakeConnection()
        inputs = {"materials": [{
            "stock_filament_id": "a" * 32,
            "price_eur_kg": 0,
            "brand": "forged",
            "product": "forged",
        }]}
        with patch.object(app_main, "current_connection", return_value=connection):
            app_main.canonicalize_stock_materials(inputs, 1.2)

        line = inputs["materials"][0]
        self.assertEqual(line["price_eur_kg"], 30)
        self.assertEqual(line["brand"], "Bambu")
        self.assertEqual(line["product"], "PLA")
        self.assertEqual(line["stock_label"], "Bambu · PLA · Rouge · SKU-1")
        self.assertEqual(connection.params, ("a" * 32,))

    def test_security_headers_include_hsts(self) -> None:
        response = app_main.secure_response(Response("ok"))
        self.assertEqual(response.headers["Strict-Transport-Security"], "max-age=31536000")

    def test_api_body_limit_rejects_large_payload_before_route(self) -> None:
        downstream_called = False
        sent = []

        async def downstream(scope, receive, send):
            nonlocal downstream_called
            downstream_called = True

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        middleware = app_main.UploadSizeLimitMiddleware(downstream)
        scope = {"type": "http", "path": "/api/calculate", "headers": [(b"content-length", b"1048577")]}
        asyncio.run(middleware(scope, receive, send))

        self.assertFalse(downstream_called)
        self.assertEqual(sent[0]["status"], 413)

    def test_api_body_limit_counts_chunked_request_body(self) -> None:
        sent = []

        async def downstream(scope, receive, send):
            while True:
                message = await receive()
                if not message.get("more_body"):
                    return

        async def receive():
            return {"type": "http.request", "body": b"x" * (1024 * 1024 + 1), "more_body": False}

        async def send(message):
            sent.append(message)

        middleware = app_main.UploadSizeLimitMiddleware(downstream)
        scope = {"type": "http", "path": "/api/calculate", "headers": []}
        asyncio.run(middleware(scope, receive, send))

        self.assertEqual(sent[0]["status"], 413)


if __name__ == "__main__":
    unittest.main()

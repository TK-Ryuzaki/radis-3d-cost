from __future__ import annotations

import os
import json
import tempfile
import asyncio
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from defusedxml.common import DefusedXmlException
from starlette.responses import Response

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-security-tests-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app import main as app_main
from app.database import initial_admin_password_from_env
from app.pricing import calculate, prepare_calculation_inputs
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


class DocumentMigrationTests(unittest.TestCase):
    def test_quote_migration_replaces_old_logo_with_current_site_logo(self) -> None:
        quote = {
            "quote_pdf_version": 3,
            "app_settings": {"logo_url": "/static/logo.svg", "site_title": "RADIS"},
        }

        migrated = app_main.migrate_quote_document(quote, {"logo_url": "/uploads/logo.webp"})

        self.assertEqual(migrated["quote_pdf_version"], 4)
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

        self.assertEqual(migrated["invoice_pdf_version"], 6)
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
            self.assertEqual(pdf_path.with_name(f"{quote_id}-before-v4.pdf").read_bytes(), b"old-pdf")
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

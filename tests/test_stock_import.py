from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from unittest.mock import patch

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-stock-import-tests-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app import main
from app.stock_import import RADIS_CSV_FORMAT_VERSION, parse_upload


RADIS_HEADERS = [
    "radis_format_version", "id", "external_source", "external_id", "brand", "material", "color", "sku",
    "initial_weight_g", "remaining_weight_g", "purchase_cost_eur", "location", "lot_code", "notes",
]


class _RowsConnection:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_args, **_kwargs):
        return self

    def fetchall(self):
        return self.rows


class _ConnectionContext:
    def __init__(self, rows):
        self.connection = _RowsConnection(rows)

    def __enter__(self):
        return self.connection

    def __exit__(self, *_args):
        return False


class StockImportTests(unittest.TestCase):
    def test_radis_export_columns_round_trip_by_header_name(self) -> None:
        row = (
            "source-row-1", "Marque fictive", "PETG", "Noir", "SKU-007", 1000, 600, 24.99,
            "20", "5", "Bobine fictive", "fournisseur", "external-007",
        )
        with patch.object(main, "connect_database", return_value=_ConnectionContext([row])):
            exported, _ = main.serialize_stock_filaments("radis")

        records = list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig"))))
        self.assertEqual(list(records[0]), RADIS_HEADERS)
        self.assertEqual(records[0], {
            "radis_format_version": RADIS_CSV_FORMAT_VERSION, "id": "source-row-1",
            "external_source": "fournisseur", "external_id": "external-007",
            "brand": "Marque fictive", "material": "PETG", "color": "Noir", "sku": "SKU-007",
            "initial_weight_g": "1000", "remaining_weight_g": "600", "purchase_cost_eur": "24.99",
            "location": "20", "lot_code": "5", "notes": "Bobine fictive",
        })

        preview = parse_upload("stock.csv", exported, 1000, {"USD": 1.1}, "USD")
        imported = preview["rows"][0]
        self.assertEqual(imported["external_source"], "fournisseur")
        self.assertEqual(imported["external_id"], "external-007")
        self.assertEqual(imported["source_row_id"], "source-row-1")
        self.assertEqual(imported["brand"], "Marque fictive")
        self.assertEqual(imported["material"], "PETG")
        self.assertEqual(imported["color"], "Noir")
        self.assertEqual(imported["sku"], "SKU-007")
        self.assertEqual(imported["initial_weight_g"], 1000)
        self.assertEqual(imported["remaining_weight_g"], 600)
        self.assertEqual(imported["purchase_cost_eur"], 24.99)
        self.assertEqual(imported["location"], "20")
        self.assertEqual(imported["lot_code"], "5")

    def test_plausible_but_misaligned_v065_radis_export_is_rejected_before_preview(self) -> None:
        old_positional_row = [
            "source-row-1", "Marque fictive", "PETG", "Noir", "SKU-007", 1000, 600, 24.99,
            "20", "5", "Bobine fictive", "", "",
        ]
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow([header for header in RADIS_HEADERS if header != "radis_format_version"])
        writer.writerow(old_positional_row)
        with self.assertRaisesRegex(ValueError, "CSV RADIS non versionné"):
            parse_upload("stock-v0.6.5.csv", output.getvalue().encode(), 1000)

    def test_radis_import_requires_valid_weight_bounds_and_price(self) -> None:
        values = [
            RADIS_CSV_FORMAT_VERSION, "source-row-1", "", "", "Marque fictive", "PETG", "Noir", "SKU-007",
            "1000", "1001", "24.99", "Étagère A", "LOT-007", "",
        ]
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(RADIS_HEADERS)
        writer.writerow(values)
        with self.assertRaisesRegex(ValueError, "remaining_weight_g.*poids restant"):
            parse_upload("stock.csv", output.getvalue().encode(), 1000)

    def test_existing_identity_with_changed_stock_is_a_preview_conflict(self) -> None:
        stored = (
            "source-row-1", "Marque fictive", "PETG", "Noir", "SKU-007", 1000, 500, 24.99,
            "Étagère A", "LOT-007", "Bobine fictive", "radis", "source-row-1",
        )
        item = {
            "external_source": "radis", "external_id": "source-row-1", "source_row_id": "source-row-1",
            "brand": "Marque fictive", "material": "PETG", "color": "Noir", "sku": "SKU-007",
            "initial_weight_g": 1000, "remaining_weight_g": 600, "purchase_cost_eur": 24.99,
            "location": "Étagère A", "lot_code": "LOT-007", "notes": "Bobine fictive", "source_line": 2,
        }
        with patch.object(main, "connect_database", return_value=_ConnectionContext([stored])):
            preview = main.inspect_stock_import_preview({"source": "radis", "rows": [item]})
        self.assertEqual(preview["duplicates"], 0)
        self.assertEqual(preview["conflicts"], [{"line": 2, "external_id": "source-row-1", "fields": ["poids restant"]}])

    def test_duplicate_identity_inside_one_file_is_not_imported_twice(self) -> None:
        item = {
            "external_source": "fournisseur-x", "external_id": "vendor-8", "source_row_id": "source-row-1",
            "brand": "Marque fictive", "material": "PETG", "color": "Noir", "sku": "SKU-007",
            "initial_weight_g": 1000, "remaining_weight_g": 600, "purchase_cost_eur": 24.99,
            "location": "Étagère A", "lot_code": "LOT-007", "notes": "Bobine fictive", "source_line": 2,
        }
        duplicate = {**item, "source_line": 3}
        with patch.object(main, "connect_database", return_value=_ConnectionContext([])):
            preview = main.inspect_stock_import_preview({"source": "radis", "rows": [item, duplicate]})
        self.assertEqual(preview["duplicates"], 1)
        self.assertEqual(preview["conflicts"], [])


if __name__ == "__main__":
    unittest.main()

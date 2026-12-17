"""Safe, row-oriented import/export adapters for filament inventory."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import re
import unicodedata
import zipfile
from pathlib import PurePosixPath
from typing import Any

MAX_IMPORT_ROWS = 5_000
MAX_IMPORT_COLUMNS = 100
MAX_XLSX_EXPANDED_BYTES = 50 * 1024 * 1024
RADIS_CSV_FORMAT_VERSION = "2"
RADIS_CSV_SUPPORTED_VERSIONS = {"1", RADIS_CSV_FORMAT_VERSION}
RADIS_CSV_ESCAPE_PREFIX = "~RADIS2~"
RADIS_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def encode_radis_csv_text(value: Any) -> str:
    """Protect spreadsheet formula prefixes with a reversible v2 encoding."""
    text = "" if value is None else str(value)
    if text.startswith(RADIS_CSV_ESCAPE_PREFIX) or text.lstrip().startswith(RADIS_CSV_FORMULA_PREFIXES):
        encoded = base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")
        return RADIS_CSV_ESCAPE_PREFIX + encoded
    return text


def _decode_radis_csv_text(value: Any, version: str, column: str, line: int) -> str:
    text = "" if value is None else str(value)
    if version == RADIS_CSV_FORMAT_VERSION:
        if text.startswith(RADIS_CSV_ESCAPE_PREFIX):
            encoded = text[len(RADIS_CSV_ESCAPE_PREFIX):]
            try:
                raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
                decoded = raw.decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                raise ValueError(f"Ligne {line}, colonne « {column} » : échappement RADIS invalide.") from exc
            if encode_radis_csv_text(decoded) != text:
                raise ValueError(f"Ligne {line}, colonne « {column} » : échappement RADIS non canonique.")
            return decoded
        if text.lstrip().startswith(RADIS_CSV_FORMULA_PREFIXES):
            raise ValueError(f"Ligne {line}, colonne « {column} » : valeur de texte non protégée dans le CSV RADIS version 2.")
        return text

    # Version 1 prefixed dangerous text with an apostrophe. Remove that one
    # prefix when present so existing v1 backups can still be restored.
    if version == "1":
        leading = len(text) - len(text.lstrip())
        if text[leading:leading + 1] == "'" and text[leading + 1:leading + 2] in RADIS_CSV_FORMULA_PREFIXES:
            return text[:leading] + text[leading + 1:]
        return text
    raise ValueError(f"Ligne {line}, colonne « radis_format_version » : version non prise en charge ({version or 'vide'}). Réexportez le fichier depuis la version corrigée.")


def _key(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", text.strip().casefold())


def _number(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = re.sub(r"[^\d,.-]", "", str(value).replace("\u00a0", ""))
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        number = float(text)
        return number if math.isfinite(number) else None
    except ValueError:
        return None


def _strict_number(value: Any, column: str, line: int) -> float:
    text = str(value if value is not None else "").strip().replace("\u00a0", " ")
    if not re.fullmatch(r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?", text):
        raise ValueError(f"Ligne {line}, colonne « {column} » : valeur numérique invalide ({text or 'vide'}).")
    try:
        number = float(text.replace(",", "."))
    except ValueError as exc:
        raise ValueError(f"Ligne {line}, colonne « {column} » : valeur numérique invalide ({text}).") from exc
    if not math.isfinite(number):
        raise ValueError(f"Ligne {line}, colonne « {column} » : la valeur doit être un nombre fini.")
    return number


def _text(value: Any, limit: int) -> str:
    text = "".join(character for character in str(value or "") if ord(character) >= 32 and ord(character) != 127)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _read_rows(filename: str, raw: bytes) -> tuple[list[dict[str, Any]], str]:
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if suffix in {".csv", ".tsv", ".txt"}:
        text = raw.decode("utf-8-sig")
        sample = text[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel_tab if suffix == ".tsv" else csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        if not reader.fieldnames or len(reader.fieldnames) > MAX_IMPORT_COLUMNS:
            raise ValueError("Le fichier ne contient pas d’en-têtes exploitables.")
        normalized_headers = [_key(name) for name in reader.fieldnames]
        if len(normalized_headers) != len(set(normalized_headers)):
            raise ValueError("Le fichier contient des en-têtes de colonnes en double.")
        rows = []
        for row in reader:
            if len(rows) >= MAX_IMPORT_ROWS:
                raise ValueError(f"Le fichier dépasse la limite de {MAX_IMPORT_ROWS} lignes.")
            rows.append(row)
        normalized_header_set = set(normalized_headers)
        if "external_source" in normalized_header_set and "remaining_weight_g" in normalized_header_set:
            if "radis_format_version" not in normalized_header_set:
                raise ValueError("CSV RADIS non versionné ou issu d’une ancienne version : ses colonnes peuvent être décalées. Réexportez le stock depuis la version corrigée avant de l’importer.")
            required_headers = {
                "radis_format_version", "id", "external_source", "external_id", "brand", "material", "color", "sku",
                "initial_weight_g", "remaining_weight_g", "purchase_cost_eur", "location", "lot_code", "notes",
            }
            missing = sorted(required_headers - normalized_header_set)
            if missing:
                raise ValueError("CSV RADIS incomplet : colonnes manquantes : " + ", ".join(missing) + ".")
            if any(None in row or any(value is None for value in row.values()) for row in rows):
                raise ValueError("CSV RADIS invalide : une ligne ne contient pas exactement les valeurs attendues pour ses en-têtes.")
            source = "radis"
        elif normalized_header_set & {"filament_name", "remaining_weight", "vendor_name", "filament_id"}:
            source = "spoolman"
        else:
            source = "inventree"
        return rows, source
    if suffix == ".xlsx":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 256 or sum(entry.file_size for entry in entries) > MAX_XLSX_EXPANDED_BYTES:
                raise ValueError("Le classeur dépasse les limites de sécurité autorisées.")
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException

        try:
            workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except (InvalidFileException, OSError, zipfile.BadZipFile) as exc:
            raise ValueError("Le classeur XLSX est invalide ou illisible.") from exc
        worksheet = workbook[workbook.sheetnames[0]]
        iterator = worksheet.iter_rows(values_only=True)
        headers = next(iterator, None)
        if not headers or len(headers) > MAX_IMPORT_COLUMNS:
            workbook.close()
            raise ValueError("La première feuille ne contient pas d’en-têtes exploitables.")
        keys = [str(value or "").strip() for value in headers]
        rows: list[dict[str, Any]] = []
        for row in iterator:
            if len(rows) >= MAX_IMPORT_ROWS:
                workbook.close()
                raise ValueError(f"Le fichier dépasse la limite de {MAX_IMPORT_ROWS} lignes.")
            rows.append({key: value for key, value in zip(keys, row)})
        workbook.close()
        source = "inventree" if any(_key(name) in {"piece.nom", "piece description", "en stock"} for name in keys) else "spoolman"
        return rows, source
    if suffix == ".json":
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Le fichier JSON est invalide.") from exc
        if isinstance(payload, dict):
            candidates = payload.get("spools") or payload.get("stock_items") or payload.get("items") or payload.get("results")
            filament_map = {str(item.get("id")): item for item in payload.get("filaments", []) if isinstance(item, dict)}
            vendor_map = {str(item.get("id")): item for item in payload.get("vendors", []) if isinstance(item, dict)}
        else:
            candidates = payload
            filament_map, vendor_map = {}, {}
        if not isinstance(candidates, list):
            raise ValueError("Le JSON doit contenir une liste de bobines (spools).")
        if len(candidates) > MAX_IMPORT_ROWS:
            raise ValueError(f"Le fichier dépasse la limite de {MAX_IMPORT_ROWS} lignes.")
        rows = []
        for spool in candidates:
            if not isinstance(spool, dict):
                continue
            filament = spool.get("filament") if isinstance(spool.get("filament"), dict) else filament_map.get(str(spool.get("filament_id")), {})
            vendor = filament.get("vendor") if isinstance(filament.get("vendor"), dict) else vendor_map.get(str(filament.get("vendor_id")), {})
            rows.append({**filament, **spool,
                         "filament_name": filament.get("name") or spool.get("filament_name") or spool.get("name"),
                         "vendor_name": vendor.get("name") or filament.get("vendor_name") or spool.get("vendor_name"),
                         "material": filament.get("material") or spool.get("material"),
                         "color_name": filament.get("color_name") or filament.get("color") or filament.get("color_hex") or spool.get("color_name"),
                         "remaining_weight": spool.get("remaining_weight", spool.get("remaining_weight_g")),
                         "initial_weight": spool.get("initial_weight", spool.get("initial_weight_g")),
                         "lot_nr": spool.get("lot_nr") or spool.get("lot_code"),
                         "location": spool.get("location") or spool.get("location_name"),
                         "price": spool.get("price") or spool.get("purchase_cost_eur"),
                         "currency": spool.get("currency") or spool.get("price_currency") or filament.get("currency") or filament.get("price_currency")})
        return rows, "spoolman"
    raise ValueError("Formats acceptés : CSV, TSV, XLSX ou JSON.")


ALIASES = {
    "id": ("id", "stockitem id", "stock item id", "spool_id", "spool id", "external_id"),
    "radis_format_version": ("radis_format_version",),
    "external_source": ("external_source",),
    "external_id": ("external_id",),
    "source_row_id": ("source_row_id", "radis_id", "id"),
    "product": ("pièce.nom", "piece.nom", "part name", "filament_name", "filament name", "name", "product", "nom"),
    "description": ("pièce.description", "piece.description", "part description", "description", "comment", "notes"),
    "material": ("material", "filament_material", "type de matière", "matière", "type"),
    "brand": ("brand", "manufacturer", "vendor_name", "vendor name", "vendor", "marque"),
    "color": ("color_name", "color name", "color", "colour", "couleur"),
    "sku": ("pièce fournisseur.sku", "piece fournisseur.sku", "part supplier.sku", "sku", "ipn", "part number", "article_number", "article number"),
    "weight_initial": ("initial_weight_g", "initial_weight", "initial weight", "spool_weight", "net weight", "poids initial", "poids initial (g)", "weight_g", "weight"),
    "weight_remaining": ("remaining_weight_g", "remaining_weight", "remaining weight", "measured_weight", "remaining", "poids restant", "poids restant (g)"),
    "price": ("prix d'achat", "purchase price", "purchase_cost_eur", "price", "cost", "acquisition_cost", "purchase cost"),
    "currency": ("devise", "currency", "price_currency", "price currency"),
    "location": ("emplacement.nom", "location.name", "location", "location_name", "emplacement du stock", "emplacement", "storage location"),
    "lot": ("lot_code", "code de lot", "lot_nr", "lot code", "lot", "batch", "numéro de série", "serial number", "serial"),
    "available": ("en stock", "in stock", "available"),
    "archived": ("archived", "archivé", "archive"),
    "quantity": ("quantity", "quantité", "qty", "count"),
}


def _get(row: dict[str, Any], alias: str) -> Any:
    values = {_key(name): value for name, value in row.items()}
    for name in ALIASES[alias]:
        key = _key(name)
        if key in values and values[key] not in (None, ""):
            return values[key]
    return None


def _infer_material(title: str, description: str, explicit: Any) -> tuple[str, str]:
    if explicit:
        material = str(explicit).strip()
        return material, ""
    combined = f"{title} {description}".strip()
    known = ("PETG Basic", "PETG HF", "PETG Translucent", "PLA Basic", "PLA Matte", "PLA Silk", "PLA", "ABS-GF", "ABS", "ASA", "TPU", "PAHT-CF", "PA6-CF", "PC", "PVA", "HIPS")
    for material in known:
        match = re.search(rf"\b{re.escape(material)}\b", combined, re.I)
        if match:
            rest = (title[:match.start()] + " " + title[match.end():]).strip(" -_·")
            return material, re.sub(r"\s+", " ", rest).strip()
    parts = title.split(maxsplit=1)
    return (parts[0] if parts else title or "Inconnu", parts[1] if len(parts) > 1 else "")


def normalize_import_rows(rows: list[dict[str, Any]], source: str, default_weight_g: float, file_sha256: str, currency_rates: dict[str, Any] | None = None, default_currency: str = "EUR") -> dict[str, Any]:
    normalized: list[dict[str, Any]] = []
    skipped_unavailable = 0
    warnings: set[str] = set()
    for index, row in enumerate(rows, start=1):
        line = index + 1
        radis_fields: dict[str, str] | None = None
        radis_version = ""
        if source == "radis":
            radis_version = _text(_get(row, "radis_format_version"), 10)
            if radis_version not in RADIS_CSV_SUPPORTED_VERSIONS:
                raise ValueError(f"Ligne {line}, colonne « radis_format_version » : version non prise en charge ({radis_version or 'vide'}). Réexportez le fichier depuis la version corrigée.")
            radis_columns = {
                "id": "source_row_id", "external_source": "external_source", "external_id": "external_id",
                "brand": "brand", "material": "material", "color": "color", "sku": "sku",
                "location": "location", "lot_code": "lot", "notes": "description",
            }
            radis_fields = {
                output_name: _decode_radis_csv_text(_get(row, input_name), radis_version, input_name, line)
                for output_name, input_name in radis_columns.items()
            }
            if radis_version == RADIS_CSV_FORMAT_VERSION:
                limits = {"id": 240, "external_source": 120, "external_id": 240, "brand": 120,
                          "material": 160, "color": 120, "sku": 120, "location": 120,
                          "lot_code": 120, "notes": 2000}
                for field, limit in limits.items():
                    if len(radis_fields[field]) > limit:
                        raise ValueError(f"Ligne {line}, colonne « {field} » : la valeur dépasse {limit} caractères.")
            row = {**row, **{input_name: radis_fields[output_name]
                             for output_name, input_name in radis_columns.items()}}
        available = _get(row, "available")
        if available is not None and (_key(available) in {"false", "0", "no", "non", "archived", "inactive"}):
            skipped_unavailable += 1
            continue
        archived = _get(row, "archived")
        if archived is not None and _key(archived) in {"true", "1", "yes", "oui"}:
            skipped_unavailable += 1
            continue
        product = _text(_get(row, "product"), 500)
        description = _text(_get(row, "description"), 2000)
        explicit_material = _text(_get(row, "material"), 160)
        material, inferred_color = _infer_material(product, description, explicit_material)
        color = _text(_get(row, "color") or inferred_color, 120)
        brand = _text(_get(row, "brand"), 120)
        if not brand:
            brand_match = re.search(r"\b(Bambu\s*Lab|BambuLab|SUNLU|eSUN|Polymaker|Prusament|ColorFabb|Overture)\b", description, re.I)
            brand = re.sub(r"\s+", " ", brand_match.group(1)) if brand_match else ("InvenTree" if source == "inventree" else "")
        if source == "inventree" and not product:
            product = description
        if not product and not material:
            continue
        source_row_id = _text(_get(row, "source_row_id"), 240) if source == "radis" else ""
        row_external_source = _text(_get(row, "external_source"), 120) if source == "radis" else ""
        row_external_id = _text(_get(row, "external_id"), 240) if source == "radis" else ""
        if source == "radis":
            if not source_row_id:
                raise ValueError(f"Ligne {line}, colonne « id » : identifiant RADIS manquant.")
            if bool(row_external_source) != bool(row_external_id):
                raise ValueError(f"Ligne {line} : external_source et external_id doivent être tous deux renseignés ou tous deux vides.")
            if not explicit_material:
                raise ValueError(f"Ligne {line}, colonne « material » : matière manquante.")
            raw_initial = _strict_number(_get(row, "weight_initial"), "initial_weight_g", line)
            raw_remaining = _strict_number(_get(row, "weight_remaining"), "remaining_weight_g", line)
            price = _strict_number(_get(row, "price"), "purchase_cost_eur", line)
            if raw_initial <= 0:
                raise ValueError(f"Ligne {line}, colonne « initial_weight_g » : le poids doit être supérieur à zéro.")
            if raw_remaining < 0 or raw_remaining > raw_initial:
                raise ValueError(f"Ligne {line}, colonne « remaining_weight_g » : le poids restant doit être compris entre 0 et le poids initial.")
            if price < 0:
                raise ValueError(f"Ligne {line}, colonne « purchase_cost_eur » : le prix ne peut pas être négatif.")
        else:
            raw_initial = _number(_get(row, "weight_initial"))
        if not raw_initial:
            weight_match = re.search(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*(kg|g)\b", f"{product} {description}", re.I)
            if weight_match:
                raw_initial = float(weight_match.group(1).replace(",", ".")) * (1000 if weight_match.group(2).lower() == "kg" else 1)
        if raw_initial and raw_initial > 100_000:
            raise ValueError("Un poids de bobine dépasse 100 000 g; corrigez la valeur avant l’import.")
        initial = raw_initial if raw_initial and raw_initial > 0 else default_weight_g
        if source != "radis":
            raw_remaining = _number(_get(row, "weight_remaining"))
        remaining = round(raw_remaining if source == "radis" else max(0, min(raw_remaining if raw_remaining is not None else initial, initial)), 2)
        if not raw_initial or raw_initial <= 0:
            warnings.add(f"Poids absent pour certaines lignes : {default_weight_g:g} g utilisé par défaut.")
        if source != "radis":
            price = _number(_get(row, "price")) or 0
        currency = "EUR" if source == "radis" else _text(_get(row, "currency") or default_currency or "EUR", 6).upper()
        price_note = ""
        if currency and currency != "EUR":
            rate = _number((currency_rates or {}).get(currency))
            if rate and rate > 0:
                price = price / rate
                warnings.add(f"Les prix en {currency} ont été convertis en EUR avec le dernier taux BCE enregistré.")
            else:
                price_note = f"Prix d’origine : {price:g} {currency}; taux de conversion indisponible."
                price = 0
                warnings.add(f"Les prix en {currency} n’ont pas été convertis faute de taux BCE; leur coût est laissé à 0 € et le montant d’origine est conservé en note.")
        if price > 1_000_000:
            raise ValueError("Un prix dépasse 1 000 000 EUR; corrigez la valeur avant l’import.")
        price = max(0, price)
        raw_quantity = _number(_get(row, "quantity"))
        if raw_quantity is not None and raw_quantity <= 0:
            skipped_unavailable += 1
            continue
        if raw_quantity is not None and not raw_quantity.is_integer():
            warnings.add("Certaines quantités ne sont pas des nombres entiers; ces lignes sont importées comme une bobine chacune.")
            quantity = 1
        else:
            quantity = int(raw_quantity if raw_quantity is not None else 1)
        if quantity > 100:
            raise ValueError("Une ligne dépasse 100 bobines; réduisez la quantité avant l’import.")
        if len(normalized) + quantity > MAX_IMPORT_ROWS:
            raise ValueError(f"L’import dépasse la limite de {MAX_IMPORT_ROWS} bobines après décomposition des quantités.")
        external_id = row_external_id if source == "radis" else _text(_get(row, "id"), 240)
        if not external_id and source != "radis":
            warnings.add("Certaines lignes n’ont pas d’identifiant source; la détection des doublons dépendra du fichier exact et de son ordre.")
        location = _text(_get(row, "location"), 120)
        lot = _text(_get(row, "lot"), 120)
        sku = _text(_get(row, "sku"), 120)
        if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION:
            brand = radis_fields["brand"]
            material = radis_fields["material"]
            color = radis_fields["color"]
            sku = radis_fields["sku"]
            location = radis_fields["location"]
            lot = radis_fields["lot_code"]
        for unit_index in range(quantity):
            unit_source_id = source_row_id if source == "radis" else ""
            unit_external_source = row_external_source if source == "radis" and row_external_source else ("radis" if source == "radis" else source)
            unit_external_id = external_id if quantity == 1 else f"{external_id}#{unit_index + 1}" if external_id else ""
            if source == "radis" and not unit_external_id:
                unit_external_id = unit_source_id
            if not unit_external_id:
                # A row position keeps identical spools distinct while making the same upload idempotent.
                unit_external_id = hashlib.sha256(f"{file_sha256}:{index}:{unit_index}".encode()).hexdigest()
            normalized.append({
                "external_source": unit_external_source,
                "external_id": unit_external_id,
                "source_row_id": unit_source_id,
                "source_line": line,
                "brand": brand if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else brand[:120],
                "material": material if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else material[:160],
                "color": color if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else color[:120],
                "product_key": sku[:120], "sku": sku[:120], "initial_weight_g": round(initial, 2),
                "remaining_weight_g": round(remaining, 2), "purchase_cost_eur": round(price, 2),
                "location": location if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else location[:120],
                "lot_code": lot if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else (lot or (unit_external_id if source == "inventree" else ""))[:120],
                "notes": radis_fields["notes"] if radis_fields is not None and radis_version == RADIS_CSV_FORMAT_VERSION else " · ".join(part for part in (description, price_note) if part)[:2000],
            })
        if quantity > 1:
            warnings.add("Les quantités supérieures à 1 ont été décomposées en bobines individuelles; chaque unité garde un identifiant séparé.")
        if raw_remaining is None and source == "inventree":
            warnings.add("InvenTree ne donne pas toujours le poids restant; la bobine est importée comme pleine.")
    if len(normalized) > MAX_IMPORT_ROWS:
        raise ValueError(f"L’import dépasse la limite de {MAX_IMPORT_ROWS} bobines après décomposition des quantités.")
    if not normalized:
        raise ValueError("Aucune bobine exploitable n’a été trouvée dans le fichier.")
    return {"source": source, "rows": normalized, "row_count": len(rows), "spool_count": len(normalized),
            "skipped_unavailable": skipped_unavailable, "warnings": sorted(warnings),
            "sample": normalized[:8]}


def parse_upload(filename: str, raw: bytes, default_weight_g: float, currency_rates: dict[str, Any] | None = None, default_currency: str = "EUR") -> dict[str, Any]:
    rows, source = _read_rows(filename, raw)
    return normalize_import_rows(rows, source, default_weight_g, hashlib.sha256(raw).hexdigest(), currency_rates, default_currency)

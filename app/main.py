from __future__ import annotations

import json
import csv
import base64
import io
import logging
import math
import os
import re
import smtplib
import shutil
import tempfile
import zipfile
import warnings
import hashlib
import ipaddress
import secrets
import unicodedata
import anyio
import urllib.error
import urllib.request
from copy import deepcopy
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg import sql as pg_sql
from psycopg.errors import UniqueViolation
from starlette.middleware.sessions import SessionMiddleware
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
import qrcode
import reportlab
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.graphics.barcode.code128 import Code128
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.graphics import renderPDF
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import Flowable, Image as PDFImage, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .pricing import calculate, prepare_calculation_inputs, sale_totals
from .database import CURRENT_SCHEMA_VERSION, DatabaseLock, connect_database, current_connection, initialize_database, read_persisted_document, read_persisted_state, write_persisted_state
from .jobs import (IdempotencyConflict, IdempotencyExpired, IdempotencyPending,
                   background_job_history, background_job_status, enqueue_background_task,
                   enqueue_idempotent_background_task, find_idempotent_background_job,
                   redis_connection, retry_background_job)
from .sources import (CatalogRateLimitedError, catalog_rate_limit_delay, discover_catalog_sources,
                      normalize_esun_url, now_iso, refresh_catalog_source, refresh_creg,
                      refresh_currency_rates, validate_catalog_url)
from .auth import (authenticate_and_create_session, audit_event, authentik_user,
                   current_auth_context, external_login_profile, local_users, normalize_roles, normalize_username,
                   record_external_login, revoke_session)
from .passwords import hash_password, verify_password
from .sso import normalize_oidc_fqdn, oidc_client, oidc_identity
from .stock_import import RADIS_CSV_FORMAT_VERSION, encode_radis_csv_text, parse_upload
from .tigersystem import (
    TigerSystemError,
    clear_cached_credentials as clear_tigersystem_credentials,
    clear_cache as clear_tigersystem_cache,
    read_inventory as read_tigersystem_inventory,
)
from .releases import PUBLIC_LICENSE_URL, public_release_url, read_public_release_cache, _version_tuple
from redis import Redis

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
STATE_FILE = DATA_DIR / "state.json"
SMTP_SETTINGS_FILE = DATA_DIR / "smtp-settings.json"
SMTP_ENCRYPTION_KEY_FILE = Path(os.getenv("SMTP_ENCRYPTION_KEY_FILE", str(DATA_DIR / ".smtp-encryption.key")))
QUOTE_DIR = Path(os.getenv("QUOTE_DIR", "/devis"))
UPLOAD_DIR = DATA_DIR / "uploads"
MAX_IMAGE_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_MACHINE_INVOICE_BYTES = 10 * 1024 * 1024
MAX_STOCK_IMPORT_BYTES = 10 * 1024 * 1024
MAX_BULK_STOCK_DELETE = 5_000
MAX_BULK_LABEL_PRINT = 200
MAX_IMAGE_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
INVOICE_PDF_VERSION = 7
QUOTE_PDF_VERSION = 5


class UploadBodyTooLarge(Exception):
    pass


class UploadSizeLimitMiddleware:
    """Bound upload and public JSON bodies before Starlette parses them."""
    def __init__(self, app: Any) -> None:
        self.app = app
        self.asset_limit = MAX_IMAGE_UPLOAD_BYTES + 64 * 1024
        self.invoice_limit = MAX_MACHINE_INVOICE_BYTES + 64 * 1024
        self.stock_import_limit = MAX_STOCK_IMPORT_BYTES + 64 * 1024
        self.public_json_limit = 16 * 1024
        self.api_json_limit = 1024 * 1024

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if path.startswith("/api/settings/assets/"):
            limit = self.asset_limit
        elif path == "/api/settings/machine-invoice":
            limit = self.invoice_limit
        elif path == "/api/stock/filaments/import":
            limit = self.stock_import_limit
        elif path == "/api/auth/login" or path.startswith("/api/guest/"):
            limit = self.public_json_limit
        elif path.startswith("/api/"):
            limit = self.api_json_limit
        else:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = 0
        if declared > limit:
            message = "Requête trop volumineuse." if limit in {self.public_json_limit, self.api_json_limit} else "Le fichier dépasse la taille maximale autorisée."
            await JSONResponse(status_code=413, content={"detail": message})(scope, receive, send)
            return
        received = 0

        async def limited_receive() -> dict[str, Any]:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise UploadBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except UploadBodyTooLarge:
            message = "Requête trop volumineuse." if limit in {self.public_json_limit, self.api_json_limit} else "Le fichier dépasse la taille maximale autorisée."
            await JSONResponse(status_code=413, content={"detail": message})(scope, receive, send)
LOCK = DatabaseLock()
LOGGER = logging.getLogger(__name__)
MACHINES: dict[str, dict[str, float]] = {}


def app_timezone(app_settings: dict[str, Any] | None = None) -> ZoneInfo:
    settings = app_settings or read_state(include_documents=False).get("app_settings", {})
    name = str(settings.get("time_zone") or "Europe/Brussels").strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        LOGGER.error("Fuseau horaire invalide en stockage: %s; repli sur Europe/Brussels", name)
        return ZoneInfo("Europe/Brussels")


def normalize_external_site_url(value: Any, site_name: str) -> str:
    error = f"L’URL {site_name} doit être une adresse HTTP ou HTTPS valide, sans identifiants."
    if value is not None and not isinstance(value, str):
        raise ValueError(error)
    url = (value or "").strip()
    if not url:
        return ""
    if len(url) > 2048 or any(character.isspace() or ord(character) < 32 for character in url) or "\\" in url:
        raise ValueError(error)
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(error) from exc
    if (parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or (parsed.netloc.endswith(":") and port is None)):
        raise ValueError(error)
    return url


def normalize_manyfold_url(value: Any) -> str:
    return normalize_external_site_url(value, "Manyfold")


def seed_state() -> dict[str, Any]:
    return {
        "machines": {},
        "app_settings": {
            "quote_title": "Devis — Impression 3D", "quote_prefix": "RADIS",
            "invoice_title": "Facture — Impression 3D", "invoice_prefix": "RADIS-F",
            "payment_terms_days": 30, "payment_iban": "", "legal_name": "",
            "company_country": "", "vat_regime": "standard",
            "legal_address": "", "legal_vat_number": "", "contact_email": "",
            "contact_phone": "", "contact_website": "", "public_base_url": "",
            "guest_link_days": 90, "default_vat": 0, "default_labor_eur_h": 0,
            "default_failure_rate": 0, "custom_fee_templates": [], "default_validity": "30 jours",
            "electricity_default_region": "", "electricity_personal_rate_eur_kwh": None,
            "site_title": "RADIS Laboratory", "page_title": "Calculateur impression 3D",
            "manyfold_url": "", "manyfold_button_enabled": False,
            "tigerstudio_url": "https://studio.tigersystem.io/", "tigerstudio_button_enabled": True,
            "logo_url": "/static/logo.svg", "favicon_url": "/static/favicon.svg",
            "currency": "EUR", "language": "fr", "time_zone": "Europe/Brussels",
            "ui_font_body_px": 16, "ui_font_small_px": 11, "ui_font_table_px": 10,
            "ui_font_title_px": 26, "ui_content_width_px": 1460, "ui_density": "standard",
            "auth_provider": "local", "authentik_trusted_proxy_cidrs": [],
            "authentik_username_header": "X-authentik-username", "authentik_groups_header": "X-authentik-groups",
            "authentik_admin_group": "Admin", "authentik_quotes_group": "Devis",
            "authentik_billing_group": "Facturation", "authentik_stock_group": "GestionStock",
            "authentik_budget_group": "Budget", "oidc_well_known_url": "", "oidc_client_id": "",
            "oidc_fqdn": "",
            "oidc_client_secret_encrypted": "", "oidc_groups_claim": "groups", "oidc_admin_group": "Admin",
            "oidc_quotes_group": "Devis", "oidc_billing_group": "Facturation",
            "oidc_stock_group": "GestionStock", "oidc_budget_group": "Budget",
            "oidc_scope": "openid email groups", "local_admin_fallback_enabled": True,
            "local_admin_ip_restriction_enabled": False, "local_admin_allowed_cidrs": [],
            "stock_source": "local", "tigersystem_email": "", "tigersystem_password_encrypted": "",
            "tigersystem_material_vat_enabled": False, "tigersystem_material_vat_rate": 21,
            "stock_qr_label_mm": 24, "stock_label_width_mm": 54, "stock_label_height_mm": 17,
            "stock_label_printer_name": "",
            "stock_round_printer_enabled": False, "stock_round_printer_ip": "",
            "stock_round_printer_model": "QL-820NWB",
            "stock_description_printer_enabled": False, "stock_description_printer_ip": "",
            "stock_description_printer_model": "QL-820NWB",
            "notifications_stock_enabled": True, "notifications_overdue_enabled": True,
            "notification_email_enabled": False, "notification_recipients": [],
            "notification_frequency": "daily", "notification_weekday": 0,
            "notification_weekdays": [0], "notification_time": "08:00",
        },
        "currency_rates": {
            "base": "EUR", "rates": {"EUR": 1.0}, "status": "pending",
            "source": "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml",
        },
        "catalog_sources": [{
            "id": "bambu-eu", "name": "Bambu Lab EU",
            "url": os.getenv("BAMBU_COLLECTION_URL", "https://bambulab-eu.myshopify.com/en-be/collections/bambu-lab-3d-printer-filament"),
            "enabled": True, "currency": "EUR", "region": "Europe",
        }],
        "manual_tariffs": [], "catalog": [],
        "catalog_sync": {"status": "pending", "message": "Aucun prix de filament chargé. Actualisez les catalogues pour récupérer les tarifs courants.", "fetched_at": None},
        "electricity": {
            "rates": {}, "annual_bill_eur": {}, "period": "",
            "source": "https://www.creg.be/fr/professionnels/fonctionnement-et-monitoring-du-marche/tableau-de-bord",
            "fetched_at": None, "status": "pending",
        },
        "refresh_log": [], "quotes": [], "invoices": [], "quote_sequences": {}, "next_invoice_sequence": 1,
    }


def write_state(state: dict[str, Any]) -> None:
    write_persisted_state(state)


def read_state(include_documents: bool = True) -> dict[str, Any]:
    try:
        state = read_persisted_state(include_documents=include_documents)
        defaults = seed_state()
        for key, value in defaults.items():
            if not include_documents and key in {"quotes", "invoices"}:
                continue
            state.setdefault(key, value)
        stored_app_settings = dict(state.get("app_settings", {}))
        legacy_printer_ip = str(stored_app_settings.get("stock_brother_printer_ip") or "").strip()
        legacy_printer_enabled = stored_app_settings.get("stock_direct_print_enabled") is True
        legacy_printer_model = stored_app_settings.get("stock_brother_printer_model", "QL-820NWB")
        if legacy_printer_ip:
            for label_kind in ("round", "description"):
                stored_app_settings.setdefault(f"stock_{label_kind}_printer_ip", legacy_printer_ip)
                stored_app_settings.setdefault(f"stock_{label_kind}_printer_model", legacy_printer_model)
                stored_app_settings.setdefault(f"stock_{label_kind}_printer_enabled", legacy_printer_enabled)
        for legacy_key in ("stock_direct_print_enabled", "stock_brother_printer_ip", "stock_brother_printer_model"):
            stored_app_settings.pop(legacy_key, None)
        state["app_settings"] = {**defaults["app_settings"], **stored_app_settings}
        if state["app_settings"].get("logo_url") not in {"/static/logo.svg", "/uploads/logo.webp"}:
            state["app_settings"]["logo_url"] = "/static/logo.svg"
        if state["app_settings"].get("favicon_url") not in {"/static/favicon.svg", "/uploads/favicon.png"}:
            state["app_settings"]["favicon_url"] = "/static/favicon.svg"
        return state
    except Exception as exc:
        LOGGER.exception("Lecture de l’état PostgreSQL impossible")
        raise RuntimeError("La base PostgreSQL est indisponible.") from exc


def document_settings_snapshot(settings: dict[str, Any]) -> dict[str, Any]:
    """Keep only PDF and document-history settings in saved documents."""
    document_keys = {
        "quote_title", "invoice_title", "legal_name", "legal_address", "legal_vat_number",
        "company_country", "vat_regime", "payment_iban", "contact_email", "contact_phone",
        "contact_website", "logo_url", "guest_link_days", "language", "site_title", "page_title",
        # Non-sensitive values retained for historical quote settings and display.
        "default_validity", "currency", "default_labor_eur_h", "electricity_personal_rate_eur_kwh",
    }
    return {key: value for key, value in settings.items() if key in document_keys}


def smtp_fernet() -> Fernet:
    configured_key = os.getenv("SMTP_ENCRYPTION_KEY", "").strip()
    if configured_key:
        key = configured_key.encode("ascii")
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            key = SMTP_ENCRYPTION_KEY_FILE.read_bytes().strip()
            if not os.getenv("SMTP_ENCRYPTION_KEY_FILE"):
                os.chmod(SMTP_ENCRYPTION_KEY_FILE, 0o600)
        except FileNotFoundError:
            if os.getenv("SMTP_ENCRYPTION_KEY_FILE") and SMTP_ENCRYPTION_KEY_FILE != DATA_DIR / ".smtp-encryption.key":
                raise RuntimeError(f"La clé SMTP configurée est introuvable: {SMTP_ENCRYPTION_KEY_FILE}")
            generated = Fernet.generate_key()
            try:
                fd = os.open(SMTP_ENCRYPTION_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                key = SMTP_ENCRYPTION_KEY_FILE.read_bytes().strip()
            else:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(generated)
                key = generated
    try:
        return Fernet(key)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("La clé de chiffrement SMTP est invalide; utilisez une clé Fernet valide.") from exc


def write_smtp_settings(config: dict[str, Any]) -> None:
    stored = dict(config)
    password = str(stored.pop("password", ""))
    username = str(stored.pop("username", ""))
    stored.pop("password_encrypted", None)
    stored.pop("username_encrypted", None)
    stored["password_encrypted"] = "fernet:v1:" + smtp_fernet().encrypt(password.encode("utf-8")).decode("ascii") if password else ""
    stored["username_encrypted"] = "fernet:v1:" + smtp_fernet().encrypt(username.encode("utf-8")).decode("ascii") if username else ""
    SMTP_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = SMTP_SETTINGS_FILE.with_suffix(".tmp")
    fd = os.open(temp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(stored, ensure_ascii=False, indent=2))
    temp_file.replace(SMTP_SETTINGS_FILE)


def read_smtp_settings() -> dict[str, Any]:
    defaults = {"host": "", "port": 587, "security": "starttls", "username": "", "sender_email": "", "sender_name": "", "password": ""}
    try:
        saved = json.loads(SMTP_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return defaults
    config = {**defaults, **saved}
    for key in ("username", "password"):
        encrypted = saved.get(f"{key}_encrypted", "")
        if encrypted:
            if not encrypted.startswith("fernet:v1:"):
                raise RuntimeError(f"Le format chiffré du champ SMTP {key} n’est pas reconnu.")
            try:
                config[key] = smtp_fernet().decrypt(encrypted.removeprefix("fernet:v1:").encode("ascii")).decode("utf-8")
            except (InvalidToken, UnicodeDecodeError) as exc:
                raise RuntimeError(f"Impossible de déchiffrer le champ SMTP {key}. Vérifiez que la clé d’origine est disponible.") from exc
    if (saved.get("username") and not saved.get("username_encrypted")) or (saved.get("password") and not saved.get("password_encrypted")):
        # Migrate existing installations away from the former plaintext field.
        write_smtp_settings(config)
    return config


def public_smtp_settings() -> dict[str, Any]:
    config = read_smtp_settings()
    return {key: config[key] for key in ("host", "port", "security", "username", "sender_email", "sender_name")} | {"password_saved": bool(config.get("password"))}


def save_smtp_settings(payload: dict[str, Any]) -> None:
    config = read_smtp_settings()
    for key in ("host", "port", "security", "username", "sender_email", "sender_name"):
        config[key] = payload.get(key, config[key])
    if payload.get("password"):
        config["password"] = payload["password"]
    if payload.get("clear_password"):
        config["password"] = ""
    write_smtp_settings(config)


class SMTPDeliveryUncertain(RuntimeError):
    """The SMTP server may have accepted the message, but did not confirm it."""


def smtp_send(message: EmailMessage, config: dict[str, Any]) -> None:
    host, port = str(config.get("host", "")).strip(), int(config.get("port", 0) or 0)
    security = config.get("security", "starttls")
    if not host or not 1 <= port <= 65535 or security not in {"starttls", "ssl", "none"}:
        raise ValueError("Configurez une adresse de serveur, un port et un mode de sécurité SMTP valides.")
    timeout = 20
    delivery_attempted = False
    try:
        if security == "ssl":
            connection = smtplib.SMTP_SSL(host, port, timeout=timeout)
        else:
            connection = smtplib.SMTP(host, port, timeout=timeout)
        with connection as smtp:
            smtp.ehlo()
            if security == "starttls":
                smtp.starttls()
                smtp.ehlo()
            if config.get("username"):
                smtp.login(config["username"], config.get("password", ""))
            delivery_attempted = True
            refused = smtp.send_message(message)
            if refused:
                # With BCC digests, some recipients may already have accepted the
                # message even when another recipient was refused.
                raise SMTPDeliveryUncertain("Le serveur SMTP a refusé ou accepté partiellement les destinataires.")
    except SMTPDeliveryUncertain:
        raise
    except (OSError, smtplib.SMTPException) as exc:
        if delivery_attempted and not isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError)):
            raise SMTPDeliveryUncertain("Le serveur SMTP n’a pas confirmé l’envoi; vérifiez la boîte d’envoi avant toute relance.") from exc
        raise


def valid_email(value: str) -> bool:
    return "\r" not in value and "\n" not in value and parseaddr(value)[1] == value.strip() and "@" in value


def normalize_iban(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def valid_iban(value: Any) -> bool:
    iban = normalize_iban(value)
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        return False
    rearranged = iban[4:] + iban[:4]
    remainder = 0
    for character in rearranged:
        digits = str(ord(character) - 55) if character.isalpha() else character
        for digit in digits:
            remainder = (remainder * 10 + int(digit)) % 97
    return remainder == 1


def format_iban(value: Any) -> str:
    iban = normalize_iban(value)
    return " ".join(iban[index:index + 4] for index in range(0, len(iban), 4))


def vat_rule_date(value: Any) -> date | None:
    """Parse the effective date saved with a quote or invoice for VAT-law wording."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw[:10], pattern).date()
        except ValueError:
            continue
    return None


def vat_regime_mention(company_country: str, vat_regime: str, effective_date: Any = None, language: str = "fr") -> str:
    """Return the supported domestic small-business exemption wording."""
    english = language == "en"
    if company_country == "BE" and vat_regime == "be_small_business":
        return "Special small-business exemption scheme (Article 56bis of the Belgian VAT Code)" if english else "Régime particulier de franchise des petites entreprises (art. 56bis du Code de la TVA)"
    if company_country == "FR" and vat_regime == "fr_franchise_base":
        if (vat_rule_date(effective_date) or date.today()) >= date(2027, 1, 1):
            return "VAT not applicable — small-business exemption scheme (CIBS Article L. 233-21)" if english else "TVA non applicable — entreprise franchisée au titre du CIBS (art. L. 233-21)"
        return "VAT not applicable, Article 293 B of the French General Tax Code" if english else "TVA non applicable, art. 293 B du code général des impôts"
    return ""


def invoice_zero_vat_mention(company_country: str, treatment: str, custom_mention: str = "", effective_date: Any = None, language: str = "fr") -> str:
    """Build an invoice note for the selected, zero-rated tax treatment."""
    french_2027 = company_country == "FR" and (vat_rule_date(effective_date) or date.today()) >= date(2027, 1, 1)
    english = language == "en"
    if treatment == "reverse_charge":
        return "Reverse charge" if english else "Autoliquidation"
    if treatment == "intra_eu_goods":
        if company_country == "BE":
            return "VAT exempt — intra-Community supply of goods, Article 39bis of the Belgian VAT Code" if english else "Exonération de TVA — livraison intracommunautaire, art. 39bis du Code de la TVA"
        if company_country == "FR":
            if french_2027:
                return "VAT exempt — intra-EU supply of goods (CIBS Articles L. 213-12(1) and L. 213-13)" if english else "Exonération de TVA — livraison intra-européenne de biens (art. L. 213-12, 1°, et L. 213-13 du CIBS)"
            return "VAT exempt — intra-Community supply of goods, Article 262 ter I of the French CGI" if english else "Exonération de TVA — livraison intracommunautaire, art. 262 ter I du CGI"
    if treatment == "export_goods":
        if company_country == "BE":
            return "VAT exempt — export, Article 39, § 1, 1°, of the Belgian VAT Code" if english else "Exonération de TVA — exportation, art. 39, § 1, 1°, du Code de la TVA"
        if company_country == "FR":
            if french_2027:
                return "VAT exempt — export of goods (CIBS Articles L. 213-12(2) and L. 213-14)" if english else "Exonération de TVA — exportation de biens (art. L. 213-12, 2°, et L. 213-14 du CIBS)"
            return "VAT exempt — export, Article 262 I of the French CGI" if english else "Exonération de TVA — exportation, art. 262 I du CGI"
    if treatment == "non_eu_b2b_services":
        if company_country == "BE":
            return "VAT not due in Belgium — B2B service located where the customer is established (Article 21, § 2, Belgian VAT Code)" if english else "TVA non due en Belgique — prestation B2B localisée chez le preneur, art. 21, § 2, du Code de la TVA"
        if company_country == "FR":
            if french_2027:
                return "VAT not due in France — B2B service located where the customer is established outside France" if english else "TVA non due en France — prestation B2B localisée chez le preneur hors de France"
            return "VAT not applicable — B2B service supplied outside France, Article 259, 1° of the French CGI" if english else "TVA non applicable — prestation B2B située hors de France, art. 259, 1° du CGI"
    if treatment == "other":
        return " ".join(str(custom_mention or "").split())
    return ""


def invoice_payment_details(invoice: dict[str, Any]) -> dict[str, Any]:
    details = invoice.get("payment_details")
    return details if isinstance(details, dict) else {}


def refresh_sources(source_ids: list[str] | None = None,
                   refresh_shared: bool | None = None) -> dict[str, Any]:
    refresh_shared = source_ids is None if refresh_shared is None else bool(refresh_shared)
    with LOCK:
        state = read_state(include_documents=False)
        saved_currency_rates = state.get("currency_rates", {}).get("rates", {"EUR": 1})
        sources = [dict(source) for source in state.get("catalog_sources", seed_state()["catalog_sources"])]
        for source in sources:
            source["url"] = normalize_esun_url(source.get("url", "")) if source.get("url") else source.get("url", "")
        selected_ids = {str(source.get("id", source.get("name", "catalogue"))) for source in sources} if source_ids is None else {str(item) for item in source_ids}
        target_sources = [source for source in sources if str(source.get("id", source.get("name", "catalogue"))) in selected_ids]
        state["catalog_sources"] = sources
        started_at = now_iso()
        log_id = uuid4().hex
        state.setdefault("refresh_log", []).insert(
            0, {"id": log_id, "at": started_at, "status": "running",
                "messages": ["Actualisation des catalogues démarrée." if selected_ids else "Actualisation des tarifs et devises démarrée."]}
        )
        state["refresh_log"] = state["refresh_log"][:30]
        catalog_sync = state.setdefault("catalog_sync", {})
        if not isinstance(catalog_sync, dict):
            catalog_sync = state["catalog_sync"] = {}
        previous_source_states = catalog_sync.get("sources", {})
        if not isinstance(previous_source_states, dict):
            previous_source_states = {}
        source_states: dict[str, dict[str, Any]] = {}
        for source in sources:
            source_id = source.get("id", source.get("name", "catalogue"))
            previous = previous_source_states.get(source_id, {})
            previous = previous if isinstance(previous, dict) else {}
            if source_id in selected_ids:
                retry_at = None
                if previous.get("rate_limited") is True and previous.get("retry_at"):
                    try:
                        retry_at = datetime.fromisoformat(str(previous["retry_at"]).replace("Z", "+00:00"))
                        if retry_at.tzinfo is None:
                            retry_at = retry_at.replace(tzinfo=timezone.utc)
                    except (TypeError, ValueError):
                        retry_at = None
                defer_retry = retry_at is not None and retry_at.astimezone(timezone.utc) > datetime.now(timezone.utc)
                source_states[source_id] = {
                    **previous,
                    "name": source.get("name", source_id),
                    "url": source.get("url", ""),
                    "status": ("error" if defer_retry else "pending") if source.get("enabled", True) else "disabled",
                    "last_attempt": started_at,
                    "last_error": previous.get("last_error") if defer_retry else None,
                }
            else:
                source_states[source_id] = {**previous, "name": source.get("name", source_id), "url": source.get("url", "")}
        catalog_sync["sources"] = source_states
        catalog_sync["is_refreshing"] = True
        if source_ids is None:
            # Scoped worker retries do not count as a full catalogue attempt.
            catalog_sync["last_attempt"] = started_at
        write_state(state)

    fresh_records: list[dict[str, Any]] = []
    errors: list[str] = []
    failed_ids: list[str] = []
    duplicate_source_ids: list[str] = []
    enabled_sources = [source for source in target_sources if source.get("enabled", True)]
    currency_result: dict[str, Any] | None = None
    currency_error: str | None = None
    current_currency_rates = saved_currency_rates if isinstance(saved_currency_rates, dict) else {"EUR": 1}
    if refresh_shared:
        try:
            currency_result = refresh_currency_rates()
            current_currency_rates = currency_result.get("rates", current_currency_rates)
            LOGGER.info("Taux de change BCE actualisés (%s)", currency_result.get("period"))
        except Exception as exc:
            currency_error = str(exc)
            LOGGER.warning("Taux BCE: actualisation impossible: %s", exc)

    def record_progress(message: str, source_id: str | None = None) -> None:
        with LOCK:
            current = read_state(include_documents=False)
            sync = current.setdefault("catalog_sync", {})
            if not isinstance(sync, dict):
                sync = current["catalog_sync"] = {}
            if source_id is not None:
                current_sources = sync.setdefault("sources", {})
                if not isinstance(current_sources, dict):
                    current_sources = sync["sources"] = {}
                current_sources[source_id] = dict(source_states[source_id])
            entry = next((item for item in current.get("refresh_log", []) if item.get("id") == log_id), None)
            if entry is not None:
                entry.setdefault("messages", []).append(message)
            write_state(current)

    seen_source_urls: dict[tuple[str, str], str] = {}
    for source in sources:
        source_id = source.get("id", source.get("name", "catalogue"))
        if source_id not in selected_ids:
            continue
        source_name = source.get("name", source_id)
        if not source.get("enabled", True):
            LOGGER.info("Catalogue %s: désactivé", source_name)
            record_progress(f"{source_name} : catalogue désactivé.", source_id)
            continue
        retry_at = None
        if source_states[source_id].get("rate_limited") is True and source_states[source_id].get("retry_at"):
            try:
                retry_at = datetime.fromisoformat(str(source_states[source_id]["retry_at"]).replace("Z", "+00:00"))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                retry_at = None
        if retry_at is not None and retry_at.astimezone(timezone.utc) > datetime.now(timezone.utc):
            source_states[source_id]["status"] = "error"
            errors.append(f"{source_name}: HTTP 429; reprise automatique prévue après {source_states[source_id]['retry_at']}.")
            failed_ids.append(source_id)
            record_progress(f"{source_name} : reprise différée jusqu’au {source_states[source_id]['retry_at']} après limitation HTTP 429.", source_id)
            continue
        parsed_source_url = urlsplit(str(source.get("url", "")).strip().replace("\\", ""))
        canonical_host = (parsed_source_url.hostname or "").lower()
        if canonical_host == "eu.store.bambulab.com":
            canonical_host = "bambulab-eu.myshopify.com"
        canonical_path = re.sub(r"^/[a-z]{2}(?:-[a-z]{2})?(?=/)", "", parsed_source_url.path, flags=re.I)
        canonical_path = re.sub(r"/products\.json/?$", "", canonical_path, flags=re.I).rstrip("/").lower()
        source_url_key = (canonical_host, canonical_path)
        if canonical_host and canonical_path and source_url_key in seen_source_urls:
            source_states[source_id].update({"status": "duplicate", "count": 0, "duplicate_of": seen_source_urls[source_url_key]})
            duplicate_source_ids.append(source_id)
            record_progress(f"{source_name} : URL déjà utilisée par {seen_source_urls[source_url_key]}, source ignorée.", source_id)
            LOGGER.info("Catalogue %s: URL dupliquée, source ignorée", source_name)
            continue
        if canonical_host and canonical_path:
            seen_source_urls[source_url_key] = source_name
        source_states[source_id]["status"] = "loading"
        source_states[source_id]["started_at"] = now_iso()
        record_progress(f"{source_name} : actualisation en cours.", source_id)
        LOGGER.info("Catalogue %s: actualisation démarrée (%s)", source_name, source.get("url", ""))
        try:
            fresh = refresh_catalog_source(source_url=source["url"], source_name=source_name, source_id=source_id)
            currency = str(fresh.get("currency") or source.get("currency") or "").upper()
            if not currency:
                raise ValueError(f"Devise non détectée pour {source_name}; choisissez-la dans Paramètres avant d’actualiser ce catalogue.")
            source["currency"] = currency
            if currency != "EUR":
                rate = float(current_currency_rates.get(currency) or 0)
                if not math.isfinite(rate) or rate <= 0:
                    raise ValueError(f"Taux BCE indisponible pour convertir {currency} en EUR; le dernier catalogue valide est conservé.")
                for product in fresh["products"]:
                    product["price_eur"] = round(float(product["price_eur"]) / rate, 2)
                    if product.get("compare_at_price_eur") is not None:
                        product["compare_at_price_eur"] = round(float(product["compare_at_price_eur"]) / rate, 2)
            fresh_records.extend(fresh["products"])
            source["url"] = fresh.get("source", source["url"])
            source_states[source_id].update({
                "name": source_name,
                "url": source["url"],
                "last_success_url": source["url"],
                "status": "success",
                "count": fresh["count"],
                "last_success": fresh["fetched_at"],
                "last_error": None,
                "rate_limited": False,
                "retry_at": None,
                "rate_limit_attempts": 0,
            })
            record_progress(f"{source_name} : succès, {fresh['count']} références chargées.", source_id)
            LOGGER.info("Catalogue %s: actualisation réussie (%s références)", source_name, fresh["count"])
        except CatalogRateLimitedError as exc:
            error = str(exc)
            errors.append(f"{source_name}: {error}")
            failed_ids.append(source_id)
            try:
                attempts = int(source_states[source_id].get("rate_limit_attempts") or 0) + 1
            except (TypeError, ValueError):
                attempts = 1
            delay = catalog_rate_limit_delay(attempts, exc.retry_after_seconds)
            retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds")
            source_states[source_id].update({"status": "error", "last_error": error, "rate_limited": True,
                                             "rate_limit_attempts": attempts, "retry_after_seconds": int(delay),
                                             "retry_at": retry_at})
            record_progress(f"{source_name} : limitée temporairement (HTTP 429); reprise automatique prévue après {retry_at}.", source_id)
            LOGGER.warning("Catalogue %s limité (HTTP 429); reprise prévue dans %.0f s", source_name, delay)
        except Exception as exc:
            error = str(exc)
            errors.append(f"{source_name}: {error}")
            failed_ids.append(source_id)
            source_states[source_id].update({"status": "error", "last_error": error, "rate_limited": False, "retry_at": None})
            record_progress(f"{source_name} : échec — {error}", source_id)
            LOGGER.warning("Catalogue %s: actualisation impossible: %s", source_name, error)

    electricity_result: dict[str, Any] | None = None
    electricity_error: str | None = None
    if refresh_shared:
        try:
            electricity_result = refresh_creg()
        except Exception as exc:
            electricity_error = str(exc)
            LOGGER.warning("CREG: actualisation impossible: %s", exc)

    with LOCK:
        state = read_state(include_documents=False)
        if fresh_records:
            successful_keys = {item["key"] for item in fresh_records}
            successful_sources = {item["source_id"] for item in fresh_records}
            touched_source_ids = {str(source.get("id", source.get("name", "catalogue"))) for source in target_sources}
            enabled_source_ids = {str(source.get("id", source.get("name", "catalogue"))) for source in sources if source.get("enabled", True)}
            archived_by_key = {
                item.get("key"): {**item, "available": False}
                for item in state.get("catalog", [])
                if item.get("key") not in successful_keys
                and not item.get("example")
                and item.get("source_id", "bambu-eu") in successful_sources
            }
            preserved_by_key = {
                item.get("key"): item
                for item in state.get("catalog", [])
                if item.get("source_id", "bambu-eu") in failed_ids
            }
            untouched_by_key = {
                item.get("key"): item
                for item in state.get("catalog", [])
                if item.get("source_id", "bambu-eu") not in touched_source_ids
                and item.get("source_id", "bambu-eu") in enabled_source_ids
            }
            removed_source_by_key = {
                item.get("key"): {**item, "available": False}
                for item in state.get("catalog", [])
                if item.get("source_id", "bambu-eu") not in enabled_source_ids
            }
            fresh_by_key = {item["key"]: item for item in fresh_records}
            state["catalog"] = (list(fresh_by_key.values()) + list(archived_by_key.values()) +
                                 list(preserved_by_key.values()) + list(untouched_by_key.values()) +
                                 list(removed_source_by_key.values()))
        else:
            enabled_source_ids = {str(source.get("id", source.get("name", "catalogue"))) for source in sources if source.get("enabled", True)}
            state["catalog"] = [
                {**item, "available": False} if item.get("source_id", "bambu-eu") not in enabled_source_ids else item
                for item in state.get("catalog", [])
            ]
        if duplicate_source_ids:
            for item in state.get("catalog", []):
                if item.get("source_id", "bambu-eu") in duplicate_source_ids:
                    item["available"] = False
        for source_id in failed_ids:
            source_states[source_id]["count"] = sum(
                1 for item in state.get("catalog", [])
                if item.get("source_id", "bambu-eu") == source_id and item.get("available", True)
            )
        catalog_sync = state.setdefault("catalog_sync", {})
        if not isinstance(catalog_sync, dict):
            catalog_sync = state["catalog_sync"] = {}
        catalog_sync["source"] = ", ".join(source.get("name", "") for source in sources if source.get("enabled", True))
        catalog_sync["sources"] = source_states
        current_source_errors = [str(item.get("last_error")) for item in source_states.values()
                                 if item.get("status") == "error" and item.get("last_error")]
        attempted_source_errors = [str(source_states[source_id].get("last_error")) for source_id in selected_ids
                                   if source_id in source_states and source_states[source_id].get("status") == "error"
                                   and source_states[source_id].get("last_error")]
        if fresh_records:
            if source_ids is None:
                # Only a full refresh can advance the timestamp used to decide
                # when the next automatic full refresh is due.
                catalog_sync.update({"fetched_at": now_iso(), "status": "partial" if current_source_errors or duplicate_source_ids else "ok", "count": len(fresh_records)})
            else:
                # A deferred retry refreshes only selected sources. Preserve the
                # full-refresh timestamp and report the total available catalogue,
                # not just the subset fetched by this task.
                catalog_sync.update({
                    "status": "partial" if current_source_errors or duplicate_source_ids else "ok",
                    "count": sum(1 for item in state.get("catalog", []) if item.get("available", True)),
                })
        elif errors:
            if source_ids is None:
                catalog_sync["status"] = "error"
        elif not enabled_sources and not refresh_shared:
            catalog_sync["status"] = "disabled"
        catalog_sync["is_refreshing"] = False
        catalog_sync["last_error"] = " | ".join(current_source_errors) if current_source_errors else None

        if electricity_result is not None:
            state["electricity"] = electricity_result
            electricity_message = f"CREG : succès, tarifs {electricity_result.get('period', '')}."
        elif electricity_error:
            state["electricity"] = {
                **state.get("electricity", {}),
                "last_error": electricity_error,
                "last_attempt": now_iso(),
            }
            electricity_message = f"CREG : échec — {electricity_error}"
        if currency_result is not None:
            state["currency_rates"] = currency_result
            currency_message = f"Taux de change BCE : succès, période {currency_result.get('period') or 'courante'}."
        elif currency_error:
            state["currency_rates"] = {
                **state.get("currency_rates", {}),
                "status": "error",
                "last_error": currency_error,
                "last_attempt": now_iso(),
            }
            currency_message = f"Taux BCE : échec — {currency_error}"

        log_entry = next((item for item in state.get("refresh_log", []) if item.get("id") == log_id), None)
        if log_entry is not None:
            if refresh_shared:
                log_entry.setdefault("messages", []).extend([electricity_message, currency_message])
            run_source_errors = current_source_errors if source_ids is None else attempted_source_errors
            partial = bool(errors or duplicate_source_ids or run_source_errors or electricity_error or currency_error
                            or (not enabled_sources and not refresh_shared))
            log_entry["status"] = "error" if errors and not fresh_records else "partial" if partial else "success"
            log_entry["completed_at"] = now_iso()
        write_state(state)

    result_errors = list(errors)
    if source_ids is not None:
        result_errors = attempted_source_errors
    if duplicate_source_ids:
        result_errors.extend(
            f"{source_states[source_id].get('name', source_id)} : URL de catalogue dupliquée."
            for source_id in duplicate_source_ids
        )
    if electricity_error:
        result_errors.append(f"CREG : {electricity_error}")
    if currency_error:
        result_errors.append(f"BCE : {currency_error}")
    if not enabled_sources and not refresh_shared:
        result_errors.append("Aucun catalogue n’est activé.")
    is_partial = bool(result_errors)
    return {
        "status": "partial" if is_partial and fresh_records else "error" if is_partial else "finished",
        "catalog_count": len(fresh_records),
        "source_count": len(enabled_sources),
        "sources": [
            {"name": item.get("name", ""), "status": item.get("status"), "count": item.get("count", 0)}
            for item in source_states.values()
        ],
        "errors": result_errors,
        "electricity_error": electricity_error,
        "currency_error": currency_error,
    }


@asynccontextmanager
async def lifespan(_: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    QUOTE_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    initialize_database(seed_state, STATE_FILE)
    yield


app = FastAPI(title="RADIS Laboratory — Calculateur impression 3D", version=os.getenv("APP_VERSION", "0.6.0"), lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(UploadSizeLimitMiddleware)


SESSION_COOKIE = "radis_session"
CSRF_COOKIE = "radis_csrf"
AUTH_PUBLIC_PATHS = {"/login", "/api/auth/status", "/api/version", "/api/auth/login", "/api/auth/oidc/login", "/api/auth/oidc/callback", "/guest"}
AUTH_PUBLIC_ASSETS = {"/static/styles.css", "/static/login.css", "/static/login.js",
                      "/static/favicon.svg", "/static/logo.svg", "/static/guest.js", "/static/auth.js",
                      "/uploads/logo.webp", "/uploads/favicon.png"}
AUTH_ACCOUNT_ASSETS = {"/static/auth.js", "/static/account.js"}
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").strip().lower() not in {"0", "false", "no"}


def latest_app_release() -> dict[str, Any]:
    release = read_public_release_cache()
    current = _version_tuple(app.version)
    if not release or not current:
        return {"status": "unavailable", "latest_version": "", "release_url": ""}

    latest = _version_tuple(release["latest_version"])
    if not latest:
        return {"status": "unavailable", "latest_version": "", "release_url": ""}
    result = {
        "status": "update_available" if latest > current else release["check_status"],
        "latest_version": release["latest_version"],
        "release_url": release["release_url"],
    }
    if result["status"] == "available":
        result["status"] = "current"
    return result


def oidc_cookie_secret() -> str:
    configured = os.getenv("OIDC_SESSION_SECRET", "").strip()
    if configured:
        return configured
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    secret_file = DATA_DIR / ".oidc-session.key"
    try:
        secret = secret_file.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        secret = secrets.token_urlsafe(64)
        try:
            fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            secret = secret_file.read_text(encoding="ascii").strip()
        else:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(secret)
    if len(secret) < 32:
        raise RuntimeError("La clé de session OIDC persistante est invalide.")
    return secret


def role_allowed(user: dict[str, Any], required: set[str]) -> bool:
    roles = set(user.get("roles", []))
    return not required or "admin" in roles or bool(roles & required)


def required_roles(path: str) -> set[str] | None:
    if path == "/notifications" or path.startswith("/api/notifications"):
        return {"stock", "billing", "budget"}
    if path == "/api/email-delivery-alerts" or path.startswith("/api/email-deliveries"):
        # The route applies a second, document-specific role check (quotes or
        # billing) after it loads the outbox record.
        return {"quotes", "billing"}
    if path.startswith("/api/stock/import-jobs/") or path.startswith("/api/stock/export-jobs/") or path.startswith("/api/stock/exports/"):
        return {"stock"}
    if path.startswith("/api/catalogs/"):
        return {"admin"}
    if path == "/stock" or path.startswith("/api/stock"):
        if path == "/api/stock/filament-options":
            return {"quotes"}
        return {"stock"}
    if path == "/budget" or path.startswith("/api/budget"):
        return {"budget"}
    if path.startswith("/api/guest/") or path == "/guest" or path.startswith("/guest/"):
        return set()
    if path.startswith("/api/invoices/maintenance"):
        return {"admin"}
    if path == "/api/quotes/available-for-invoice" or (path.startswith("/api/quotes/") and path.endswith("/invoice")):
        return {"billing"}
    if path in {"/", "/quotes", "/api/calculate", "/api/quotes"} or path.startswith("/api/quotes/"):
        return {"quotes"}
    if path == "/invoices" or path.startswith("/api/invoices/") or path == "/api/invoices":
        return {"billing"}
    if path == "/settings" or path.startswith("/api/settings") or path.startswith("/api/auth/users") or path.startswith("/api/documents"):
        return {"admin"}
    if path == "/api/refresh" or path == "/api/jobs" or path.startswith("/api/jobs/") or path.startswith("/api/system/"):
        return {"admin"}
    if path in {"/account", "/api/auth/password", "/api/auth/logout", "/api/bootstrap"}:
        return set()
    if path == "/api/auth/profile":
        return set()
    if path.startswith("/static/") or path.startswith("/uploads/"):
        return set()
    return None


def same_origin_request(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    if not origin:
        referer = request.headers.get("referer", "")
        origin = f"{urlsplit(referer).scheme}://{urlsplit(referer).netloc}" if referer else ""
    try:
        parsed = urlsplit(origin)
        host = request.headers.get("host", "").strip().lower()
        return parsed.scheme in {"http", "https"} and parsed.netloc.lower() == host
    except ValueError:
        return False


def csrf_valid(request: Request, user: dict[str, Any], csrf_db_hash: str | None) -> bool:
    cookie_token = request.cookies.get(CSRF_COOKIE, "")
    header_token = request.headers.get("x-csrf-token", "")
    if not cookie_token or not header_token or not secrets.compare_digest(cookie_token, header_token):
        return False
    if user.get("provider") == "local":
        digest = hashlib.sha256(header_token.encode("utf-8")).hexdigest()
        return bool(csrf_db_hash and secrets.compare_digest(csrf_db_hash, digest))
    return bool(csrf_db_hash is None)


def auth_cookie(response: Response, token: str, csrf_token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, max_age=12 * 60 * 60, path="/", secure=COOKIE_SECURE,
                        httponly=True, samesite="strict")
    response.set_cookie(CSRF_COOKIE, csrf_token, max_age=12 * 60 * 60, path="/", secure=COOKIE_SECURE,
                        httponly=False, samesite="strict")


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")
    response.delete_cookie("radis_sso", path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")


def secure_response(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def request_ip_and_country(request: Request, settings: dict[str, Any]) -> tuple[str, str]:
    peer = request.client.host if request.client else ""
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return "", ""
    try:
        trusted = [ipaddress.ip_network(str(value), strict=False) for value in settings.get("authentik_trusted_proxy_cidrs", [])]
    except (ValueError, TypeError):
        trusted = []
    client_ip = peer_ip
    if any(peer_ip in network for network in trusted):
        for value in reversed(request.headers.get("x-forwarded-for", "").split(",")):
            try:
                candidate = ipaddress.ip_address(value.strip())
            except ValueError:
                continue
            if any(client_ip in network for network in trusted):
                client_ip = candidate
            else:
                break
    country = ""
    if any(peer_ip in network for network in trusted):
        header = str(settings.get("authentik_country_header") or "X-GeoIP-Country-Code")
        candidate = request.headers.get(header, "").strip().upper()
        if re.fullmatch(r"[A-Z]{2}", candidate):
            country = candidate
    return str(client_ip), country


def local_admin_fallback_allowed(settings: dict[str, Any], client_ip: str) -> bool:
    # Local Admin remains available as a recovery route with external SSO.
    # The optional allow-list is its only additional gate.
    return local_admin_ip_allowed(settings, client_ip)


def local_admin_ip_allowed(settings: dict[str, Any], client_ip: str) -> bool:
    if not settings.get("local_admin_ip_restriction_enabled"):
        return True
    try:
        address = ipaddress.ip_address(client_ip)
        networks = [ipaddress.ip_network(str(value), strict=False) for value in settings.get("local_admin_allowed_cidrs", [])]
        return bool(networks) and any(address in network for network in networks)
    except (ValueError, TypeError):
        return False


async def resolve_request_identity(request: Request) -> tuple[dict[str, Any] | None, str | None]:
    app_settings, session_user, csrf_hash = await anyio.to_thread.run_sync(
        current_auth_context, request.cookies.get(SESSION_COOKIE)
    )
    auth_provider = app_settings.get("auth_provider", "local")
    client_ip, country_code = request_ip_and_country(request, app_settings)
    if auth_provider in {"authentik", "oidc"} and session_user and "admin" in session_user.get("roles", []) and local_admin_fallback_allowed(app_settings, client_ip):
        return session_user, csrf_hash
    if auth_provider == "authentik":
        external_user = authentik_user(request, app_settings, client_ip)
        if external_user:
            if request.url.path in {"/", "/quotes", "/invoices", "/settings", "/stock", "/budget"}:
                await anyio.to_thread.run_sync(record_external_login, external_user["username"], "authentik", client_ip, country_code, external_user["display_name"])
            return external_user, None
        return None, None
    if auth_provider == "oidc":
        oidc_user = request.session.get("radis_oidc_user") if hasattr(request, "session") else None
        if isinstance(oidc_user, dict) and isinstance(oidc_user.get("roles"), list):
            return oidc_user, None
        return None, None
    if session_user and "admin" in session_user.get("roles", []) and app_settings.get("local_admin_ip_restriction_enabled") and not local_admin_ip_allowed(app_settings, client_ip):
        return None, None
    return session_user, csrf_hash


@app.middleware("http")
async def security_headers(request: Request, call_next: Any) -> Response:
    path = request.url.path
    user: dict[str, Any] | None = None
    csrf_db_hash: str | None = None
    try:
        if path == "/api/auth/status":
            user, csrf_db_hash = await resolve_request_identity(request)
            if user:
                request.state.user = user
        elif path not in AUTH_PUBLIC_PATHS and path not in AUTH_PUBLIC_ASSETS and not path.startswith("/api/auth/oidc/") and not path.startswith("/api/guest/") and not path.startswith("/guest/"):
            user, csrf_db_hash = await resolve_request_identity(request)
            if not user:
                if path.startswith("/api/"):
                    return secure_response(JSONResponse(status_code=401, content={"detail": "Connexion requise."}))
                return secure_response(RedirectResponse("/login", status_code=303))
            request.state.user = user
            if user.get("must_change_password") and path not in {"/account", "/api/auth/status", "/api/auth/password", "/api/auth/logout"} and path not in (AUTH_PUBLIC_ASSETS | AUTH_ACCOUNT_ASSETS):
                if path.startswith("/api/"):
                    return secure_response(JSONResponse(status_code=403, content={"detail": "Changez votre mot de passe avant de continuer."}))
                return secure_response(RedirectResponse("/account", status_code=303))
            roles = required_roles(path)
            if roles is None:
                response = JSONResponse(status_code=404, content={"detail": "Ressource introuvable."}) if path.startswith("/api/") else Response(status_code=404)
                return secure_response(response)
            if not role_allowed(user, roles):
                response = JSONResponse(status_code=403, content={"detail": "Votre groupe ne permet pas cette action."}) if path.startswith("/api/") else Response(status_code=403)
                return secure_response(response)

            if path.startswith("/api/stock"):
                stock_settings = read_state(include_documents=False).get("app_settings", {})
                if stock_settings.get("stock_source") == "tigersystem":
                    safe_methods = {"GET", "HEAD", "OPTIONS"}
                    readable_paths = {"/api/stock", "/api/stock/filament-options"}
                    local_material_writes = (
                        (request.method == "POST" and path in {"/api/stock/materials", "/api/stock/categories"})
                        or (request.method in {"PUT", "DELETE"} and bool(
                            re.fullmatch(r"/api/stock/(?:materials|categories)/[a-f0-9]{32}", path)
                        ))
                        or (request.method == "POST" and bool(
                            re.fullmatch(r"/api/stock/material/[a-f0-9]{32}/movement", path)
                        ))
                    )
                    if request.method in safe_methods and path in readable_paths:
                        pass
                    elif local_material_writes:
                        pass
                    elif request.method in safe_methods:
                        return secure_response(JSONResponse(status_code=409, content={
                            "detail": "Cette fonction concerne uniquement les filaments locaux; les matériels restent gérés dans RADIS."
                        }))
                    else:
                        return secure_response(JSONResponse(status_code=409, content={
                            "detail": "TigerSystem gère les filaments en lecture seule; seules les opérations sur le stock matériel local sont disponibles."
                        }))

            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                if not same_origin_request(request):
                    return secure_response(JSONResponse(status_code=403, content={"detail": "Origine de la requête refusée."}))
                if path != "/api/auth/login" and not csrf_valid(request, user, csrf_db_hash):
                    return secure_response(JSONResponse(status_code=403, content={"detail": "Jeton CSRF invalide ou expiré."}))
        elif path == "/api/auth/login" and request.method != "GET" and not same_origin_request(request):
            return secure_response(JSONResponse(status_code=403, content={"detail": "Origine de la requête refusée."}))
    except Exception:
        LOGGER.exception("Contrôle d’accès indisponible")
        return secure_response(JSONResponse(status_code=503, content={"detail": "Le service d’authentification est indisponible."}))

    try:
        response = await call_next(request)
    except Exception:
        LOGGER.exception("Erreur interne pendant le traitement de %s %s", request.method, path)
        return secure_response(JSONResponse(status_code=500, content={"detail": "Une erreur interne est survenue. Consultez les journaux du serveur."}))

    response = secure_response(response)
    if (user and response.status_code < 400 and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and (path.startswith("/api/stock/") or path.startswith("/api/invoices/") or path == "/api/settings")):
        try:
            from .notifications import refresh_alerts

            await anyio.to_thread.run_sync(refresh_alerts)
        except Exception:
            # Alert evaluation must not turn a successful stock or invoice change
            # into an API failure; the scheduled worker will reconcile it later.
            LOGGER.exception("Actualisation immédiate des alertes impossible après %s", path)
    if user and user.get("provider") != "local" and not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(CSRF_COOKIE, secrets.token_urlsafe(32), max_age=12 * 60 * 60, path="/",
                            secure=COOKIE_SECURE, httponly=False, samesite="strict")
    return response


# Middleware is wrapped in reverse registration order by Starlette. Register
# the signed session after security_headers so request.session exists while the
# access middleware resolves an OIDC identity.
app.add_middleware(SessionMiddleware, secret_key=oidc_cookie_secret(), session_cookie="radis_sso",
                   max_age=12 * 60 * 60, same_site="lax", https_only=COOKIE_SECURE)


@app.get("/login", response_class=HTMLResponse)
def login_page() -> str:
    return (Path(__file__).parent / "static" / "login.html").read_text(encoding="utf-8")


@app.get("/account", response_class=HTMLResponse)
def account_page() -> str:
    return (Path(__file__).parent / "static" / "account.html").read_text(encoding="utf-8")


@app.get("/guest", response_class=HTMLResponse)
def guest_page() -> str:
    return (Path(__file__).parent / "static" / "guest.html").read_text(encoding="utf-8")


def guest_link_record(token: str, document_type: str, reference: str, access_code: str) -> dict[str, Any] | None:
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    code = access_code.strip().upper()
    if not re.fullmatch(r"[A-HJ-NP-Z2-9]{12}", code):
        return None
    code_digest = hashlib.sha256(code.encode("ascii")).hexdigest()
    active_connection = current_connection()
    if active_connection is None:
        with connect_database() as connection:
            row = connection.execute(
                """SELECT document_type,document_id,document_reference,expires_at,access_code_hash
                   FROM radis_guest_links WHERE token_hash=%s AND revoked_at IS NULL AND expires_at>now()""",
                (token_digest,),
            ).fetchone()
    else:
        row = active_connection.execute(
            """SELECT document_type,document_id,document_reference,expires_at,access_code_hash
               FROM radis_guest_links WHERE token_hash=%s AND revoked_at IS NULL AND expires_at>now()""",
            (token_digest,),
        ).fetchone()
    if (not row or row[0] != document_type
            or not secrets.compare_digest(str(row[2]).casefold(), reference.strip().casefold())
            or not row[4] or not secrets.compare_digest(str(row[4]), code_digest)):
        return None
    return {"document_type": row[0], "document_id": row[1], "reference": row[2], "expires_at": row[3]}


def guest_rate_limit(request: Request, token: str) -> None:
    client_ip, _ = request_ip_and_country(request, read_state(include_documents=False).get("app_settings", {}))
    ip_digest = hashlib.sha256(client_ip.encode()).hexdigest()
    token_digest = hashlib.sha256(f"{client_ip}|{hashlib.sha256(token.encode()).hexdigest()}".encode()).hexdigest()
    try:
        with Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), socket_connect_timeout=2, socket_timeout=2) as redis:
            script = """
            local ip_count=redis.call('INCR',KEYS[1]);
            if ip_count==1 then redis.call('EXPIRE',KEYS[1],900) end;
            if ip_count>120 then return {ip_count,0} end;
            local token_count=redis.call('INCR',KEYS[2]);
            if token_count==1 then redis.call('EXPIRE',KEYS[2],900) end;
            return {ip_count,token_count}
            """
            counts = redis.eval(script, 2, f"radis:guest:ip:{ip_digest}", f"radis:guest:token:{token_digest}")
            ip_count, token_count = int(counts[0]), int(counts[1])
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Le contrôle de sécurité est temporairement indisponible.") from exc
    if ip_count > 120 or token_count > 12:
        raise HTTPException(status_code=429, detail="Trop de tentatives. Réessayez dans 15 minutes.")


@app.post("/api/guest/resolve")
def resolve_guest_document(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    token = str(payload.get("token") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,80}", token):
        raise HTTPException(status_code=404, detail="Lien invité invalide ou expiré.")
    guest_rate_limit(request, token)
    document_type = str(payload.get("type") or "").strip().lower()
    reference = str(payload.get("reference") or "").strip()
    access_code = str(payload.get("code") or "")
    if document_type not in {"quote", "invoice"} or not reference or len(reference) > 80 or len(access_code) > 20:
        raise HTTPException(status_code=422, detail="Saisissez le type, la référence et le code d’identification du document.")
    link = guest_link_record(token, document_type, reference, access_code)
    if not link:
        raise HTTPException(status_code=404, detail="Référence, code incorrect ou lien expiré.")
    document = read_persisted_document(document_type, link["document_id"])
    if not document:
        raise HTTPException(status_code=404, detail="Le document n’est plus disponible.")
    if document_type == "quote":
        actual_reference = str(document.get("number") or "")
        amount = (document.get("calculation") or {}).get("sale_ttc_total")
        currency = document.get("currency", "EUR")
        client = (document.get("client") or {}).get("name", "")
        status = "quote"
    else:
        actual_reference = str(document.get("invoice_number") or "")
        amount = (document.get("calculation") or {}).get("sale_ttc_total")
        currency = document.get("currency", "EUR")
        client = (document.get("bill_to") or {}).get("name", "")
        status = str(document.get("status") or "unpaid")
    if not secrets.compare_digest(actual_reference.casefold(), reference.casefold()):
        raise HTTPException(status_code=404, detail="Référence incorrecte ou lien expiré.")
    branding = read_state(include_documents=False).get("app_settings", {})
    return {"type": document_type, "reference": actual_reference, "client": client, "amount": amount,
            "currency": currency, "status": status, "expires_at": link["expires_at"].isoformat(),
            "branding": {key: branding.get(key) for key in ("site_title", "page_title", "logo_url", "favicon_url")},
            "language": document.get("language", "fr")}


@app.post("/api/guest/pdf")
def guest_document_pdf(payload: dict[str, Any], request: Request) -> Response:
    token = str(payload.get("token") or "")
    document_type = str(payload.get("type") or "")
    reference = str(payload.get("reference") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,80}", token):
        raise HTTPException(status_code=404, detail="Lien invité invalide ou expiré.")
    guest_rate_limit(request, token)
    access_code = str(payload.get("code") or "")
    link = guest_link_record(token, document_type, reference, access_code)
    if not link:
        raise HTTPException(status_code=404, detail="Référence, code incorrect ou lien expiré.")
    document = read_persisted_document(document_type, link["document_id"])
    if not document:
        raise HTTPException(status_code=404, detail="Le document n’est plus disponible.")
    actual_reference = str((document.get("number") if document_type == "quote" else document.get("invoice_number")) or "")
    if not secrets.compare_digest(actual_reference.casefold(), reference.strip().casefold()):
        raise HTTPException(status_code=404, detail="Référence, code incorrect ou lien expiré.")
    if document_type == "quote":
        pdf_path, _ = quote_file_paths(document, str(document.get("id")))
        filename = f"devis-{re.sub(r'[^A-Za-z0-9_-]','_',reference)[:80]}.pdf"
    else:
        pdf_path, _ = invoice_paths(document, str(document.get("id")))
        filename = f"facture-{re.sub(r'[^A-Za-z0-9_-]','_',reference)[:80]}.pdf"
    if not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="Le PDF du document n’est plus disponible.")
    return Response(pdf_path.read_bytes(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{filename}"', "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def decrypt_oidc_client_secret(settings: dict[str, Any]) -> str:
    encrypted = str(settings.get("oidc_client_secret_encrypted") or "")
    if not encrypted.startswith("fernet:v1:"):
        raise HTTPException(status_code=409, detail="Le secret client OIDC n’est pas configuré dans Paramètres.")
    try:
        return smtp_fernet().decrypt(encrypted.removeprefix("fernet:v1:").encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=503, detail="Impossible de déchiffrer le secret OIDC; vérifiez la clé persistante du container.") from exc


def oidc_redirect_uri(settings: dict[str, Any]) -> str:
    base = str(settings.get("public_base_url") or "").rstrip("/")
    if not base:
        raise HTTPException(status_code=409, detail="Configurez le domaine public HTTPS dans Paramètres > Identité du site.")
    return f"{base}/api/auth/oidc/callback"


@app.get("/api/auth/oidc/login")
async def oidc_login(request: Request) -> Response:
    settings = read_state(include_documents=False).get("app_settings", {})
    if settings.get("auth_provider") != "oidc":
        raise HTTPException(status_code=409, detail="Le mode OIDC n’est pas activé.")
    client = oidc_client(settings, decrypt_oidc_client_secret(settings))
    requested_scopes = str(settings.get("oidc_scope") or "openid email groups").split()
    try:
        metadata = await client.load_server_metadata()
    except Exception as exc:
        LOGGER.warning("Lecture des métadonnées OIDC impossible: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Le fournisseur OIDC est indisponible.") from exc
    supported_scopes = metadata.get("scopes_supported")
    if isinstance(supported_scopes, (list, tuple, set)):
        supported = {str(scope) for scope in supported_scopes}
        unsupported = [scope for scope in requested_scopes if scope not in supported]
        requested_scopes = [scope for scope in requested_scopes if scope in supported]
        if unsupported:
            LOGGER.info("Scopes OIDC non annoncés ignorés: %r", unsupported)
        if "openid" not in requested_scopes:
            raise HTTPException(status_code=503, detail="Le fournisseur OIDC n’annonce pas le scope openid requis.")
    return await client.authorize_redirect(
        request, oidc_redirect_uri(settings), scope=" ".join(requested_scopes)
    )


@app.get("/api/auth/oidc/callback")
async def oidc_callback(request: Request) -> Response:
    settings = read_state(include_documents=False).get("app_settings", {})
    if settings.get("auth_provider") != "oidc":
        raise HTTPException(status_code=409, detail="Le mode OIDC n’est pas activé.")
    client = oidc_client(settings, decrypt_oidc_client_secret(settings))
    try:
        token = await client.authorize_access_token(request)
    except Exception as exc:
        LOGGER.warning("Échec du retour OIDC: %s", type(exc).__name__)
        request.session.clear()
        raise HTTPException(status_code=401, detail="La connexion SSO a échoué ou a expiré.") from exc
    id_claims = token.get("userinfo")
    if not isinstance(id_claims, dict):
        raise HTTPException(status_code=401, detail="Le fournisseur OIDC n’a pas retourné d’identité vérifiable.")
    claims = dict(id_claims)
    try:
        endpoint_claims = await client.userinfo(token=token)
    except Exception as exc:
        LOGGER.warning("Lecture des claims UserInfo OIDC impossible: %s", type(exc).__name__)
    else:
        if isinstance(endpoint_claims, dict):
            id_subject = str(id_claims.get("sub") or "")
            endpoint_subject = str(endpoint_claims.get("sub") or "")
            if id_subject and endpoint_subject and secrets.compare_digest(id_subject, endpoint_subject):
                claims.update(endpoint_claims)
            else:
                LOGGER.warning("Réponse UserInfo OIDC ignorée: sujet absent ou différent du jeton d’identité.")
    user = oidc_identity(claims, settings)
    if not user:
        group_claim = str(settings.get("oidc_groups_claim") or "groups")
        raw_groups = claims.get(group_claim)
        if isinstance(raw_groups, str):
            received_groups = [value.strip()[:120] for value in re.split(r"[,;]", raw_groups) if value.strip()][:20]
        elif isinstance(raw_groups, (list, tuple, set)):
            received_groups = [value.strip()[:120] for value in raw_groups if isinstance(value, str) and value.strip()][:20]
        else:
            received_groups = []
        expected_groups = [
            str(settings.get(key) or default).strip()
            for key, default in (("oidc_admin_group", "Admin"), ("oidc_quotes_group", "Devis"),
                                 ("oidc_billing_group", "Facturation"), ("oidc_stock_group", "GestionStock"),
                                 ("oidc_budget_group", "Budget"))
        ]
        LOGGER.warning("Connexion OIDC refusée: claim groupes '%s', reçus=%r, attendus=%r",
                       group_claim, received_groups, expected_groups)
        request.session.clear()
        raise HTTPException(status_code=403, detail="Aucun groupe RADIS autorisé n’est attribué à ce compte SSO.")
    profile_claims = user.pop("profile_claims", {})
    request.session.clear()
    # Keep personal claims server-side in PostgreSQL; the signed browser session
    # contains only the minimum identity and authorization data.
    request.session["radis_oidc_user"] = {
        key: user[key] for key in ("username", "display_name", "roles", "provider", "must_change_password")
    }
    client_ip, country_code = request_ip_and_country(request, settings)
    await anyio.to_thread.run_sync(
        record_external_login, user["username"], "oidc", client_ip, country_code,
        user["display_name"], True, profile_claims,
    )
    if "quotes" in user["roles"] or "admin" in user["roles"]:
        destination = "/"
    elif "stock" in user["roles"]:
        destination = "/stock"
    else:
        destination = "/invoices"
    return RedirectResponse(destination, status_code=303)


def _auth_settings() -> dict[str, Any]:
    settings = read_state(include_documents=False).get("app_settings", {})
    result = {key: settings.get(key) for key in ("auth_provider", "authentik_trusted_proxy_cidrs", "authentik_username_header", "authentik_groups_header", "authentik_country_header", "local_admin_fallback_enabled", "local_admin_ip_restriction_enabled", "local_admin_allowed_cidrs")}
    if result.get("auth_provider") in {"authentik", "oidc"}:
        result["local_admin_fallback_enabled"] = True
    return result


def _rate_limit_login(username: str, request: Request) -> None:
    host = request_ip_and_country(request, _auth_settings())[0] or "unknown"
    identity = hashlib.sha256(f"{host}|{username}".encode()).hexdigest()
    address = hashlib.sha256(host.encode()).hexdigest()
    try:
        with Redis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), socket_connect_timeout=2, socket_timeout=2) as redis:
            script = "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],900) end; return n"
            user_count = int(redis.eval(script, 1, f"radis:login:user:{identity}"))
            ip_count = int(redis.eval(script, 1, f"radis:login:ip:{address}"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Le service de connexion est indisponible.") from exc
    if user_count > 8 or ip_count > 60:
        raise HTTPException(status_code=429, detail="Trop de tentatives. Réessayez dans 15 minutes.")


@app.get("/api/auth/status")
def auth_status(request: Request) -> dict[str, Any]:
    settings = read_state(include_documents=False).get("app_settings", {})
    user = getattr(request.state, "user", None)
    defaults = seed_state()["app_settings"]
    public_settings = {key: settings.get(key) or defaults[key] for key in ("site_title", "page_title", "logo_url", "favicon_url")}
    appearance = {key: settings.get(key, defaults[key]) for key in ("ui_font_body_px", "ui_font_small_px", "ui_font_table_px", "ui_font_title_px", "ui_content_width_px", "ui_density")}
    response = {"provider": settings.get("auth_provider", "local"), "language": settings.get("language", "fr"),
            "time_zone": settings.get("time_zone", "Europe/Brussels"),
            "server_time": datetime.now(app_timezone(settings)).isoformat(timespec="seconds"),
            "version": app.version,
            "branding": public_settings,
            "appearance": appearance,
            "local_admin_fallback": settings.get("auth_provider") != "local",
            "authenticated": bool(user),
            "user": ({"username": user["username"], "display_name": user["display_name"],
                      "roles": user["roles"], "provider": user.get("provider"),
                      "must_change_password": bool(user.get("must_change_password"))} if user else None)}
    if user:
        try:
            manyfold_url = normalize_manyfold_url(settings.get("manyfold_url"))
        except ValueError:
            manyfold_url = ""
        try:
            tigerstudio_url = normalize_external_site_url(settings.get("tigerstudio_url"), "TigerStudio")
        except ValueError:
            tigerstudio_url = ""
        response["external_sites"] = {"manyfold": {
            "enabled": settings.get("manyfold_button_enabled") is True and bool(manyfold_url),
            "url": manyfold_url,
        }, "tigerstudio": {
            "enabled": settings.get("tigerstudio_button_enabled", defaults["tigerstudio_button_enabled"]) is True and bool(tigerstudio_url),
            "url": tigerstudio_url,
        }}
    return response


@app.get("/api/auth/profile")
def auth_profile(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Connexion requise.")
    if user.get("provider") != "oidc":
        return {"claims": {}}
    return {"claims": external_login_profile(user["username"], "oidc")}


@app.get("/api/version")
def app_version_status() -> dict[str, Any]:
    return {"version": app.version,
            "installed_release_url": public_release_url(app.version),
            "license_url": PUBLIC_LICENSE_URL,
            "update_check": latest_app_release()}


@app.post("/api/auth/login")
def auth_login(payload: dict[str, Any], request: Request) -> Response:
    username = str(payload.get("username") or "").strip().lower()
    if len(username) > 64:
        raise HTTPException(status_code=422, detail="Identifiants invalides.")
    password = str(payload.get("password") or "")
    if len(password) > 1024:
        raise HTTPException(status_code=422, detail="Identifiants invalides.")
    _rate_limit_login(username, request)
    auth_settings = _auth_settings()
    client_ip, country_code = request_ip_and_country(request, auth_settings)
    fallback_allowed = auth_settings.get("auth_provider") == "local" or local_admin_fallback_allowed(auth_settings, client_ip)
    authenticated = authenticate_and_create_session(username, password, auth_settings.get("auth_provider", "local"), client_ip, country_code, fallback_allowed)
    if not authenticated:
        if auth_settings.get("auth_provider") in {"authentik", "oidc"} and not fallback_allowed:
            raise HTTPException(status_code=403, detail="L’accès local de secours est désactivé ou refusé pour cette adresse IP.")
        if auth_settings.get("auth_provider") == "authentik":
            raise HTTPException(status_code=401, detail="Authentification Authentik requise; seul un administrateur local peut utiliser le secours.")
        if auth_settings.get("auth_provider") == "oidc":
            raise HTTPException(status_code=401, detail="Authentification SSO requise; seul un administrateur local peut utiliser le secours.")
        raise HTTPException(status_code=401, detail="Nom d’utilisateur ou mot de passe incorrect.")
    user, session_token, csrf_token = authenticated
    response = JSONResponse({"ok": True, "must_change_password": user["must_change_password"], "roles": user["roles"]})
    auth_cookie(response, session_token, csrf_token)
    return response


@app.post("/api/auth/logout")
def auth_logout(request: Request) -> Response:
    revoke_session(request.cookies.get(SESSION_COOKIE))
    if hasattr(request, "session"):
        request.session.clear()
    response = JSONResponse({"ok": True})
    clear_auth_cookies(response)
    return response


@app.post("/api/auth/password")
def change_password(payload: dict[str, Any], request: Request) -> Response:
    user = request.state.user
    if user.get("provider") != "local":
        raise HTTPException(status_code=409, detail="Le mot de passe est géré par Authentik.")
    current_password = str(payload.get("current_password") or "")
    new_password = str(payload.get("new_password") or "")
    if len(new_password) < 12 or len(new_password) > 1024:
        raise HTTPException(status_code=422, detail="Le nouveau mot de passe doit contenir au moins 12 caractères.")
    with LOCK:
        connection = current_connection()
        row = connection.execute("SELECT password_hash, must_change_password FROM radis_users WHERE username=%s AND enabled", (user["username"],)).fetchone()
        if not row or (not row[1] and not verify_password(row[0], current_password)):
            raise HTTPException(status_code=401, detail="Le mot de passe actuel est incorrect.")
        connection.execute("UPDATE radis_users SET password_hash=%s, must_change_password=FALSE, updated_at=now() WHERE username=%s", (hash_password(new_password), user["username"]))
        connection.execute("DELETE FROM radis_sessions WHERE username=%s", (user["username"],))
        audit_event(user["username"], "password_changed", user["username"])
    response = JSONResponse({"ok": True, "message": "Mot de passe modifié. Reconnectez-vous."})
    clear_auth_cookies(response)
    return response


@app.get("/api/auth/users")
def get_users() -> list[dict[str, Any]]:
    return local_users()


@app.post("/api/auth/users", status_code=201)
def create_user(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    auth_config = _auth_settings()
    try:
        username = normalize_username(payload.get("username"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    display_name = str(payload.get("display_name") or username).strip()
    try:
        roles = normalize_roles(payload.get("roles"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    primary_role = roles[0]
    if auth_config.get("auth_provider") in {"authentik", "oidc"} and (not auth_config.get("local_admin_fallback_enabled") or roles != ["admin"]):
        raise HTTPException(status_code=409, detail="En mode SSO, seuls des comptes locaux Admin de secours peuvent être créés, et uniquement si le secours local est activé.")
    password = str(payload.get("password") or "")
    if not display_name or len(display_name) > 120:
        raise HTTPException(status_code=422, detail="Nom affiché ou groupe invalide.")
    if len(password) < 12 or len(password) > 1024:
        raise HTTPException(status_code=422, detail="Le mot de passe temporaire doit contenir au moins 12 caractères.")
    try:
        with LOCK:
            connection = current_connection()
            connection.execute("INSERT INTO radis_users(username,display_name,password_hash,role,roles,must_change_password) VALUES (%s,%s,%s,%s,%s,TRUE)", (username, display_name, hash_password(password), primary_role, roles))
            audit_event(request.state.user["username"], "user_created", username, {"roles": roles})
    except Exception as exc:
        if "duplicate key" in str(exc).lower() or getattr(exc, "sqlstate", None) == "23505":
            raise HTTPException(status_code=409, detail="Ce nom d’utilisateur existe déjà.") from exc
        raise
    return {"username": username, "display_name": display_name, "roles": roles, "enabled": True, "must_change_password": True}


@app.put("/api/auth/users/{username}")
def update_user(username: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    try:
        username = normalize_username(username)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.") from exc
    try:
        roles = normalize_roles(payload.get("roles"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    primary_role = roles[0]
    auth_config = _auth_settings()
    if auth_config.get("auth_provider") in {"authentik", "oidc"} and roles != ["admin"]:
        raise HTTPException(status_code=409, detail="En mode SSO, un compte local de secours doit conserver uniquement le groupe Admin.")
    display_name = str(payload.get("display_name") or "").strip()
    enabled_value = payload.get("enabled")
    if not isinstance(enabled_value, bool):
        raise HTTPException(status_code=422, detail="L’état actif doit être un booléen.")
    enabled = enabled_value
    if not display_name or len(display_name) > 120:
        raise HTTPException(status_code=422, detail="Nom affiché ou groupe invalide.")
    actor = request.state.user["username"]
    if username == actor and ("admin" not in roles or not enabled):
        raise HTTPException(status_code=409, detail="Vous ne pouvez pas désactiver ou rétrograder votre propre compte.")
    with LOCK:
        connection = current_connection()
        row = connection.execute("SELECT roles,enabled FROM radis_users WHERE username=%s FOR UPDATE", (username,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
        if "admin" in row[0] and row[1] and ("admin" not in roles or not enabled):
            remaining = connection.execute("SELECT count(*) FROM radis_users WHERE roles @> ARRAY['admin']::TEXT[] AND enabled AND username<>%s", (username,)).fetchone()[0]
            if remaining < 1:
                raise HTTPException(status_code=409, detail="Il doit rester au moins un administrateur actif.")
        connection.execute("UPDATE radis_users SET display_name=%s,role=%s,roles=%s,enabled=%s,updated_at=now() WHERE username=%s", (display_name, primary_role, roles, enabled, username))
        if not enabled:
            connection.execute("DELETE FROM radis_sessions WHERE username=%s", (username,))
        audit_event(actor, "user_updated", username, {"roles": roles, "enabled": enabled})
    return {"username": username, "display_name": display_name, "roles": roles, "enabled": enabled}


@app.post("/api/auth/users/{username}/reset-password")
def reset_user_password(username: str, payload: dict[str, Any], request: Request) -> dict[str, str]:
    try:
        username = normalize_username(username)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.") from exc
    if username == request.state.user["username"]:
        raise HTTPException(status_code=409, detail="Utilisez la page Compte pour changer votre propre mot de passe.")
    password = str(payload.get("password") or "")
    if len(password) < 12 or len(password) > 1024:
        raise HTTPException(status_code=422, detail="Le mot de passe temporaire doit contenir au moins 12 caractères.")
    with LOCK:
        connection = current_connection()
        result = connection.execute("UPDATE radis_users SET password_hash=%s,must_change_password=TRUE,updated_at=now() WHERE username=%s", (hash_password(password), username))
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
        connection.execute("DELETE FROM radis_sessions WHERE username=%s", (username,))
        audit_event(request.state.user["username"], "user_password_reset", username)
    return {"message": "Mot de passe temporaire défini; changement obligatoire à la prochaine connexion."}


@app.delete("/api/auth/users/{username}")
def delete_user(username: str, request: Request) -> dict[str, bool]:
    try:
        username = normalize_username(username)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Utilisateur introuvable.") from exc
    actor = request.state.user["username"]
    if username == actor:
        raise HTTPException(status_code=409, detail="Vous ne pouvez pas supprimer votre propre compte.")
    with LOCK:
        connection = current_connection()
        row = connection.execute("SELECT roles,enabled FROM radis_users WHERE username=%s FOR UPDATE", (username,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Utilisateur introuvable.")
        if "admin" in row[0] and row[1] and connection.execute("SELECT count(*) FROM radis_users WHERE roles @> ARRAY['admin']::TEXT[] AND enabled AND username<>%s", (username,)).fetchone()[0] < 1:
            raise HTTPException(status_code=409, detail="Il doit rester au moins un administrateur actif.")
        audit_event(actor, "user_deleted", username, {"roles": row[0]})
        connection.execute("DELETE FROM radis_users WHERE username=%s", (username,))
    return {"ok": True}


app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR, check_dir=False), name="uploads")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/settings", response_class=HTMLResponse)
def settings_page() -> str:
    return (Path(__file__).parent / "static" / "settings.html").read_text(encoding="utf-8")


@app.get("/quotes", response_class=HTMLResponse)
def quotes_page() -> str:
    return (Path(__file__).parent / "static" / "quotes.html").read_text(encoding="utf-8")


@app.get("/invoices", response_class=HTMLResponse)
def invoices_page() -> str:
    return (Path(__file__).parent / "static" / "invoices.html").read_text(encoding="utf-8")


@app.get("/stock", response_class=HTMLResponse)
def stock_page() -> str:
    return (Path(__file__).parent / "static" / "stock.html").read_text(encoding="utf-8")


@app.get("/budget", response_class=HTMLResponse)
def budget_page() -> str:
    return (Path(__file__).parent / "static" / "budget.html").read_text(encoding="utf-8")


@app.get("/notifications", response_class=HTMLResponse)
def notifications_page() -> str:
    return (Path(__file__).parent / "static" / "notifications.html").read_text(encoding="utf-8")


@app.get("/api/notifications")
def get_notifications(request: Request) -> dict[str, Any]:
    roles = set(request.state.user.get("roles", []))
    if "admin" in roles:
        categories = {"stock", "billing"}
    else:
        categories = set()
        if "stock" in roles:
            categories.add("stock")
        if roles & {"billing", "budget"}:
            categories.add("billing")
    if not categories:
        return {"alerts": []}
    with connect_database() as connection:
        rows = connection.execute(
            """SELECT id,category,alert_type,title,message,target_url,triggered_at
               FROM radis_notifications WHERE is_active=TRUE AND category=ANY(%s::text[])
               ORDER BY category,triggered_at DESC""",
            (list(categories),),
        ).fetchall()
    return {"alerts": [{"id": row[0], "category": row[1], "type": row[2], "title": row[3],
                        "message": row[4], "target_url": row[5], "triggered_at": row[6].isoformat()}
                       for row in rows]}


@app.get("/api/email-delivery-alerts")
def get_email_delivery_alerts(request: Request) -> dict[str, int]:
    """Return only counts of unresolved latest document sends for visible nav badges."""
    roles = set(request.state.user.get("roles", []))
    document_types = []
    if "admin" in roles or "quotes" in roles:
        document_types.append("quote")
    if "admin" in roles or "billing" in roles:
        document_types.append("invoice")
    counts = {"quotes": 0, "invoices": 0}
    if not document_types:
        return counts
    with connect_database() as connection:
        rows = connection.execute(
            """WITH latest_per_recipient AS (
                   SELECT DISTINCT ON (document_type,document_id,lower(recipient))
                          document_type,document_id,
                          CASE WHEN status='sending' AND started_at < now()-interval '15 minutes' THEN 'uncertain' ELSE status END AS delivery_status
                   FROM radis_email_outbox
                   ORDER BY document_type,document_id,lower(recipient),created_at DESC,id DESC
               )
               SELECT document_type,count(DISTINCT document_id)
               FROM latest_per_recipient
               WHERE document_type=ANY(%s::text[]) AND delivery_status IN ('failed','uncertain')
               GROUP BY document_type""",
            (document_types,),
        ).fetchall()
    for document_type, count in rows:
        counts["quotes" if document_type == "quote" else "invoices"] = int(count)
    return counts


@app.get("/api/bootstrap")
def bootstrap() -> dict[str, Any]:
    state = read_state(include_documents=False)
    state.pop("quotes", None)
    state.pop("invoices", None)
    # Machine invoices and serial numbers are private Admin data. The quote
    # calculator only needs machine cost parameters from bootstrap.
    for machine in state.get("machines", {}).values():
        for key in ("serial_number", "invoice_storage_key", "invoice_original_name", "invoice_url"):
            machine.pop(key, None)
    private_settings = {"payment_iban", "auth_provider", "authentik_trusted_proxy_cidrs", "authentik_username_header",
                        "authentik_groups_header", "authentik_admin_group", "authentik_quotes_group", "authentik_billing_group",
                        "authentik_stock_group", "authentik_budget_group", "oidc_client_secret_encrypted", "oidc_well_known_url", "oidc_client_id",
                        "oidc_groups_claim", "oidc_admin_group", "oidc_quotes_group", "oidc_billing_group", "oidc_stock_group", "oidc_budget_group",
                        "oidc_scope", "local_admin_allowed_cidrs", "local_admin_fallback_enabled", "local_admin_ip_restriction_enabled",
                        "tigersystem_email", "tigersystem_password_encrypted", "tigersystem_password_saved"}
    private_settings |= {"notification_recipients", "notification_email_enabled", "notification_time",
                         "notification_frequency", "notification_weekday", "notification_weekdays",
                         "notifications_stock_enabled", "notifications_overdue_enabled"}
    state["app_settings"] = {key: value for key, value in state.get("app_settings", {}).items() if key not in private_settings}
    return state


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    state = read_state(include_documents=False)
    app_settings = dict(state["app_settings"])
    app_settings["oidc_client_secret_saved"] = bool(app_settings.pop("oidc_client_secret_encrypted", ""))
    app_settings["tigersystem_password_saved"] = bool(app_settings.pop("tigersystem_password_encrypted", ""))
    machines = {}
    for name, machine in state["machines"].items():
        safe_machine = dict(machine)
        file_key = safe_machine.get("invoice_storage_key", "")
        if file_key:
            from urllib.parse import urlencode
            safe_machine["invoice_url"] = "/api/settings/machine-invoice?" + urlencode({"machine": name})
        machines[name] = safe_machine
    return {"machines": machines, "catalog_sources": state["catalog_sources"],
            "manual_tariffs": state["manual_tariffs"], "electricity": state.get("electricity", {}),
            "app_settings": app_settings, "currency_rates": state.get("currency_rates", seed_state()["currency_rates"]), "smtp": public_smtp_settings()}


def decrypt_tigersystem_password(settings: dict[str, Any]) -> str:
    encrypted = str(settings.get("tigersystem_password_encrypted") or "")
    if not encrypted.startswith("fernet:v1:"):
        raise HTTPException(status_code=409, detail="Enregistrez le mot de passe TigerSystem dans Paramètres > Sources et machines.")
    try:
        return smtp_fernet().decrypt(encrypted.removeprefix("fernet:v1:").encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=503, detail="Impossible de déchiffrer le mot de passe TigerSystem; vérifiez la clé persistante du container.") from exc


@app.post("/api/settings/tigersystem/test")
def test_tigersystem_connection(payload: dict[str, Any]) -> dict[str, Any]:
    settings = read_state(include_documents=False).get("app_settings", {})
    email = str(payload.get("email") or settings.get("tigersystem_email") or "").strip()
    password = str(payload.get("password") or "")
    if not password:
        password = decrypt_tigersystem_password(settings)
    if len(email) > 254 or not valid_email(email):
        raise HTTPException(status_code=422, detail="L’adresse e-mail du compte TigerSystem est invalide.")
    if len(password) > 4096:
        raise HTTPException(status_code=422, detail="Le mot de passe TigerSystem dépasse la taille autorisée.")
    try:
        result = read_tigersystem_inventory(email, password)
    except TigerSystemError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        # A connection test is one-shot. Do not retain its token or inventory
        # after returning the test result, even if it used saved credentials.
        clear_tigersystem_credentials(email, password)
    return {"ok": True, "spool_count": result["count"]}


def normalize_uploaded_image(raw: bytes, asset_name: str) -> tuple[bytes, str, int, int]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(BytesIO(raw))
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Formats acceptés : PNG, JPEG et WebP. Les fichiers SVG et GIF ne sont pas acceptés.")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError("L’image dépasse la limite de 24 mégapixels.")
            image.seek(0)
            image = ImageOps.exif_transpose(image).convert("RGBA")
            image.load()
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("Le fichier envoyé n’est pas une image valide ou est trop volumineux à décoder.") from exc

    output = BytesIO()
    if asset_name == "logo":
        image.thumbnail((1200, 360), Image.Resampling.LANCZOS)
        image.save(output, format="WEBP", quality=88, method=6)
        content_type = "image/webp"
    else:
        image.thumbnail((128, 128), Image.Resampling.LANCZOS)
        square = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        square.alpha_composite(image, ((128-image.width)//2, (128-image.height)//2))
        square.save(output, format="PNG", optimize=True)
        content_type = "image/png"
    if output.tell() > MAX_IMAGE_OUTPUT_BYTES:
        raise ValueError("L’image redimensionnée dépasse la limite de 2 Mo.")
    return output.getvalue(), content_type, image.width, image.height


@app.post("/api/settings/assets/{asset_name}")
async def upload_site_asset(asset_name: str, request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
    if asset_name not in {"logo", "favicon"}:
        raise HTTPException(status_code=404, detail="Type d’image inconnu.")
    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError:
        content_length = 0
    if content_length > MAX_IMAGE_UPLOAD_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail="L’image ne peut pas dépasser 5 Mo.")
    raw = await file.read(MAX_IMAGE_UPLOAD_BYTES + 1)
    await file.close()
    if len(raw) > MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="L’image ne peut pas dépasser 5 Mo.")
    try:
        normalized, content_type, width, height = normalize_uploaded_image(raw, asset_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with LOCK:
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        filename = "logo.webp" if asset_name == "logo" else "favicon.png"
        destination = UPLOAD_DIR / filename
        temporary = UPLOAD_DIR / f".{filename}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(normalized)
        temporary.replace(destination)
        url = f"/uploads/{filename}"
        state = read_state(include_documents=False)
        setting_key = "logo_url" if asset_name == "logo" else "favicon_url"
        state["app_settings"][setting_key] = url
        write_state(state)
    return {"url": url, "content_type": content_type, "size_bytes": len(normalized), "width": width, "height": height}


@app.post("/api/settings/machine-invoice")
async def upload_machine_invoice(request: Request, machine: str = Form(...), file: UploadFile = File(...)) -> dict[str, Any]:
    if len(machine) > 80 or not machine.strip():
        raise HTTPException(status_code=422, detail="Sélectionnez une machine valide.")
    state = read_state(include_documents=False)
    if machine not in state.get("machines", {}):
        raise HTTPException(status_code=404, detail="Machine introuvable.")
    raw = await file.read(MAX_MACHINE_INVOICE_BYTES + 1)
    await file.close()
    if len(raw) > MAX_MACHINE_INVOICE_BYTES:
        raise HTTPException(status_code=413, detail="La facture de machine ne peut pas dépasser 10 Mo.")
    client_filename = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(client_filename).suffix.lower()
    content_type = "application/pdf"
    if suffix == ".pdf":
        if not raw.startswith(b"%PDF-"):
            raise HTTPException(status_code=422, detail="Le fichier PDF est invalide.")
        final_suffix, normalized = ".pdf", raw
    elif suffix in {".jpg", ".jpeg", ".png", ".webp"}:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                image = Image.open(BytesIO(raw))
                if image.format not in {"JPEG", "PNG", "WEBP"} or image.width * image.height > MAX_IMAGE_PIXELS:
                    raise ValueError("Format ou dimensions d’image non pris en charge.")
                image = ImageOps.exif_transpose(image).convert("RGB")
                image.thumbnail((3000, 3000), Image.Resampling.LANCZOS)
                image.load()
                buffer = BytesIO()
                image.save(buffer, format="JPEG", quality=88, optimize=True)
                normalized = buffer.getvalue()
            final_suffix, content_type = ".jpg", "image/jpeg"
        except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise HTTPException(status_code=422, detail="L’image de la facture est invalide ou trop volumineuse.") from exc
    else:
        raise HTTPException(status_code=422, detail="Formats acceptés : PDF, JPEG, PNG ou WebP.")
    machine_dir = DATA_DIR / "machine-documents"
    machine_dir.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid4().hex}{final_suffix}"
    destination = machine_dir / storage_key
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "wb") as handle:
        handle.write(normalized)
    with LOCK:
        current = read_state(include_documents=False)
        current_machine = current.get("machines", {}).get(machine)
        if current_machine is None:
            destination.unlink(missing_ok=True)
            raise HTTPException(status_code=404, detail="Machine supprimée pendant l’envoi.")
        old_key = current_machine.get("invoice_storage_key", "")
        current_machine.update({"invoice_storage_key": storage_key, "invoice_original_name": client_filename[:180] or "facture"})
        write_state(current)
        if old_key and re.fullmatch(r"[a-f0-9]{32}\.(pdf|jpg|jpeg|png|webp)", str(old_key)):
            (machine_dir / old_key).unlink(missing_ok=True)
        audit_event(request.state.user["username"], "machine_invoice_uploaded", machine, {"size_bytes": len(normalized), "content_type": content_type})
    from urllib.parse import urlencode
    return {"storage_key": storage_key, "filename": client_filename[:180] or "facture",
            "size_bytes": len(normalized), "url": "/api/settings/machine-invoice?" + urlencode({"machine": machine})}


@app.get("/api/settings/machine-invoice")
def get_machine_invoice(machine: str) -> Response:
    if len(machine) > 80:
        raise HTTPException(status_code=404, detail="Facture d’achat introuvable.")
    config = read_state(include_documents=False).get("machines", {}).get(machine)
    storage_key = str(config.get("invoice_storage_key", "")) if config else ""
    if not re.fullmatch(r"[a-f0-9]{32}\.(pdf|jpg|jpeg|png|webp)", storage_key):
        raise HTTPException(status_code=404, detail="Facture d’achat introuvable.")
    root = (DATA_DIR / "machine-documents").resolve()
    target = (root / storage_key).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404, detail="Facture d’achat introuvable.")
    mime = "application/pdf" if target.suffix == ".pdf" else "image/jpeg"
    name = re.sub(r"[^A-Za-z0-9_. -]", "_", str(config.get("invoice_original_name") or "facture"))[:120]
    return FileResponse(target, media_type=mime, filename=name, headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"})


@app.put("/api/settings")
def save_settings(payload: dict[str, Any]) -> dict[str, str]:
    machines = payload.get("machines")
    catalogs = payload.get("catalog_sources")
    tariffs = payload.get("manual_tariffs")
    settings_state = read_state(include_documents=False)
    stored_settings = settings_state.get("app_settings", seed_state()["app_settings"])
    submitted_settings = payload.get("app_settings", stored_settings)
    if not isinstance(submitted_settings, dict):
        raise HTTPException(status_code=422, detail="Les paramètres généraux doivent être un objet valide.")
    app_settings = dict(submitted_settings)
    for key in ("tigerstudio_url", "tigerstudio_button_enabled", "tigersystem_material_vat_enabled", "tigersystem_material_vat_rate"):
        if key not in app_settings:
            app_settings[key] = stored_settings.get(key, seed_state()["app_settings"][key])
    app_settings["time_zone"] = str(app_settings.get("time_zone") or stored_settings.get("time_zone") or "Europe/Brussels").strip()
    submitted_oidc_secret = str(app_settings.pop("oidc_client_secret", ""))
    clear_oidc_secret = bool(app_settings.pop("clear_oidc_client_secret", False))
    app_settings.pop("oidc_client_secret_saved", None)
    if submitted_oidc_secret:
        if len(submitted_oidc_secret) > 4096:
            raise HTTPException(status_code=422, detail="Le secret client OIDC dépasse la taille autorisée.")
        app_settings["oidc_client_secret_encrypted"] = "fernet:v1:" + smtp_fernet().encrypt(submitted_oidc_secret.encode("utf-8")).decode("ascii")
    elif clear_oidc_secret:
        app_settings["oidc_client_secret_encrypted"] = ""
    else:
        app_settings["oidc_client_secret_encrypted"] = stored_settings.get("oidc_client_secret_encrypted", "")
    submitted_tigersystem_password = str(app_settings.pop("tigersystem_password", ""))
    clear_tigersystem_password = bool(app_settings.pop("clear_tigersystem_password", False))
    app_settings.pop("tigersystem_password_saved", None)
    if submitted_tigersystem_password:
        if len(submitted_tigersystem_password) > 4096:
            raise HTTPException(status_code=422, detail="Le mot de passe TigerSystem dépasse la taille autorisée.")
        app_settings["tigersystem_password_encrypted"] = "fernet:v1:" + smtp_fernet().encrypt(submitted_tigersystem_password.encode("utf-8")).decode("ascii")
    elif clear_tigersystem_password:
        app_settings["tigersystem_password_encrypted"] = ""
    else:
        app_settings["tigersystem_password_encrypted"] = stored_settings.get("tigersystem_password_encrypted", "")
    tiger_cache_changed = any(
        stored_settings.get(key) != app_settings.get(key)
        for key in ("stock_source", "tigersystem_email", "tigersystem_password_encrypted")
    )
    if not isinstance(machines, dict) or not isinstance(catalogs, list) or not isinstance(tariffs, list):
        raise HTTPException(status_code=422, detail="Vérifiez les machines, catalogues et tarifs configurés.")
    if not machines:
        raise HTTPException(status_code=422, detail="Ajoutez au moins une machine.")
    try:
        stock_source = str(app_settings.get("stock_source") or "local").strip().lower()
        if stock_source not in {"local", "tigersystem"}:
            raise ValueError("Choisissez une source de stock valide.")
        app_settings["stock_source"] = stock_source
        tigersystem_email = str(app_settings.get("tigersystem_email") or "").strip()
        if len(tigersystem_email) > 254 or (tigersystem_email and not valid_email(tigersystem_email)):
            raise ValueError("L’adresse e-mail du compte TigerSystem est invalide.")
        app_settings["tigersystem_email"] = tigersystem_email
        if stock_source == "tigersystem" and (not tigersystem_email or not app_settings.get("tigersystem_password_encrypted")):
            raise ValueError("Configurez l’adresse e-mail et le mot de passe TigerSystem avant de choisir cette source.")
        manyfold_enabled = app_settings.get("manyfold_button_enabled", False)
        if not isinstance(manyfold_enabled, bool):
            raise ValueError("L’option du bouton Manyfold doit être une case à cocher valide.")
        manyfold_url = normalize_manyfold_url(app_settings.get("manyfold_url", ""))
        if manyfold_enabled and not manyfold_url:
            raise ValueError("Renseignez une URL valide avant d’afficher le bouton Manyfold.")
        app_settings["manyfold_button_enabled"] = manyfold_enabled
        app_settings["manyfold_url"] = manyfold_url
        tigerstudio_enabled = app_settings.get("tigerstudio_button_enabled", True)
        if not isinstance(tigerstudio_enabled, bool):
            raise ValueError("L’option du bouton TigerStudio doit être une case à cocher valide.")
        tigerstudio_url = normalize_external_site_url(app_settings.get("tigerstudio_url", "https://studio.tigersystem.io/"), "TigerStudio")
        if tigerstudio_enabled and not tigerstudio_url:
            raise ValueError("Renseignez une URL valide avant d’afficher le bouton TigerStudio.")
        app_settings["tigerstudio_button_enabled"] = tigerstudio_enabled
        app_settings["tigerstudio_url"] = tigerstudio_url
        tiger_vat_enabled = app_settings.get("tigersystem_material_vat_enabled", False)
        if not isinstance(tiger_vat_enabled, bool):
            raise ValueError("L’option d’ajout de TVA aux prix TigerSystem doit être une case à cocher valide.")
        try:
            tiger_vat_rate = float(app_settings.get("tigersystem_material_vat_rate", 21))
        except (TypeError, ValueError) as exc:
            raise ValueError("Le taux de TVA appliqué aux prix TigerSystem est invalide.") from exc
        if not math.isfinite(tiger_vat_rate) or not 0 <= tiger_vat_rate <= 100:
            raise ValueError("Le taux de TVA appliqué aux prix TigerSystem doit être compris entre 0 et 100 %.")
        app_settings["tigersystem_material_vat_enabled"] = tiger_vat_enabled
        app_settings["tigersystem_material_vat_rate"] = tiger_vat_rate
        for name, values in machines.items():
            if not str(name).strip():
                raise ValueError("Chaque machine doit avoir un nom.")
            if len(str(name)) > 80:
                raise ValueError("Le nom d’une machine ne peut dépasser 80 caractères.")
            for key in ("power_w", "purchase_eur", "life_hours", "maintenance_eur_h"):
                value = float(values[key])
                if not math.isfinite(value) or value > 1_000_000_000 or value < (0.01 if key == "life_hours" else 0):
                    raise ValueError(f"Valeur invalide pour {name}: {key}.")
            serial = str(values.get("serial_number", "")).strip()
            if len(serial) > 120 or "\n" in serial or "\r" in serial:
                raise ValueError(f"Le numéro de série de {name} est invalide.")
            values["serial_number"] = serial
            file_key = str(values.get("invoice_storage_key", ""))
            if file_key and not re.fullmatch(r"[a-f0-9]{32}\.(pdf|jpg|jpeg|png|webp)", file_key):
                raise ValueError(f"La facture d’achat de {name} est invalide.")
            values["invoice_storage_key"] = file_key
            original_filename = str(values.get("invoice_original_name", ""))
            if len(original_filename) > 180 or "\n" in original_filename or "\r" in original_filename:
                raise ValueError(f"Le nom de facture de {name} est invalide.")
            values["invoice_original_name"] = original_filename
        for source in catalogs:
            if not source.get("name", "").strip() or not source.get("url", "").strip() or len(source["name"]) > 100 or len(source["url"]) > 2048:
                raise ValueError("Chaque catalogue doit avoir un nom et une URL.")
            source["url"] = validate_catalog_url(normalize_esun_url(source["url"]))
            source["currency"] = str(source.get("currency", "EUR")).strip().upper()
            if source["currency"] not in {"", "EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY", "PLN"}:
                raise ValueError("Choisissez la devise utilisée par les prix de ce catalogue.")
            source["region"] = str(source.get("region") or "").strip()[:80]
            if not source.get("id"):
                source["id"] = uuid4().hex[:12]
        for tariff in tariffs:
            tariff_price = float(tariff["price_eur_kwh"])
            if not tariff.get("country", "").strip() or not tariff.get("region", "").strip() or not math.isfinite(tariff_price) or tariff_price < 0 or tariff_price > 1_000_000:
                raise ValueError("Vérifiez le pays, la région et le tarif électrique.")
            if not tariff.get("id"):
                tariff["id"] = uuid4().hex[:12]
        default_electricity_region = str(app_settings.get("electricity_default_region") or "").strip()
        available_regions = set(settings_state.get("electricity", {}).get("rates", {})) | {"Personnel"}
        available_tariffs = {f"tariff:{item.get('id')}" for item in tariffs if item.get("id")}
        if default_electricity_region and default_electricity_region not in available_regions | available_tariffs:
            raise ValueError("Choisissez un tarif électrique disponible pour les nouveaux devis.")
        app_settings["electricity_default_region"] = default_electricity_region
        personal_electricity_rate = app_settings.get("electricity_personal_rate_eur_kwh")
        if personal_electricity_rate in (None, ""):
            app_settings["electricity_personal_rate_eur_kwh"] = None
        else:
            personal_electricity_rate = float(personal_electricity_rate)
            if not math.isfinite(personal_electricity_rate) or not 0 <= personal_electricity_rate <= 1_000_000:
                raise ValueError("Le tarif électrique personnel doit être compris entre 0 et 1 000 000 EUR/kWh.")
            app_settings["electricity_personal_rate_eur_kwh"] = personal_electricity_rate
        for key in ("quote_title", "invoice_title", "default_validity", "site_title", "page_title"):
            if not str(app_settings.get(key, "")).strip():
                raise ValueError(f"Le réglage {key} ne peut pas être vide.")
            if len(str(app_settings[key])) > 120:
                raise ValueError(f"Le réglage {key} ne peut dépasser 120 caractères.")
        if len(app_settings["time_zone"]) > 80:
            raise ValueError("Le fuseau horaire ne peut dépasser 80 caractères.")
        try:
            ZoneInfo(app_settings["time_zone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Fuseau horaire invalide; utilisez un identifiant IANA tel que Europe/Brussels ou UTC.") from exc
        for key, default, minimum, maximum in (
            ("ui_font_body_px", 16, 12, 20), ("ui_font_small_px", 11, 9, 16),
            ("ui_font_table_px", 10, 9, 16), ("ui_font_title_px", 26, 22, 34),
            ("ui_content_width_px", 1460, 1000, 1800),
        ):
            value = float(app_settings.get(key, default))
            if not math.isfinite(value) or not value.is_integer() or not minimum <= value <= maximum:
                raise ValueError(f"Le réglage {key} doit être un nombre entier compris entre {minimum} et {maximum}.")
            app_settings[key] = int(value)
        if app_settings.get("ui_density", "standard") not in {"compact", "standard", "comfortable"}:
            raise ValueError("La densité de l’interface doit être compact, standard ou confortable.")
        prefix = str(app_settings.get("quote_prefix", ""))
        if len(prefix) > 24 or (prefix and not re.fullmatch(r"[A-Za-z0-9_-]+", prefix)):
            raise ValueError("Le préfixe de devis doit contenir au plus 24 caractères (lettres, chiffres, tiret ou souligné).")
        invoice_prefix = str(app_settings.get("invoice_prefix", "RADIS-F"))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", invoice_prefix):
            raise ValueError("Le préfixe de facture doit contenir de 1 à 24 caractères (lettres, chiffres, tiret ou souligné).")
        payment_terms_days = int(app_settings.get("payment_terms_days", 30))
        if payment_terms_days < 0 or payment_terms_days > 365:
            raise ValueError("Le délai de paiement doit être compris entre 0 et 365 jours.")
        for key, limit in (("legal_name", 160), ("legal_address", 600), ("legal_vat_number", 40),
                           ("contact_email", 254), ("contact_phone", 60), ("contact_website", 240)):
            if len(str(app_settings.get(key, ""))) > limit:
                raise ValueError(f"Le champ {key} dépasse sa longueur maximale.")
        if app_settings.get("contact_email") and not valid_email(str(app_settings.get("contact_email"))):
            raise ValueError("L’adresse e-mail de contact est invalide.")
        if "\r" in str(app_settings.get("contact_phone", "")) or "\n" in str(app_settings.get("contact_phone", "")):
            raise ValueError("Le numéro de téléphone de contact est invalide.")
        base_url = str(app_settings.get("public_base_url", "")).strip().rstrip("/")
        if base_url:
            parsed_base = urlsplit(base_url)
            if parsed_base.scheme != "https" or not parsed_base.netloc or parsed_base.username or parsed_base.password or parsed_base.query or parsed_base.fragment or parsed_base.path not in {"", "/"}:
                raise ValueError("Le domaine public doit être une origine HTTPS sans chemin, identifiants, paramètres ou fragment.")
        app_settings["public_base_url"] = base_url
        guest_link_days = int(app_settings.get("guest_link_days", 90))
        if not 1 <= guest_link_days <= 365:
            raise ValueError("La durée de validité des liens invités doit être comprise entre 1 et 365 jours.")
        app_settings["guest_link_days"] = guest_link_days
        payment_iban = normalize_iban(app_settings.get("payment_iban", ""))
        if payment_iban and not valid_iban(payment_iban):
            raise ValueError("L’IBAN doit être complet et valide (contrôle IBAN incorrect).")
        app_settings["payment_iban"] = payment_iban
        vat = float(app_settings.get("default_vat", 0))
        if not math.isfinite(vat) or vat < 0 or vat > 100:
            raise ValueError("La TVA par défaut doit être comprise entre 0 et 100 %.")
        company_country = str(app_settings.get("company_country", "BE")).upper().strip()
        if company_country not in {"BE", "FR", "OTHER"}:
            raise ValueError("Choisissez la Belgique, la France ou un autre pays pour le siège de l’entreprise.")
        vat_regime = str(app_settings.get("vat_regime", "standard")).strip()
        if vat_regime not in {"standard", "be_small_business", "fr_franchise_base"}:
            raise ValueError("Le régime de TVA sélectionné n’est pas pris en charge.")
        if vat_regime == "be_small_business" and company_country != "BE":
            raise ValueError("Le régime belge de franchise doit être associé à une entreprise établie en Belgique.")
        if vat_regime == "fr_franchise_base" and company_country != "FR":
            raise ValueError("La franchise en base française doit être associée à une entreprise établie en France.")
        app_settings["company_country"] = company_country
        app_settings["vat_regime"] = vat_regime
        default_labor = float(app_settings.get("default_labor_eur_h", 0))
        if not math.isfinite(default_labor) or default_labor < 0 or default_labor > 1_000_000:
            raise ValueError("Le tarif de main-d’œuvre doit être compris entre 0 et 1 000 000 EUR/h.")
        app_settings["default_labor_eur_h"] = default_labor
        default_failure = float(app_settings.get("default_failure_rate", 0))
        if not math.isfinite(default_failure) or default_failure < 0 or default_failure > 99:
            raise ValueError("Le taux d’échec par défaut doit être compris entre 0 et 99 %.")
        app_settings["default_failure_rate"] = default_failure
        fee_templates = app_settings.get("custom_fee_templates", [])
        if not isinstance(fee_templates, list) or len(fee_templates) > 100:
            raise ValueError("La liste des frais prédéfinis doit contenir au maximum 100 lignes.")
        normalized_templates = []
        for fee in fee_templates:
            if not isinstance(fee, dict):
                raise ValueError("Chaque frais prédéfini doit contenir un nom et un prix.")
            fee_name = str(fee.get("name") or "").strip()
            fee_description = str(fee.get("description") or "").strip()
            fee_price = float(fee.get("price_eur", 0))
            if not fee_name or len(fee_name) > 200 or "\n" in fee_name or "\r" in fee_name:
                raise ValueError("Le nom d’un frais prédéfini doit contenir entre 1 et 200 caractères.")
            if len(fee_description) > 500:
                raise ValueError("La description d’un frais prédéfini ne peut pas dépasser 500 caractères.")
            if not math.isfinite(fee_price) or fee_price < 0 or fee_price > 1_000_000_000:
                raise ValueError("Le prix d’un frais prédéfini doit être compris entre 0 et 1 000 000 000 EUR.")
            normalized_templates.append({"name": fee_name, "description": fee_description, "price_eur": fee_price})
        app_settings["custom_fee_templates"] = normalized_templates
        if app_settings.get("currency", "EUR") not in {"EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY"}:
            raise ValueError("Devise non prise en charge.")
        supported_rates = read_state(include_documents=False).get("currency_rates", {}).get("rates", {"EUR": 1})
        if app_settings.get("currency", "EUR") not in supported_rates:
            raise ValueError("Aucun taux BCE disponible pour cette devise. Actualisez d’abord les sources.")
        if app_settings.get("language", "fr") not in {"fr", "en"}:
            raise ValueError("Langue non prise en charge.")
        provider = str(app_settings.get("auth_provider", "local"))
        if provider not in {"local", "authentik", "oidc"}:
            raise ValueError("Le fournisseur d’authentification doit être local, Authentik ou OIDC.")
        proxy_cidrs = app_settings.get("authentik_trusted_proxy_cidrs", [])
        if isinstance(proxy_cidrs, str):
            proxy_cidrs = [line.strip() for line in proxy_cidrs.splitlines() if line.strip()]
        if not isinstance(proxy_cidrs, list) or len(proxy_cidrs) > 32:
            raise ValueError("Renseignez au maximum 32 réseaux de proxy Authentik.")
        for cidr in proxy_cidrs:
            ipaddress.ip_network(str(cidr), strict=False)
        if provider == "authentik" and not proxy_cidrs:
            raise ValueError("Ajoutez l’adresse ou le réseau du proxy Authentik avant d’activer ce mode.")
        app_settings["authentik_trusted_proxy_cidrs"] = [str(value).strip() for value in proxy_cidrs]
        for key, default in (("authentik_username_header", "X-authentik-username"), ("authentik_groups_header", "X-authentik-groups")):
            header = str(app_settings.get(key) or default).strip()
            if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", header):
                raise ValueError("Un nom d’en-tête Authentik est invalide.")
            app_settings[key] = header
        for key, default in (("authentik_admin_group", "Admin"), ("authentik_quotes_group", "Devis"), ("authentik_billing_group", "Facturation"), ("authentik_stock_group", "GestionStock"), ("authentik_budget_group", "Budget")):
            group = str(app_settings.get(key) or default).strip()
            if not group or len(group) > 120 or "\n" in group or "\r" in group:
                raise ValueError("Le nom d’un groupe Authentik est invalide.")
            app_settings[key] = group
        country_header = str(app_settings.get("authentik_country_header") or "X-GeoIP-Country-Code").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", country_header):
            raise ValueError("L’en-tête de pays transmis par le proxy n’est pas valide.")
        app_settings["authentik_country_header"] = country_header
        fallback_enabled = app_settings.get("local_admin_fallback_enabled", True)
        restrict_admin_ip = app_settings.get("local_admin_ip_restriction_enabled", False)
        if not isinstance(fallback_enabled, bool) or not isinstance(restrict_admin_ip, bool):
            raise ValueError("Les options de secours administrateur doivent être des cases à cocher valides.")
        app_settings["local_admin_fallback_enabled"] = True
        app_settings["local_admin_ip_restriction_enabled"] = restrict_admin_ip
        admin_cidrs = app_settings.get("local_admin_allowed_cidrs", [])
        if isinstance(admin_cidrs, str):
            admin_cidrs = [line.strip() for line in admin_cidrs.splitlines() if line.strip()]
        if not isinstance(admin_cidrs, list) or len(admin_cidrs) > 32:
            raise ValueError("Configurez au maximum 32 réseaux autorisés pour le secours local.")
        app_settings["local_admin_allowed_cidrs"] = [str(value).strip() for value in admin_cidrs]
        for cidr in admin_cidrs:
            ipaddress.ip_network(str(cidr), strict=False)
        if restrict_admin_ip and not admin_cidrs:
            raise ValueError("Ajoutez au moins un réseau IP avant d’activer la restriction de l’administrateur local.")
        for key, default in (("oidc_admin_group", "Admin"), ("oidc_quotes_group", "Devis"), ("oidc_billing_group", "Facturation"), ("oidc_stock_group", "GestionStock"), ("oidc_budget_group", "Budget")):
            group = str(app_settings.get(key) or default).strip()
            if not group or len(group) > 120 or "\n" in group or "\r" in group:
                raise ValueError("Le nom d’un groupe OIDC est invalide.")
            app_settings[key] = group
        claim = str(app_settings.get("oidc_groups_claim") or "groups").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", claim):
            raise ValueError("Le nom de la claim de groupes OIDC est invalide.")
        app_settings["oidc_groups_claim"] = claim
        scope = str(app_settings.get("oidc_scope") or "openid email groups").strip()
        if "openid" not in scope.split() or len(scope) > 300:
            raise ValueError("Les scopes OIDC doivent inclure openid.")
        app_settings["oidc_scope"] = scope
        if provider == "oidc":
            app_settings["oidc_fqdn"] = normalize_oidc_fqdn(app_settings.get("oidc_fqdn"))
            issuer = str(app_settings.get("oidc_well_known_url") or "").strip()
            parsed_issuer = urlsplit(issuer)
            if parsed_issuer.scheme != "https" or not parsed_issuer.netloc or parsed_issuer.username or parsed_issuer.password or len(issuer) > 2048:
                raise ValueError("Saisissez l’URL HTTPS du document OIDC well-known du fournisseur.")
            if not str(app_settings.get("oidc_client_id") or "").strip() or len(str(app_settings.get("oidc_client_id"))) > 240:
                raise ValueError("Saisissez un Application ID OIDC valide.")
            if not app_settings.get("oidc_client_secret_encrypted"):
                raise ValueError("Enregistrez le secret client OIDC avant d’activer ce fournisseur.")
            oidc_redirect_uri(app_settings)
        for key, default, minimum, maximum in (("stock_qr_label_mm", 24, 15, 50), ("stock_label_width_mm", 54, 20, 100), ("stock_label_height_mm", 17, 10, 60)):
            value = float(app_settings.get(key, default))
            if not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError("Vérifiez le format des étiquettes de stock.")
            app_settings[key] = value
        printer_name = str(app_settings.get("stock_label_printer_name", "")).strip()
        if len(printer_name) > 120 or "\r" in printer_name or "\n" in printer_name:
            raise ValueError("Le nom de l’imprimante d’étiquettes est invalide.")
        app_settings["stock_label_printer_name"] = printer_name
        private_networks = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"))
        for label_kind, label_name in (("round", "l’imprimante QR"), ("description", "l’imprimante descriptive")):
            enabled_key = f"stock_{label_kind}_printer_enabled"
            ip_key = f"stock_{label_kind}_printer_ip"
            model_key = f"stock_{label_kind}_printer_model"
            printer_enabled = app_settings.get(enabled_key, False)
            if not isinstance(printer_enabled, bool):
                raise ValueError("L’option d’impression réseau doit être une case à cocher valide.")
            printer_ip = str(app_settings.get(ip_key, "")).strip()
            printer_model = str(app_settings.get(model_key, "QL-820NWB")).strip()
            if len(printer_ip) > 45 or "\n" in printer_ip or "\r" in printer_ip:
                raise ValueError("L’adresse IP de l’imprimante Brother est invalide.")
            if printer_ip:
                try:
                    parsed_printer_ip = ipaddress.ip_address(printer_ip)
                except ValueError as exc:
                    raise ValueError("Saisissez une adresse IPv4 privée pour l’imprimante Brother.") from exc
                if parsed_printer_ip.version != 4 or not any(parsed_printer_ip in network for network in private_networks):
                    raise ValueError("L’imprimante doit utiliser une adresse IPv4 privée du réseau local.")
            if printer_model not in {"QL-810W", "QL-820NWB"}:
                raise ValueError("Choisissez un modèle Brother QL-810W ou QL-820NWB.")
            if printer_enabled and not printer_ip:
                raise ValueError(f"Renseignez l’adresse IP privée de {label_name} avant d’activer l’impression directe.")
            app_settings[enabled_key] = printer_enabled
            app_settings[ip_key] = printer_ip
            app_settings[model_key] = printer_model
        for key in ("notifications_stock_enabled", "notifications_overdue_enabled", "notification_email_enabled"):
            if not isinstance(app_settings.get(key, True if key != "notification_email_enabled" else False), bool):
                raise ValueError("Les options de notification doivent être des cases à cocher valides.")
            app_settings[key] = bool(app_settings.get(key, True if key != "notification_email_enabled" else False))
        recipients = app_settings.get("notification_recipients", [])
        if isinstance(recipients, str):
            recipients = [value.strip() for value in re.split(r"[,;\r\n]+", recipients) if value.strip()]
        if not isinstance(recipients, list) or len(recipients) > 20:
            raise ValueError("Configurez au maximum 20 adresses e-mail de notification.")
        normalized_recipients = []
        for recipient in recipients:
            address = str(recipient or "").strip()
            if len(address) > 254 or not valid_email(address):
                raise ValueError("Une adresse e-mail de notification est invalide.")
            if address.casefold() not in {value.casefold() for value in normalized_recipients}:
                normalized_recipients.append(address)
        app_settings["notification_recipients"] = normalized_recipients
        if app_settings.get("notification_email_enabled") and not normalized_recipients:
            raise ValueError("Ajoutez au moins une adresse avant d’activer les e-mails de notification.")
        frequency = str(app_settings.get("notification_frequency", "daily"))
        if frequency not in {"daily", "weekly", "selected_days"}:
            raise ValueError("La fréquence des notifications doit être quotidienne, hebdomadaire ou personnalisée.")
        app_settings["notification_frequency"] = frequency
        weekday = int(app_settings.get("notification_weekday", 0))
        if not 0 <= weekday <= 6:
            raise ValueError("Choisissez un jour de semaine valide.")
        app_settings["notification_weekday"] = weekday
        weekdays = app_settings.get("notification_weekdays", [weekday])
        if not isinstance(weekdays, list) or len(weekdays) > 7:
            raise ValueError("Sélectionnez un ou plusieurs jours de la semaine.")
        normalized_weekdays = sorted({int(value) for value in weekdays})
        if any(value < 0 or value > 6 for value in normalized_weekdays):
            raise ValueError("Un jour sélectionné est invalide.")
        if frequency == "selected_days" and not normalized_weekdays:
            raise ValueError("Sélectionnez au moins un jour pour le récapitulatif personnalisé.")
        app_settings["notification_weekdays"] = normalized_weekdays or [weekday]
        notification_time = str(app_settings.get("notification_time") or "08:00").strip()
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", notification_time):
            raise ValueError("L’heure du récapitulatif doit être au format HH:MM.")
        app_settings["notification_time"] = notification_time
        if app_settings.get("logo_url") not in {"/static/logo.svg", "/uploads/logo.webp"}:
            raise ValueError("Le logo doit être choisi parmi le logo intégré ou le fichier envoyé.")
        if app_settings.get("favicon_url") not in {"/static/favicon.svg", "/uploads/favicon.png"}:
            raise ValueError("Le favicon doit être choisi parmi le favicon intégré ou le fichier envoyé.")
        smtp_config = payload.get("smtp", {})
        effective_smtp = read_smtp_settings()
        if isinstance(smtp_config, dict):
            effective_smtp.update({key: value for key, value in smtp_config.items() if key in {"host", "port", "security", "sender_email"}})
        effective_sender = str(effective_smtp.get("sender_email") or "").strip()
        if app_settings.get("notification_email_enabled"):
            if not str(effective_smtp.get("host") or "").strip() or not effective_sender or not valid_email(effective_sender):
                raise ValueError("Configurez un serveur SMTP et une adresse d’expéditeur valides pour activer le récapitulatif.")
            if not 1 <= int(effective_smtp.get("port") or 0) <= 65535 or effective_smtp.get("security") not in {"starttls", "ssl", "none"}:
                raise ValueError("Vérifiez le port et la sécurité SMTP avant d’activer le récapitulatif.")
        if smtp_config:
            port = int(smtp_config.get("port", 587))
            if not 1 <= port <= 65535 or smtp_config.get("security", "starttls") not in {"starttls", "ssl", "none"}:
                raise ValueError("Vérifiez le port et le mode de sécurité SMTP.")
            if any(len(str(smtp_config.get(key, ""))) > limit for key, limit in (("host", 255), ("username", 320), ("password", 4096), ("sender_name", 120))):
                raise ValueError("Un réglage SMTP dépasse sa longueur maximale autorisée.")
            sender = str(smtp_config.get("sender_email", "")).strip()
            if sender and not valid_email(sender):
                raise ValueError("L’adresse e-mail d’expédition est invalide.")
            sender_name = str(smtp_config.get("sender_name", ""))
            if len(sender_name) > 120 or "\r" in sender_name or "\n" in sender_name:
                raise ValueError("Le nom d’expéditeur SMTP est invalide.")
    except (TypeError, KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with LOCK:
        state = read_state(include_documents=False)
        previous_provider = state.get("app_settings", {}).get("auth_provider", "local")
        state["machines"] = machines
        previous_catalogs = {str(item.get("id", item.get("name", "catalogue"))): item
                             for item in state.get("catalog_sources", []) if isinstance(item, dict)}
        catalog_states = state.get("catalog_sync", {}).get("sources", {})
        if isinstance(catalog_states, dict):
            for source in catalogs:
                source_id = str(source.get("id", source.get("name", "catalogue")))
                previous = previous_catalogs.get(source_id, {})
                if previous and (previous.get("url") != source.get("url") or previous.get("currency", "EUR") != source.get("currency", "EUR")):
                    current_source_state = catalog_states.get(source_id)
                    if isinstance(current_source_state, dict):
                        current_source_state.update({"url": source.get("url", ""), "status": "pending",
                                                     "last_error": None, "rate_limited": False, "retry_at": None,
                                                     "rate_limit_attempts": 0})
        state["catalog_sources"] = catalogs
        state["manual_tariffs"] = tariffs
        state["app_settings"] = {**state.get("app_settings", seed_state()["app_settings"]), **app_settings}
        if previous_provider != provider:
            current_connection().execute("DELETE FROM radis_sessions")
        write_state(state)
        try:
            write_printer_allowlist(configured_printer_ips(state.get("app_settings", {})))
        except (OSError, RuntimeError):
            # A stale/empty policy only causes the bridge to reject printing;
            # never roll back otherwise valid application settings for it.
            LOGGER.exception("Impossible d’actualiser la liste des IP d’imprimantes autorisées")
        if smtp_config:
            save_smtp_settings(smtp_config)
    if tiger_cache_changed:
        clear_tigersystem_cache()
    return {"status": "saved", "message": "Réglages enregistrés."}


@app.post("/api/settings/test-smtp")
def test_smtp(payload: dict[str, Any]) -> dict[str, str]:
    recipient = str(payload.get("recipient", "")).strip()
    if not valid_email(recipient):
        raise HTTPException(status_code=422, detail="Saisissez une adresse e-mail valide pour recevoir le test.")
    config = read_smtp_settings()
    if not config.get("sender_email") or not valid_email(config["sender_email"]):
        raise HTTPException(status_code=422, detail="Enregistrez une adresse d’expéditeur valide dans les paramètres SMTP.")
    message = EmailMessage()
    message["Subject"] = "Test de configuration SMTP — RADIS Laboratory"
    message["From"] = formataddr((config.get("sender_name", ""), config["sender_email"]), charset="utf-8")
    message["To"] = recipient
    message.set_content("Cet e-mail confirme que la configuration SMTP de RADIS Laboratory fonctionne.")
    try:
        smtp_send(message, config)
    except (OSError, smtplib.SMTPException, SMTPDeliveryUncertain, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Échec du test SMTP : {exc}") from exc
    return {"status": "sent", "message": f"E-mail de test envoyé à {recipient}."}


@app.post("/api/calculate")
def calculate_endpoint(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        state = read_state(include_documents=False)
        inputs = prepare_calculation_inputs(payload, state, allow_saved_vat=True)
        canonicalize_stock_materials(inputs, inputs["exchange_rate"])
        return calculate(inputs)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise HTTPException(status_code=422, detail=f"Données invalides: {exc}") from exc


@app.post("/api/refresh")
def refresh_endpoint() -> dict[str, str]:
    try:
        job, already_active = enqueue_background_task("app.tasks.refresh_sources_task", "catalog-refresh", 3600)
    except Exception as exc:
        LOGGER.exception("Mise en file de l’actualisation impossible")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; actualisation non lancée.") from exc
    return {"status": "started", "job_id": job.id,
            "message": "Actualisation déjà en cours." if already_active else "Actualisation lancée; les données valides restent visibles pendant le traitement."}


@app.post("/api/catalogs/discover", status_code=202)
def discover_catalogs_endpoint(payload: dict[str, Any]) -> dict[str, str]:
    query = str(payload.get("query") or "").strip()
    if not query or len(query) > 500:
        raise HTTPException(status_code=422, detail="Saisissez une marque connue ou une URL HTTPS publique.")
    query_key = hashlib.sha256(query.casefold().encode("utf-8")).hexdigest()[:32]
    try:
        job, already_active = enqueue_background_task(
            "app.tasks.discover_catalogs_task", "catalog-discovery", 3600,
            unique_key=query_key, task_args=(query,),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        LOGGER.exception("Recherche de catalogues impossible à mettre en file")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; recherche non lancée.") from exc
    return {"status": "started", "job_id": job.id,
            "message": "Recherche déjà en cours." if already_active else "Recherche lancée dans le worker."}


@app.get("/api/jobs/{job_id}")
def get_background_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    try:
        result = background_job_status(job_id)
    except Exception as exc:
        LOGGER.exception("Lecture de l’état de tâche %s impossible", job_id)
        raise HTTPException(status_code=503, detail="La file Redis est indisponible.") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Tâche introuvable ou expirée.")
    return result


@app.get("/api/jobs")
def list_background_jobs() -> dict[str, Any]:
    try:
        return {"jobs": background_job_history()}
    except Exception as exc:
        LOGGER.exception("Lecture de l’historique des tâches impossible")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible.") from exc


@app.post("/api/jobs/{job_id}/retry", status_code=202)
def retry_background_job_endpoint(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    try:
        job, already_active = retry_background_job(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        LOGGER.exception("Relance de la tâche %s impossible", job_id)
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; relance non lancée.") from exc
    return {"job_id": job.id, "status": "started" if already_active else "queued",
            "already_active": already_active, "retry_of": job_id}


def post_update_health_check(language: str = "fr") -> dict[str, Any]:
    """Check database, saved settings, document files and worker queue access."""
    english = language == "en"
    checks: dict[str, dict[str, Any]] = {}
    try:
        with connect_database() as connection:
            database_name, schema_version = connection.execute(
                "SELECT current_database(), COALESCE((SELECT MAX(version) FROM radis_schema_version), 0)"
            ).fetchone()
            required_tables = (
                "radis_app_state", "radis_quotes", "radis_invoices", "radis_users", "radis_sessions",
                "radis_auth_bootstrap", "radis_guest_links", "radis_audit_log", "radis_login_activity",
                "radis_stock_filaments", "radis_stock_materials", "radis_stock_categories",
                "radis_stock_movements", "radis_schema_version",
            )
            rows = connection.execute(
                "SELECT name, to_regclass(name) IS NOT NULL FROM unnest(%s::text[]) AS tables(name)",
                (list(required_tables),),
            ).fetchall()
            missing_tables = [name for name, exists in rows if not exists]
            version = int(schema_version or 0)
            schema_ok = not missing_tables and version >= CURRENT_SCHEMA_VERSION
            schema_note = f"schéma {version} (application attend au moins {CURRENT_SCHEMA_VERSION})"
            if english:
                schema_note = f"schema {version} (application requires at least {CURRENT_SCHEMA_VERSION})"
            if missing_tables:
                schema_note += (f"; missing tables: {', '.join(missing_tables)}" if english
                                else f"; tables absentes : {', '.join(missing_tables)}")
            checks["database"] = {
                "status": "ok" if schema_ok else "error",
                "detail": (f"PostgreSQL accessible — base {database_name}, {schema_note}." if not english
                           else f"PostgreSQL accessible — database {database_name}, {schema_note}."),
            }
    except Exception:
        LOGGER.exception("Diagnostic post-mise à jour : contrôle PostgreSQL impossible")
        checks["database"] = {"status": "error", "detail": "PostgreSQL connection or schema check failed." if english else "Connexion PostgreSQL ou lecture du schéma impossible."}

    try:
        state = read_state(include_documents=False)
        settings = state.get("app_settings")
        if not isinstance(settings, dict):
            raise ValueError("Réglages applicatifs absents.")
        settings_count = len(settings)
        catalog_count = len(state.get("catalog_sources", [])) if isinstance(state.get("catalog_sources"), list) else 0
        machine_count = len(state.get("machines", {})) if isinstance(state.get("machines"), dict) else 0
        checks["settings"] = {
            "status": "ok",
            "detail": (f"Settings loaded ({settings_count} fields, {catalog_count} catalogues, {machine_count} printers)." if english
                       else f"Réglages chargés ({settings_count} paramètres, {catalog_count} catalogues, {machine_count} machines)."),
        }
    except Exception:
        LOGGER.exception("Diagnostic post-mise à jour : lecture des réglages impossible")
        checks["settings"] = {"status": "error", "detail": "Application settings could not be read from PostgreSQL." if english else "Les réglages applicatifs n’ont pas pu être lus dans PostgreSQL."}

    document_dir_ok = QUOTE_DIR.is_dir() and os.access(QUOTE_DIR, os.R_OK | os.W_OK | os.X_OK)
    if not document_dir_ok:
        checks["documents"] = {"status": "error", "detail": "The quote and invoice folder is missing or not readable and writable." if english else "Le répertoire des devis et factures est absent ou inaccessible en lecture/écriture."}
    else:
        try:
            state = read_state(include_documents=True)
            accessible = 0
            inaccessible: list[str] = []
            total = 0
            for kind, records in (("Devis", state.get("quotes", [])), ("Factures", state.get("invoices", []))):
                for record in records if isinstance(records, list) else []:
                    total += 1
                    document_id = str(record.get("id") or "") if isinstance(record, dict) else ""
                    if not document_id.isalnum():
                        if len(inaccessible) < 5:
                            inaccessible.append(f"{kind} sans identifiant valide")
                        continue
                    if kind == "Devis":
                        pdf_path, json_path = quote_file_paths(record, document_id)
                    else:
                        pdf_path, json_path = invoice_paths(record, document_id)
                    try:
                        roots = (QUOTE_DIR.resolve(), (DATA_DIR / "quotes").resolve())
                        if pdf_path.is_symlink() or json_path.is_symlink():
                            raise ValueError("Document symbolique non autorisé.")
                        pdf_resolved = pdf_path.resolve(strict=True)
                        json_resolved = json_path.resolve(strict=True)
                        if not any(pdf_resolved.is_relative_to(root) for root in roots):
                            raise ValueError("Chemin PDF hors du dossier des documents.")
                        if not any(json_resolved.is_relative_to(root) for root in roots):
                            raise ValueError("Chemin JSON hors du dossier des documents.")
                        document = read_quote_file(record) if kind == "Devis" else read_invoice_file(record)
                        with pdf_path.open("rb") as handle:
                            pdf_header = handle.read(5)
                        valid = bool(document) and pdf_header == b"%PDF-" and os.access(json_path, os.R_OK)
                    except (OSError, ValueError):
                        valid = False
                    if valid:
                        accessible += 1
                    elif len(inaccessible) < 5:
                        inaccessible.append(str(record.get("number") or record.get("invoice_number") or document_id))
            missing = total - accessible
            checks["documents"] = {
                "status": "error" if missing else "not_applicable" if total == 0 else "ok",
                "detail": (("Document folder accessible; there are no saved documents to check." if english else "Répertoire accessible; aucun document enregistré à contrôler.") if total == 0 else
                           (f"{accessible}/{total} quote(s) and invoice(s) are readable (JSON and PDF files)." if english else f"{accessible}/{total} devis et factures lisibles (fichiers JSON et PDF).") +
                           ((f" Documents to check: {', '.join(inaccessible)}" if english else f" Documents à vérifier : {', '.join(inaccessible)}") if inaccessible else "")),
                "document_count": total,
                "accessible_count": accessible,
                "inaccessible_count": missing,
            }
        except Exception:
            LOGGER.exception("Diagnostic post-mise à jour : contrôle des documents impossible")
            checks["documents"] = {"status": "error", "detail": "Could not check the saved quotes or invoices." if english else "Les devis ou factures n’ont pas pu être contrôlés."}

    try:
        connection = redis_connection()
        try:
            connection.ping()
            from rq import Queue, Worker

            queue = Queue(os.getenv("RQ_QUEUE", "radis-background"), connection=connection)
            workers = Worker.all(connection=connection)
            checks["worker"] = {
                "status": "ok" if workers else "warning",
                "detail": (f"Redis accessible; {len(workers)} worker(s) detected, {queue.count} task(s) queued." if english
                           else f"Redis accessible; {len(workers)} worker(s) détecté(s), {queue.count} tâche(s) en attente."),
            }
        finally:
            connection.close()
    except Exception:
        LOGGER.exception("Diagnostic post-mise à jour : contrôle Redis impossible")
        checks["worker"] = {"status": "error", "detail": "Redis or the background queue is inaccessible." if english else "Redis ou la file de tâches est inaccessible."}

    failed = sum(check["status"] == "error" for check in checks.values())
    warned = any(check["status"] == "warning" for check in checks.values())
    return {"version": app.version, "checked_at": now_iso(),
            "status": "error" if failed else "warning" if warned else "ok", "checks": checks}


@app.get("/api/system/health-check")
def run_post_update_health_check(language: str = "fr") -> dict[str, Any]:
    if language not in {"fr", "en"}:
        language = "fr"
    return post_update_health_check(language)


class DefaultSiteLogo(Flowable):
    """Draw the bundled RADIS SVG mark as vector shapes in PDFs."""
    def __init__(self) -> None:
        super().__init__()
        self.width = 64 * mm
        self.height = self.width * 150 / 560

    def wrap(self, available_width: float, available_height: float) -> tuple[float, float]:
        return min(self.width, available_width), self.height

    def draw(self) -> None:
        canvas = self.canv
        canvas.saveState()
        canvas.scale(self.width / 560, self.width / 560)
        canvas.setFillColor(colors.HexColor("#14283f"))
        canvas.roundRect(4, 4, 142, 142, 30, fill=1, stroke=0)
        canvas.setFillColor(colors.HexColor("#b8e0dd"))
        mark = canvas.beginPath()
        mark.moveTo(40, 39); mark.lineTo(40, 111); mark.lineTo(57, 111); mark.lineTo(106, 66)
        mark.lineTo(106, 111); mark.lineTo(124, 111); mark.lineTo(124, 39); mark.lineTo(107, 39)
        mark.lineTo(58, 84); mark.lineTo(58, 39); mark.close()
        canvas.drawPath(mark, fill=1, stroke=0)
        canvas.setFillColor(colors.HexColor("#14283f"))
        text = canvas.beginText(176, 67)
        text.setFont("Helvetica-Bold", 42); text.setCharSpace(1); text.textLine("RADIS")
        canvas.drawText(text)
        canvas.setFillColor(colors.HexColor("#137a78"))
        text = canvas.beginText(178, 31)
        text.setFont("Helvetica-Bold", 21); text.setCharSpace(2); text.textLine("LABORATORY")
        canvas.drawText(text)
        canvas.restoreState()


def site_logo_flowable(app_settings: dict[str, Any]) -> Flowable:
    """Return the configured local logo, with a vector RADIS fallback."""
    if app_settings.get("logo_url") == "/uploads/logo.webp":
        logo_path = UPLOAD_DIR / "logo.webp"
        try:
            with Image.open(logo_path) as source:
                if source.width * source.height > MAX_IMAGE_PIXELS:
                    raise ValueError("Logo trop volumineux.")
                raster = source.convert("RGBA")
                image_buffer = BytesIO()
                raster.save(image_buffer, format="PNG", optimize=True)
            image_buffer.seek(0)
            image_reader = ImageReader(image_buffer)
            image_width, image_height = image_reader.getSize()
            scale = min((64 * mm) / image_width, (20 * mm) / image_height)
            image_buffer.seek(0)
            logo = PDFImage(image_buffer, width=image_width * scale, height=image_height * scale)
            logo.hAlign = "LEFT"
            return logo
        except (OSError, ValueError, UnidentifiedImageError):
            pass
    return DefaultSiteLogo()


def make_pdf(quote: dict[str, Any], document_type: str = "quote") -> bytes:
    invoice = quote if document_type == "invoice" else None
    if invoice:
        quote = invoice["quote_snapshot"]
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=18 * mm, leftMargin=18 * mm, topMargin=17 * mm, bottomMargin=17 * mm)
    styles = getSampleStyleSheet()
    navy, teal = colors.HexColor("#14283f"), colors.HexColor("#137a78")
    app_settings = (invoice or {}).get("app_settings", quote.get("app_settings", {}))
    language = quote.get("language") or app_settings.get("language", "fr")
    currency = quote.get("currency") or app_settings.get("currency", "EUR")
    quote_title = app_settings.get("invoice_title" if invoice else "quote_title", "Facture — Impression 3D" if invoice else "Devis — Impression 3D")
    if language == "en" and quote_title == ("Facture — Impression 3D" if invoice else "Devis — Impression 3D"):
        quote_title = "3D Printing Invoice" if invoice else "3D Printing Quote"
    currency_decimals = 0 if currency == "JPY" else 2
    def tr(fr: str, en: str) -> str:
        return en if language == "en" else fr
    def amount(value: Any) -> str:
        return f"{currency} {float(value or 0):.{currency_decimals}f}"
    story = [site_logo_flowable(app_settings), Spacer(1, 3 * mm)]
    if str(app_settings.get("legal_name") or "").strip():
        story.append(Paragraph(escape(str(app_settings["legal_name"]).strip()), styles["Title"]))
    story.extend([Paragraph(escape(quote_title), styles["Heading2"]), Spacer(1, 5 * mm)])
    client = invoice.get("bill_to", {}) if invoice else quote.get("client", {})
    doc_number = invoice.get("invoice_number") if invoice else quote["number"]
    doc_date = invoice.get("invoice_date") if invoice else quote["date"]
    story.append(Paragraph(f"{tr('N° de facture', 'Invoice no.') if invoice else tr('Référence du devis', 'Quote reference')} : {escape(str(doc_number))}{'' if invoice else f' v{quote.get("version", 1)}'} &nbsp;&nbsp;&nbsp; {tr('Date', 'Date')} : {escape(str(doc_date))}", styles["Normal"]))
    if invoice:
        story.append(Paragraph(f"{tr('Échéance', 'Due date')} : {escape(str(invoice.get('due_date', '')))} &nbsp;&nbsp;&nbsp; {tr('Devis d’origine', 'Source quote')} : {escape(str(invoice.get('source_quote_number', '')))}", styles["Normal"]))
        seller_address = escape(str(app_settings.get("legal_address") or "").strip()).replace("\n", "<br/>")
        legal_details = [seller_address, f"{tr('N° TVA', 'VAT no.')} : {escape(str(app_settings.get('legal_vat_number')))}" if app_settings.get("legal_vat_number") else ""]
        if any(legal_details):
            story.append(Paragraph("<br/>".join(item for item in legal_details if item), styles["Normal"]))
        invoice_address = escape(str(client.get("address") or "")).replace("\n", "<br/>")
        buyer_vat = f"<br/>{tr('N° TVA', 'VAT no.')} : {escape(str(client.get('vat_number')))}" if client.get("vat_number") else ""
        story.append(Paragraph(f"{tr('Facturer à', 'Bill to')} : {escape(str(client.get('name') or '—'))}<br/>{tr('E-mail', 'Email')} : {escape(str(client.get('email') or '—'))}<br/>{invoice_address}{buyer_vat}", styles["Normal"]))
        if invoice.get("status") == "cancelled":
            story.append(Paragraph(tr("FACTURE ANNULÉE", "CANCELLED INVOICE"), styles["Heading2"]))
        elif invoice.get("status") == "paid":
            paid_at = str(invoice.get("paid_at") or "")[:10]
            payment_label = tr("PAYÉE", "PAID")
            if paid_at:
                payment_label += f" · {tr('le', 'on')} {escape(paid_at)}"
            story.append(Paragraph(payment_label, styles["Heading2"]))
    else:
        story.append(Paragraph(f"{tr('Client', 'Client')} : {escape(str(client.get('name') or '—'))}<br/>{tr('E-mail', 'Email')} : {escape(str(client.get('email') or '—'))}<br/>{tr('Validité', 'Validity')} : {escape(str(client.get('validity') or ('30 jours' if language == 'fr' else '30 days')))}", styles["Normal"]))
    document = invoice or quote
    author = re.sub(r"[\r\n]+", " ", str(document.get("created_by") or "").strip())[:120]
    story.append(Paragraph(f"{tr('Établi par', 'Prepared by')} : {escape(author or tr('Non renseigné', 'Not recorded'))}", styles["Normal"]))
    updated_by = re.sub(r"[\r\n]+", " ", str(quote.get("updated_by") or "").strip())[:120]
    if not invoice and updated_by and updated_by != author:
        story.append(Paragraph(f"{tr('Dernière modification par', 'Last updated by')} : {escape(updated_by)}", styles["Normal"]))
    contact_parts = []
    if app_settings.get("contact_email"):
        contact_parts.append(f"{tr('E-mail', 'Email')} : {escape(str(app_settings['contact_email']))}")
    if app_settings.get("contact_phone"):
        contact_parts.append(f"{tr('Téléphone', 'Phone')} : {escape(str(app_settings['contact_phone']))}")
    if app_settings.get("contact_website"):
        contact_parts.append(f"{tr('Site web', 'Website')} : {escape(str(app_settings['contact_website']))}")
    if contact_parts:
        story.append(Paragraph("<br/>".join(contact_parts), styles["Normal"]))
    if quote.get("description"):
        description = escape(str(quote["description"])).replace("\n", "<br/>")
        story.extend([Spacer(1, 3 * mm), Paragraph(f"{tr('Projet', 'Project')} : {description}", styles["Normal"])])
    story.append(Spacer(1, 7 * mm))
    calc, inputs = quote["calculation"], quote["inputs"]
    region = str(inputs.get("region", "tarif personnel"))
    if language == "en":
        region = {"Wallonie": "Wallonia", "Belgique": "Belgium", "Flandre": "Flanders", "Bruxelles": "Brussels", "Personnel": "Custom"}.get(region, region)
    rows = [[tr("Désignation", "Description"), tr("Détail", "Details"), tr("Montant", "Amount")]]
    designation_style = ParagraphStyle("MaterialDesignation", parent=styles["BodyText"], fontName="Helvetica", fontSize=8, leading=10)
    for item in calc.get("materials", []):
        parts = [item.get("brand") or "", item.get("product") or "Filament", item.get("color") or "", item.get("format") or ""]
        if item.get("sku"):
            parts.append(f"{tr('Réf.', 'Ref.')} {item['sku']}")
        if language == "en":
            parts = [{"Bobine": "Spool", "Recharge": "Refill", "Format non précisé": "Unspecified format"}.get(str(part), part) for part in parts]
        if item.get("stock_label"):
            parts.append(f"{tr('Bobine du stock', 'Stock spool')} : {item['stock_label']}")
        designation = Paragraph("<br/>".join(escape(str(part)) for part in parts if part), designation_style)
        rows.append([designation, f"{item['grams']:.0f} g", amount(item['cost'])])
    for fee in inputs.get("other_fees", []):
        name = escape(str(fee.get("name") or tr("Frais", "Fee")))
        description = escape(str(fee.get("description") or "")).replace("\n", "<br/>")
        fee_label = f"<b>{name}</b>" + (f"<br/><font size='7' color='#526a7d'>{description}</font>" if description else "")
        rows.append([Paragraph(fee_label, designation_style), f"{fee.get('quantity', 1)} × {amount(fee.get('price_eur', 0))}", amount(float(fee.get('quantity', 1))*float(fee.get('price_eur', 0)))])
    if inputs.get("other_fees") or calc.get("other", 0):
        rows.append([tr("Total autres frais", "Other costs total"), "", amount(calc['other'])])
    rows.extend([
            [tr("Filament — total", "Filament — total"), f"{calc['material_grams']:.0f} g", amount(calc['material'])],
            [tr("Électricité", "Electricity"), f"{inputs.get('hours', 0)} h, {region}", amount(calc['electricity'])],
            [tr("Amortissement machine", "Machine depreciation"), tr("Durée d'impression", "Print duration"), amount(calc['depreciation'])],
            [tr("Entretien", "Maintenance"), tr("Durée d'impression", "Print duration"), amount(calc['maintenance'])],
            [tr("Main-d’œuvre", "Labor"), f"{inputs.get('labor_minutes', 0)} min", amount(calc['labor'])],
            [tr("Provision pour échecs", "Failure allowance"), f"{float(inputs.get('failure_rate', 0))*100:.1f} %", amount(calc['failure'])]])
    table = Table(rows, colWidths=[72 * mm, 58 * mm, 40 * mm], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), navy), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                               ("GRID", (0, 0), (-1, -1), .35, colors.HexColor("#d4dee7")), ("ALIGN", (-1, 0), (-1, -1), "RIGHT"),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f7fa")]),
                               ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    amount_ht, vat_total, gross_total = sale_totals(calc, inputs, currency)
    summary = [[tr("Quantité", "Quantity"), str(inputs.get("quantity", 1))], [tr("Coût total", "Total cost"), amount(calc['total'])],
               [tr("Prix unitaire HT", "Unit price excl. VAT"), amount(calc['sale_ht_each'])],
               [tr("Total HT du lot", "Job total excl. VAT"), amount(amount_ht)],
               [tr("Taux de TVA", "VAT rate"), f"{float(inputs.get('vat_rate', 0))*100:.1f} %"],
               [tr("Montant TVA", "VAT amount"), amount(vat_total)],
               [tr("Prix unitaire TTC", "Unit price incl. VAT"), amount(calc['sale_ttc_each'])],
               [tr("Total TTC", "Total incl. VAT"), amount(gross_total)]]
    summary_table = Table(summary, colWidths=[120 * mm, 50 * mm])
    summary_table.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("LINEABOVE", (0, 7), (-1, 7), 1, teal),
                                       ("TEXTCOLOR", (0, 7), (-1, 7), teal), ("FONTNAME", (0, 7), (-1, 7), "Helvetica-Bold"),
                                       ("FONTSIZE", (0, 7), (-1, 7), 13), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    footer_text = tr("Facture établie à partir du devis et des coordonnées enregistrés.", "Invoice issued from the saved quote and billing details.") if invoice else tr("Prix calculé selon les paramètres et tarifs enregistrés à la date du devis.", "Price calculated from the settings and rates saved on the quote date.")
    story.extend([table, Spacer(1, 6 * mm), summary_table])
    vat_mention = invoice.get("vat_mention", "") if invoice else ""
    if not invoice and float(inputs.get("vat_rate", 0) or 0) == 0:
        vat_mention = vat_regime_mention(
            str(app_settings.get("company_country", "BE")),
            str(app_settings.get("vat_regime", "standard")),
            quote.get("date") or quote.get("created_at"),
            language,
        )
    if vat_mention:
        story.extend([
            Spacer(1, 3 * mm),
            Paragraph(f"<b>{tr('Mention TVA', 'VAT note')} :</b> {escape(str(vat_mention))}", styles["Normal"]),
        ])
    if invoice:
        payment = invoice_payment_details(invoice)
        payment_iban = format_iban(payment.get("iban"))
        payment_reference = str(payment.get("reference") or invoice.get("invoice_number") or "")
        if payment_iban and payment_reference:
            payment_style = ParagraphStyle("PaymentDetails", parent=styles["BodyText"], fontSize=9, leading=12)
            payment_rows = [
                [Paragraph(tr("Coordonnées de paiement", "Payment details"), styles["Heading3"]), ""],
                [Paragraph(f"<b>{tr('IBAN', 'IBAN')}</b>", payment_style), Paragraph(escape(payment_iban), payment_style)],
                [Paragraph(f"<b>{tr('Communication libre', 'Unstructured payment reference')}</b>", payment_style), Paragraph(escape(payment_reference), payment_style)],
            ]
            payment_table = Table(payment_rows, colWidths=[52 * mm, 118 * mm], hAlign="LEFT")
            payment_table.setStyle(TableStyle([
                ("SPAN", (0, 0), (1, 0)), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e7f1f0")),
                ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#f6f9fb")),
                ("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#cddbdc")),
                ("INNERGRID", (0, 1), (-1, -1), .35, colors.HexColor("#d4dee7")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            story.extend([Spacer(1, 8 * mm), KeepTogether([payment_table])])
    retention_days = max(1, min(365, int(app_settings.get("guest_link_days", 90))))
    online_retention = tr(
        f"Si un lien de consultation est envoyé, l’accès en ligne reste ouvert pendant {retention_days} jours après son envoi.",
        f"If a viewer link is sent, online access remains available for {retention_days} days after it is sent.",
    )
    story.extend([Spacer(1, 6 * mm), Paragraph(escape(online_retention), styles["Italic"]),
                  Spacer(1, 2 * mm), Paragraph(footer_text, styles["Italic"])])
    doc.build(story)
    return output.getvalue()


def prefetch_tigersystem_inventory(inputs: dict[str, Any]) -> tuple[dict[str, Any] | None, tuple[str, str, str] | None]:
    """Fetch TigerSystem inventory before entering a database write lock."""
    materials = inputs.get("materials", []) if isinstance(inputs, dict) else []
    if not isinstance(materials, list):
        return None, None
    uses_tigersystem = any(
        isinstance(line, dict) and str(line.get("stock_filament_id") or "").startswith("tigersystem:")
        for line in materials
    )
    if not uses_tigersystem:
        return None, None
    settings = read_state(include_documents=False).get("app_settings", {})
    if settings.get("stock_source") != "tigersystem":
        raise HTTPException(status_code=409, detail="Reconnectez le stock TigerSystem pour modifier ce devis.")
    email = str(settings.get("tigersystem_email") or "")
    encrypted_password = str(settings.get("tigersystem_password_encrypted") or "")
    try:
        inventory = read_tigersystem_inventory(email, decrypt_tigersystem_password(settings))
    except TigerSystemError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return inventory, ("tigersystem", email, encrypted_password)


def discard_untrusted_tiger_metadata(inputs: dict[str, Any]) -> None:
    """Remove provider identifiers and internal markers supplied by the browser."""
    materials = inputs.get("materials", []) if isinstance(inputs, dict) else []
    if not isinstance(materials, list):
        return
    for line in materials:
        if isinstance(line, dict):
            line.pop("_preserve_tiger_snapshot", None)
            line.pop("stock_external_source", None)
            line.pop("stock_external_id", None)


def validate_archived_tigersystem_materials(previous_lines: Any, submitted_lines: Any) -> None:
    """Require a fresh Tiger selection or an explicit manual price on recalculation."""
    if not isinstance(previous_lines, list) or not isinstance(submitted_lines, list):
        return
    for previous in previous_lines:
        if not isinstance(previous, dict):
            continue
        archived = (
            previous.get("stock_external_source") == "tigersystem"
            or (previous.get("catalog_source") == "stock" and previous.get("format") == "TigerSystem")
        )
        if not archived:
            continue
        previous_label = str(previous.get("stock_label") or "").strip()
        previous_product = str(previous.get("product") or "").strip().casefold()
        matches = []
        for candidate in submitted_lines:
            if not isinstance(candidate, dict) or candidate.get("catalog_source") != "stock":
                continue
            candidate.pop("_preserve_tiger_snapshot", None)
            candidate.pop("stock_external_source", None)
            candidate.pop("stock_external_id", None)
            candidate_label = str(candidate.get("stock_label") or "").strip()
            candidate_product = str(candidate.get("product") or "").strip().casefold()
            same_line = bool(previous_label and candidate_label == previous_label)
            same_line = same_line or bool(not previous_label and previous_product and candidate_product == previous_product)
            if same_line:
                matches.append(candidate)
        for candidate in matches:
            try:
                grams = float(candidate.get("model_g") or 0) + float(candidate.get("support_g") or 0)
                manual_price = float(candidate.get("price_eur_kg") or 0)
            except (TypeError, ValueError, OverflowError):
                grams, manual_price = 0, 0
            if grams <= 0:
                continue
            selected_stock_id = str(candidate.get("stock_filament_id") or "")
            if selected_stock_id.startswith("tigersystem:") or re.fullmatch(r"[a-f0-9]{32}", selected_stock_id):
                continue
            if (candidate.get("price_is_manual") is True and math.isfinite(manual_price)
                    and 0 <= manual_price <= 1_000_000):
                # Retain the descriptive snapshot for the quote, but never
                # restore a provider-side identifier into a saved document.
                candidate["_preserve_tiger_snapshot"] = True
                candidate["stock_label"] = candidate_label or previous_label
                candidate["format"] = "TigerSystem"
                continue
            raise HTTPException(
                status_code=409,
                detail="Cette matière provient d’une bobine TigerSystem enregistrée. Sélectionnez de nouveau la bobine ou saisissez explicitement un prix manuel avant de recalculer.",
            )


def tigersystem_quote_material_multiplier(settings: dict[str, Any]) -> float:
    if settings.get("tigersystem_material_vat_enabled") is not True:
        return 1.0
    try:
        rate = float(settings.get("tigersystem_material_vat_rate", 21))
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(rate) or not 0 <= rate <= 100:
        return 1.0
    return 1.0 + rate / 100.0


def canonicalize_stock_materials(
    inputs: dict[str, Any],
    exchange_rate: float,
    *,
    tigersystem_inventory: dict[str, Any] | None = None,
    tigersystem_config: tuple[str, str, str] | None = None,
) -> None:
    input_lines = inputs.get("materials", [])
    if not isinstance(input_lines, list):
        raise HTTPException(status_code=422, detail="Les lignes de matières doivent être une liste.")
    for line in input_lines:
        if not isinstance(line, dict):
            raise HTTPException(status_code=422, detail="Chaque ligne de matière doit être un objet valide.")
        preserve_tiger_snapshot = line.pop("_preserve_tiger_snapshot", False) is True
        line.pop("stock_external_source", None)
        line.pop("stock_external_id", None)
        item_id = str(line.get("stock_filament_id") or "")
        if not item_id:
            if not preserve_tiger_snapshot:
                line.pop("stock_label", None)
            continue
        if item_id.startswith("tigersystem:"):
            settings = read_state(include_documents=False).get("app_settings", {})
            if settings.get("stock_source") != "tigersystem":
                raise HTTPException(status_code=409, detail="Reconnectez le stock TigerSystem pour modifier ce devis.")
            email = str(settings.get("tigersystem_email") or "")
            encrypted_password = str(settings.get("tigersystem_password_encrypted") or "")
            if tigersystem_config is not None and tigersystem_config != ("tigersystem", email, encrypted_password):
                raise HTTPException(status_code=409, detail="Les paramètres TigerSystem ont changé pendant le calcul. Réessayez le devis.")
            inventory = tigersystem_inventory
            if inventory is None:
                if current_connection() is not None:
                    raise HTTPException(status_code=503, detail="Le stock TigerSystem doit être relu avant l’enregistrement du devis. Réessayez.")
                try:
                    inventory = read_tigersystem_inventory(email, decrypt_tigersystem_password(settings))
                except TigerSystemError as exc:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc
            external_id = item_id.removeprefix("tigersystem:")
            spool = next((row for row in inventory["filaments"]
                          if row.get("external_source") == "tigersystem" and row.get("external_id") == external_id), None)
            if not spool or float(spool.get("remaining_weight_g") or 0) <= 0:
                raise HTTPException(status_code=409, detail="La bobine TigerSystem sélectionnée n’est plus disponible.")
            try:
                supplied_price = float(line.get("price_eur_kg") or 0)
            except (TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(status_code=422, detail="Le prix du filament TigerSystem est invalide.") from exc
            if not math.isfinite(supplied_price) or supplied_price < 0 or supplied_price > 1_000_000:
                raise HTTPException(status_code=422, detail="Le prix du filament TigerSystem est hors limites.")
            if line.get("price_is_manual"):
                price_eur_kg = supplied_price
            elif spool.get("purchase_cost_eur") is not None:
                price_eur_kg = (float(spool["purchase_cost_eur"]) * exchange_rate * 1000
                                / max(1.0, float(spool.get("initial_weight_g") or 1000))
                                * tigersystem_quote_material_multiplier(settings))
            else:
                raise HTTPException(status_code=422, detail="Aucun prix TigerSystem n’est associé à ce produit. Saisissez un prix forcé au kg.")
            parts = [str(value).strip() for value in (spool.get("brand"), spool.get("material"), spool.get("product_key"), spool.get("color"), spool.get("sku")) if value]
            line.update({
                "brand": str(spool.get("brand") or ""),
                "product": str(spool.get("material") or "Filament"),
                "color": str(spool.get("color") or ""),
                "sku": str(spool.get("sku") or ""),
                "format": "TigerSystem",
                "catalog_source": "stock",
                "price_eur_kg": price_eur_kg,
            })
            line.pop("price_is_manual", None)
            line.pop("stock_filament_id", None)
            line["stock_label"] = " · ".join(parts)[:300]
            continue
        if not re.fullmatch(r"[a-f0-9]{32}", item_id):
            raise HTTPException(status_code=422, detail="La bobine sélectionnée est invalide.")
        query = """SELECT brand,material,color,sku,lot_code,purchase_cost_eur,initial_weight_g
                   FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL"""
        connection = current_connection()
        if connection is None:
            with connect_database() as connection:
                row = connection.execute(query, (item_id,)).fetchone()
        else:
            row = connection.execute(query, (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=409, detail="La bobine sélectionnée n’est plus disponible dans le stock.")
        parts = [str(value).strip() for value in (row[0], row[1], row[2], row[3] or row[4]) if value]
        label = " · ".join(parts)
        line.update({
            "brand": str(row[0] or ""),
            "product": str(row[1] or "Filament"),
            "color": str(row[2] or ""),
            "sku": str(row[3] or ""),
            "format": "Stock",
            "catalog_source": "stock",
            "price_eur_kg": float(row[5] or 0) * exchange_rate * 1000 / max(1.0, float(row[6] or 0)),
        })
        line["stock_label"] = label[:300]


@app.post("/api/quotes")
def create_quote(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if "inputs" not in payload or "client" not in payload or not isinstance(payload.get("client"), dict) or not isinstance(payload.get("inputs"), dict):
        raise HTTPException(status_code=422, detail="Les champs client et inputs sont requis.")
    client_input = payload["client"]
    if len(str(client_input.get("name", ""))) > 200 or len(str(client_input.get("email", ""))) > 254 or len(str(client_input.get("validity", ""))) > 100 or len(str(payload.get("description", ""))) > 4000:
        raise HTTPException(status_code=422, detail="Un champ du devis dépasse la longueur maximale autorisée.")
    if client_input.get("email") and not valid_email(str(client_input["email"])):
        raise HTTPException(status_code=422, detail="L’adresse e-mail du client est invalide.")
    tiger_inventory, tiger_config = prefetch_tigersystem_inventory(payload["inputs"])
    with LOCK:
        state = read_state()
        try:
            inputs = prepare_calculation_inputs(payload["inputs"], state)
            discard_untrusted_tiger_metadata(inputs)
            canonicalize_stock_materials(inputs, inputs["exchange_rate"],
                                         tigersystem_inventory=tiger_inventory, tigersystem_config=tiger_config)
            calc = calculate(inputs)
        except (TypeError, ValueError, ZeroDivisionError) as exc:
            raise HTTPException(status_code=422, detail="Données de devis invalides.") from exc
        settings = state["app_settings"]
        local_now = datetime.now(app_timezone(settings))
        prefix = settings["quote_prefix"].strip()
        period = local_now.strftime("%Y%m")
        sequences = state.setdefault("quote_sequences", {})
        try:
            sequence = max(1, int(sequences.get(period, 1)))
        except (TypeError, ValueError):
            sequence = 1
        pattern = re.compile(rf"(?:[A-Za-z0-9_-]+-)?{period}-(\d+)$")
        for saved in state.get("quotes", []):
            match = pattern.search(str(saved.get("number") or ""))
            if match:
                sequence = max(sequence, int(match.group(1)) + 1)
        number = f"{prefix + '-' if prefix else ''}{period}-{sequence:04d}"
        sequences[period] = sequence + 1
        client = {"name": str(client_input.get("name") or "").strip(), "email": str(client_input.get("email") or "").strip(),
                  "validity": str(client_input.get("validity") or settings["default_validity"]).strip()}
        currency = settings.get("currency", "EUR")
        rate = float(state.get("currency_rates", {}).get("rates", {}).get(currency, 1))
        quote = {"id": uuid4().hex, "number": number, "version": 1, "currency": currency, "exchange_rate": rate,
                 "language": settings.get("language", "fr"),
                 "date": local_now.strftime("%d/%m/%Y"), "client": client, "description": str(payload.get("description") or "").strip(), "inputs": inputs,
                 "calculation": calc, "created_at": now_iso(), "electricity_snapshot": state.get("electricity"),
                 "catalog_snapshot": state.get("catalog_sync"), "app_settings": document_settings_snapshot(settings), "versions": [],
                 "created_by": request.state.user["username"],
                 "quote_pdf_version": QUOTE_PDF_VERSION}
        pdf = make_pdf(quote)
        archive_dir = QUOTE_DIR / f"{local_now:%Y/%m/%d}"
        archive_dir.mkdir(parents=True, exist_ok=True)
        pdf_path, json_path = archive_dir / f"{quote['id']}.pdf", archive_dir / f"{quote['id']}.json"
        pdf_path.write_bytes(pdf)
        json_path.write_text(json.dumps(quote, ensure_ascii=False, indent=2), encoding="utf-8")
        state.setdefault("quotes", []).insert(0, {k: quote[k] for k in ("id", "number", "version", "date", "created_at", "created_by", "client", "description", "inputs", "calculation", "currency", "exchange_rate", "language", "quote_pdf_version")} | {"pdf_path": str(pdf_path), "json_path": str(json_path)})
        write_state(state)
    return {"id": quote["id"], "number": quote["number"], "pdf_url": f"/api/quotes/{quote['id']}.pdf", "calculation": calc}


def quote_file_paths(quote: dict[str, Any], quote_id: str) -> tuple[Path, Path]:
    pdf_path = Path(quote["pdf_path"]) if quote.get("pdf_path") else QUOTE_DIR / f"{quote_id}.pdf"
    json_path = Path(quote["json_path"]) if quote.get("json_path") else QUOTE_DIR / f"{quote_id}.json"
    if not pdf_path.is_file():
        pdf_path = DATA_DIR / "quotes" / f"{quote_id}.pdf"
    if not json_path.is_file():
        json_path = DATA_DIR / "quotes" / f"{quote_id}.json"
    return pdf_path, json_path


def atomic_write_document(path: Path, content: bytes | str) -> None:
    """Publish a complete document file without exposing a partial write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        if isinstance(content, bytes):
            handle = os.fdopen(descriptor, "wb")
        else:
            handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="")
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            LOGGER.exception("Suppression du fichier temporaire impossible: %s", temporary_path)
        raise


def remove_document_files(paths: set[Path]) -> None:
    roots = {QUOTE_DIR.resolve(), (DATA_DIR / "quotes").resolve()}
    for path in paths:
        try:
            if path.suffix.lower() not in {".pdf", ".json"} or path.is_symlink():
                continue
            resolved = path.resolve(strict=False)
            if not any(resolved.is_relative_to(root) for root in roots):
                LOGGER.warning("Fichier de document hors des répertoires autorisés, ignoré: %s", path)
                continue
            resolved.unlink(missing_ok=True)
        except OSError:
            LOGGER.exception("Suppression du fichier de document impossible: %s", path)


def quote_document_paths(record: dict[str, Any], quote_id: str) -> set[Path]:
    quote = read_quote_file(record) or record
    pdf, metadata = quote_file_paths(record, quote_id)
    paths = {pdf, metadata}
    for version in quote.get("versions", []):
        if isinstance(version, dict):
            for key in ("pdf_path", "json_path"):
                if version.get(key):
                    paths.add(Path(str(version[key])))
    return paths


@app.put("/api/quotes/{quote_id}")
def update_quote(quote_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not quote_id.isalnum() or "inputs" not in payload or not isinstance(payload.get("inputs"), dict) or not isinstance(payload.get("client"), dict):
        raise HTTPException(status_code=422, detail="Données de modification du devis invalides.")
    client_input = payload["client"]
    if len(str(client_input.get("name", ""))) > 200 or len(str(client_input.get("email", ""))) > 254 or len(str(client_input.get("validity", ""))) > 100 or len(str(payload.get("description", ""))) > 4000:
        raise HTTPException(status_code=422, detail="Un champ du devis dépasse la longueur maximale autorisée.")
    if client_input.get("email") and not valid_email(str(client_input["email"])):
        raise HTTPException(status_code=422, detail="L’adresse e-mail du client est invalide.")
    preserve_calculation = payload.get("preserve_calculation") is True
    tiger_inventory, tiger_config = (None, None) if preserve_calculation else prefetch_tigersystem_inventory(payload["inputs"])
    with LOCK:
        state = read_state()
        quotes = state.get("quotes", [])
        index = next((i for i, item in enumerate(quotes) if item.get("id") == quote_id), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Devis introuvable.")
        previous = dict(quotes[index])
        old_pdf, old_json = quote_file_paths(previous, quote_id)
        if not old_json.is_file():
            raise HTTPException(status_code=404, detail="Le fichier du devis à modifier est introuvable.")
        try:
            previous = {**previous, **json.loads(old_json.read_text(encoding="utf-8"))}
        except (OSError, json.JSONDecodeError):
            pass
        previous_inputs = previous.get("inputs") if isinstance(previous.get("inputs"), dict) else {}
        previous_calculation = previous.get("calculation") if isinstance(previous.get("calculation"), dict) else {}
        if preserve_calculation:
            if not previous_inputs or not previous_calculation:
                raise HTTPException(status_code=409, detail="Le calcul d’origine du devis est incomplet et ne peut pas être conservé.")
            # A metadata-only edit (description, client details, validity) must
            # reuse the quote snapshot. Never trust the client-submitted inputs
            # to determine whether the saved price should be retained.
            inputs = deepcopy(previous_inputs)
            calc = deepcopy(previous_calculation)
        else:
            try:
                inputs = prepare_calculation_inputs(payload["inputs"], state, allow_saved_vat=True)
                discard_untrusted_tiger_metadata(inputs)
                validate_archived_tigersystem_materials(previous_inputs.get("materials", []), inputs.get("materials", []))
                canonicalize_stock_materials(inputs, inputs["exchange_rate"],
                                             tigersystem_inventory=tiger_inventory, tigersystem_config=tiger_config)
                calc = calculate(inputs)
            except (TypeError, ValueError, ZeroDivisionError) as exc:
                raise HTTPException(status_code=422, detail="Données de devis invalides.") from exc
        if not preserve_calculation and str(payload["inputs"].get("vat_choice") or "") == "saved":
            try:
                submitted_saved_rate = float(payload["inputs"].get("vat_rate"))
                original_saved_rate = float(previous_inputs.get("vat_rate", previous_calculation.get("vat_rate")))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail="Le taux de TVA enregistré dans le devis est invalide.") from exc
            if (not math.isfinite(submitted_saved_rate) or not math.isfinite(original_saved_rate)
                    or not 0 <= submitted_saved_rate <= 1
                    or not math.isclose(submitted_saved_rate, original_saved_rate, rel_tol=0, abs_tol=1e-9)):
                raise HTTPException(status_code=422, detail="Le taux TVA sauvegardé ne peut être conservé qu’à sa valeur d’origine.")
        version = int(previous.get("version", 1))
        source_document_id = f"quote:{quote_id}"
        connection = current_connection()
        if connection is None:
            with connect_database() as connection:
                stock_already_consumed = connection.execute(
                    "SELECT 1 FROM radis_stock_movements WHERE source_document_id=%s AND movement_type='consume' LIMIT 1",
                    (source_document_id,),
                ).fetchone() is not None
        else:
            stock_already_consumed = connection.execute(
                "SELECT 1 FROM radis_stock_movements WHERE source_document_id=%s AND movement_type='consume' LIMIT 1",
                (source_document_id,),
            ).fetchone() is not None
        if stock_already_consumed and stock_material_signature((previous.get("inputs") or {}).get("materials", [])) != stock_material_signature(inputs.get("materials", [])):
            raise HTTPException(status_code=409, detail="La consommation du stock est déjà enregistrée. Les quantités et bobines de ce devis ne peuvent plus être modifiées.")
        archived_pdf, archived_json = old_pdf, old_json
        current_version = version + 1
        settings = state["app_settings"]
        local_now = datetime.now(app_timezone(settings))
        client = {"name": str(client_input.get("name") or "").strip(), "email": str(client_input.get("email") or "").strip(),
                  "validity": str(client_input.get("validity") or settings["default_validity"]).strip()}
        if preserve_calculation:
            currency = str(previous.get("currency") or previous_inputs.get("currency") or "EUR").upper()
            try:
                rate = float(previous.get("exchange_rate", previous_inputs.get("exchange_rate", 1)))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=409, detail="Le taux de change d’origine du devis est invalide.") from exc
            if not math.isfinite(rate) or rate <= 0:
                raise HTTPException(status_code=409, detail="Le taux de change d’origine du devis est invalide.")
            snapshot_settings = deepcopy(previous.get("app_settings")) if isinstance(previous.get("app_settings"), dict) else settings
            language = str(previous.get("language") or previous_inputs.get("language") or snapshot_settings.get("language") or "fr")
            electricity_snapshot = deepcopy(previous.get("electricity_snapshot"))
            catalog_snapshot = deepcopy(previous.get("catalog_snapshot"))
        else:
            currency = settings.get("currency", "EUR")
            rate = float(state.get("currency_rates", {}).get("rates", {}).get(currency, 1))
            snapshot_settings = settings
            language = settings.get("language", "fr")
            electricity_snapshot = state.get("electricity")
            catalog_snapshot = state.get("catalog_sync")
        quote = {**previous, "version": current_version, "date": local_now.strftime("%d/%m/%Y"), "client": client,
                 "description": str(payload.get("description") or "").strip(), "inputs": inputs, "calculation": calc,
                 "updated_at": now_iso(), "updated_by": request.state.user["username"], "app_settings": document_settings_snapshot(snapshot_settings), "currency": currency, "exchange_rate": rate,
                 "language": language, "electricity_snapshot": electricity_snapshot, "catalog_snapshot": catalog_snapshot,
                 "quote_pdf_version": QUOTE_PDF_VERSION}
        quote["versions"] = [*previous.get("versions", []), {"version": version, "pdf_path": str(archived_pdf), "json_path": str(archived_json), "updated_at": quote.get("updated_at")}]
        pdf_path = old_pdf.with_name(f"{quote_id}-v{current_version}.pdf")
        json_path = old_json.with_name(f"{quote_id}-v{current_version}.json")
        new_paths: list[Path] = []
        try:
            pdf_bytes = make_pdf(quote)
            json_text = json.dumps(quote, ensure_ascii=False, indent=2)
            atomic_write_document(pdf_path, pdf_bytes)
            new_paths.append(pdf_path)
            atomic_write_document(json_path, json_text)
            new_paths.append(json_path)
            quotes[index] = {k: quote[k] for k in ("id", "number", "version", "date", "created_at", "created_by", "updated_by", "client", "description", "inputs", "calculation", "currency", "exchange_rate", "language", "quote_pdf_version")} | {"pdf_path": str(pdf_path), "json_path": str(json_path), "updated_at": quote["updated_at"]}
            write_state(state)
        except Exception:
            for path in new_paths:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    LOGGER.exception("Suppression du document incomplet impossible: %s", path)
            raise
    return {"id": quote_id, "number": quote["number"], "version": current_version, "pdf_url": f"/api/quotes/{quote_id}.pdf", "calculation": calc}


def latest_email_delivery_map(document_type: str, document_ids: list[str]) -> dict[str, dict[str, Any]]:
    ids = [value for value in document_ids if value]
    if not ids:
        return {}
    with connect_database() as connection:
        rows = connection.execute(
            """WITH latest_per_recipient AS (
                   SELECT DISTINCT ON (document_id,lower(recipient)) document_id,id,recipient,
                          CASE WHEN status='sending' AND started_at < now()-interval '15 minutes' THEN 'uncertain' ELSE status END AS delivery_status,
                          attempts,
                          CASE WHEN status='sending' AND started_at < now()-interval '15 minutes'
                               THEN 'L’envoi est resté sans confirmation. Vérifiez la boîte d’envoi SMTP avant de réessayer.' ELSE error END AS delivery_error,
                          created_at
                   FROM radis_email_outbox WHERE document_type=%s AND document_id=ANY(%s::text[])
                   ORDER BY document_id,lower(recipient),created_at DESC,id DESC
               ), selected AS (
                   SELECT DISTINCT ON (document_id) document_id,id,recipient,delivery_status,attempts,delivery_error,created_at
                   FROM latest_per_recipient
                   ORDER BY document_id,
                            CASE WHEN delivery_status IN ('failed','uncertain') THEN 0 ELSE 1 END,
                            created_at DESC,id DESC
               )
               SELECT document_id,id,recipient,delivery_status,attempts,delivery_error,created_at
               FROM selected""",
            (document_type, ids),
        ).fetchall()
    return {row[0]: {"delivery_id": row[1], "recipient": row[2], "status": row[3], "attempts": row[4],
                     "error": row[5], "created_at": row[6].isoformat()} for row in rows}


@app.get("/api/quotes")
def list_quotes(request: Request, mine: bool = False) -> list[dict[str, Any]]:
    quotes = read_state().get("quotes", [])
    delivery_map = latest_email_delivery_map("quote", [str(item.get("id") or "") for item in quotes])
    safe_quotes: list[dict[str, Any]] = []
    for quote in quotes:
        if not quote.get("inputs"):
            legacy = DATA_DIR / "quotes" / f"{quote.get('id')}.json"
            try:
                quote.update(json.loads(legacy.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
        allowed = ("id", "number", "version", "date", "created_at", "updated_at", "client", "description",
                   "inputs", "calculation", "currency", "exchange_rate", "language", "quote_pdf_version", "created_by", "updated_by")
        if mine and str(quote.get("created_by") or "").casefold() != request.state.user["username"].casefold():
            continue
        safe = {key: quote[key] for key in allowed if key in quote}
        raw_client = quote.get("client") if isinstance(quote.get("client"), dict) else {}
        safe["client"] = {key: str(raw_client.get(key) or "") for key in ("name", "email", "validity")}
        safe["email_delivery"] = delivery_map.get(str(quote.get("id") or ""))
        safe_quotes.append(safe)
    return safe_quotes


@app.get("/api/quotes/available-for-invoice")
def available_quotes_for_invoice() -> list[dict[str, Any]]:
    state = read_state()
    active_quote_ids = {str(invoice.get("source_quote_id")) for invoice in state.get("invoices", []) if invoice.get("status") != "cancelled"}
    available = []
    for quote in state.get("quotes", []):
        quote_id = str(quote.get("id") or "")
        if not quote_id or quote_id in active_quote_ids:
            continue
        saved_quote = read_quote_file(quote) or {}
        inputs = saved_quote.get("inputs") if isinstance(saved_quote.get("inputs"), dict) else {}
        available.append({"id": quote_id, "number": quote.get("number"), "date": quote.get("date"),
                          "client": {key: str((quote.get("client") if isinstance(quote.get("client"), dict) else {}).get(key) or "") for key in ("name", "email", "validity")},
                          "calculation": {"sale_ttc_total": (quote.get("calculation") or {}).get("sale_ttc_total")},
                          "vat_rate": inputs.get("vat_rate", 0), "currency": quote.get("currency", "EUR")})
    return available


@app.delete("/api/quotes/{quote_id}")
def delete_quote(quote_id: str, request: Request) -> dict[str, Any]:
    if not quote_id.isalnum():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    paths: set[Path] = set()
    number = quote_id
    with LOCK:
        state = read_state()
        quotes = state.get("quotes", [])
        index = next((i for i, item in enumerate(quotes) if str(item.get("id")) == quote_id), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Devis introuvable.")
        record = quotes[index]
        linked = [invoice for invoice in state.get("invoices", []) if str(invoice.get("source_quote_id") or "") == quote_id]
        if linked:
            raise HTTPException(status_code=409, detail="Ce devis est lié à une ou plusieurs factures. Supprimez d’abord ces factures.")
        number = str(record.get("number") or quote_id)
        paths = quote_document_paths(record, quote_id)
        audit_event(request.state.user["username"], "quote_deleted", number, {"quote_id": quote_id})
        quotes.pop(index)
        write_state(state)
    remove_document_files(paths)
    return {"ok": True, "number": number}


@app.get("/api/quotes/{quote_id}.pdf")
def get_quote_pdf(quote_id: str) -> Response:
    if not quote_id.isalnum():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    quote = read_persisted_document("quote", quote_id) or {}
    path = Path(quote["pdf_path"]) if quote.get("pdf_path") else QUOTE_DIR / f"{quote_id}.pdf"
    if not path.is_file():
        path = DATA_DIR / "quotes" / f"{quote_id}.pdf"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    return FileResponse(path, media_type="application/pdf", filename=f"devis-{quote_id[:8]}.pdf")


def invoice_paths(invoice: dict[str, Any], invoice_id: str) -> tuple[Path, Path]:
    pdf = Path(invoice["pdf_path"]) if invoice.get("pdf_path") else QUOTE_DIR / "factures" / f"{invoice_id}.pdf"
    data = Path(invoice["json_path"]) if invoice.get("json_path") else QUOTE_DIR / "factures" / f"{invoice_id}.json"
    return pdf, data


def invoice_summary(invoice: dict[str, Any]) -> dict[str, Any]:
    return {key: invoice.get(key) for key in ("id", "invoice_number", "source_quote_id", "source_quote_number", "invoice_date", "due_date", "status", "bill_to", "currency", "language", "calculation", "vat_treatment", "vat_mention", "created_at", "created_by", "paid_at", "updated_at", "events", "invoice_pdf_version")}


def read_invoice_file(record: dict[str, Any]) -> dict[str, Any] | None:
    invoice_id = str(record.get("id", ""))
    if not invoice_id.isalnum():
        return None
    _, json_path = invoice_paths(record, invoice_id)
    try:
        invoice = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(invoice, dict) or invoice.get("id") not in (None, invoice_id):
        return None
    invoice.setdefault("id", invoice_id)
    return invoice


def read_quote_file(record: dict[str, Any]) -> dict[str, Any] | None:
    quote_id = str(record.get("id", ""))
    if not quote_id.isalnum():
        return None
    _, json_path = quote_file_paths(record, quote_id)
    try:
        quote = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(quote, dict) or quote.get("id") not in (None, quote_id):
        return None
    quote.setdefault("id", quote_id)
    return quote


def invoice_document_version(invoice: dict[str, Any]) -> int:
    try:
        return int(invoice.get("invoice_pdf_version", 1))
    except (TypeError, ValueError):
        return 1


def quote_document_version(quote: dict[str, Any]) -> int:
    try:
        return int(quote.get("quote_pdf_version", 0))
    except (TypeError, ValueError):
        return 0


def quote_needs_migration(quote: dict[str, Any]) -> bool:
    version = quote_document_version(quote)
    return version < QUOTE_PDF_VERSION


def configured_logo_url(current_settings: dict[str, Any]) -> str:
    logo_url = current_settings.get("logo_url", "/static/logo.svg")
    if not isinstance(logo_url, str):
        return "/static/logo.svg"
    return logo_url if logo_url in {"/static/logo.svg", "/uploads/logo.webp"} else "/static/logo.svg"


def migrate_quote_document(quote: dict[str, Any], current_settings: dict[str, Any]) -> dict[str, Any]:
    version = quote_document_version(quote)
    if version > QUOTE_PDF_VERSION:
        return quote
    if version < 1:
        app_settings = quote.get("app_settings")
        if not isinstance(app_settings, dict):
            app_settings = {}
        app_settings["logo_url"] = configured_logo_url(current_settings)
        quote["app_settings"] = app_settings
        version = 1
        quote["quote_pdf_version"] = version
    if version < 2:
        version = 2
        quote["quote_pdf_version"] = version
    if version < 3:
        # Version 3 added the author line to saved quote PDFs.
        quote.setdefault("created_by", "")
        version = 3
        quote["quote_pdf_version"] = version
    if version < 4:
        # Version 4 refreshes archived PDFs with the current site logo.
        app_settings = quote.get("app_settings")
        if not isinstance(app_settings, dict):
            app_settings = {}
        app_settings["logo_url"] = configured_logo_url(current_settings)
        quote["app_settings"] = app_settings
        version = 4
        quote["quote_pdf_version"] = version
    if version < 5:
        # Version 5 adds the supported small-business VAT note to quote PDFs.
        version = 5
        quote["quote_pdf_version"] = version
    if version != QUOTE_PDF_VERSION:
        raise ValueError(f"Aucune migration de devis n’est définie depuis la version {version}.")
    return quote


def invoice_needs_migration(invoice: dict[str, Any]) -> bool:
    version = invoice_document_version(invoice)
    if version > INVOICE_PDF_VERSION:
        return False
    payment = invoice_payment_details(invoice)
    return version < INVOICE_PDF_VERSION or not valid_iban(payment.get("iban")) or payment.get("reference") != invoice.get("invoice_number") or payment.get("reference_type") != "unstructured"


def migrate_invoice_document(invoice: dict[str, Any], current_settings: dict[str, Any]) -> dict[str, Any]:
    """Apply sequential, idempotent invoice PDF migrations for archived invoices."""
    version = invoice_document_version(invoice)
    while version < INVOICE_PDF_VERSION:
        if version < 2:
            version = 2
            invoice["invoice_pdf_version"] = version
        elif version < 3:
            app_settings = invoice.get("app_settings")
            if not isinstance(app_settings, dict):
                app_settings = {}
            app_settings["logo_url"] = configured_logo_url(current_settings)
            invoice["app_settings"] = app_settings
            version = 3
            invoice["invoice_pdf_version"] = version
        elif version < 4:
            version = 4
            invoice["invoice_pdf_version"] = version
        elif version < 5:
            # Version 5 added configurable contact details to invoice PDFs.
            app_settings = invoice.get("app_settings")
            if not isinstance(app_settings, dict):
                app_settings = {}
            for key in ("contact_email", "contact_phone", "contact_website"):
                app_settings[key] = current_settings.get(key, "")
            invoice["app_settings"] = app_settings
            version = 5
            invoice["invoice_pdf_version"] = version
        elif version < 6:
            # Version 6 refreshes archived PDFs with the current site logo.
            app_settings = invoice.get("app_settings")
            if not isinstance(app_settings, dict):
                app_settings = {}
            app_settings["logo_url"] = configured_logo_url(current_settings)
            invoice["app_settings"] = app_settings
            version = 6
            invoice["invoice_pdf_version"] = version
        elif version < 7:
            quote = invoice.get("quote_snapshot") if isinstance(invoice.get("quote_snapshot"), dict) else {}
            quote_inputs = quote.get("inputs") if isinstance(quote.get("inputs"), dict) else {}
            calculation = invoice.get("calculation") if isinstance(invoice.get("calculation"), dict) else {}
            saved_vat_rate = quote_inputs.get("vat_rate", calculation.get("vat_rate"))
            try:
                is_zero_vat = saved_vat_rate is not None and float(saved_vat_rate) == 0
            except (TypeError, ValueError):
                is_zero_vat = False
            if is_zero_vat and not str(invoice.get("vat_mention") or "").strip():
                app_settings = invoice.get("app_settings") if isinstance(invoice.get("app_settings"), dict) else {}
                vat_regime = str(app_settings.get("vat_regime") or "standard")
                company_country = str(app_settings.get("company_country") or "")
                if vat_regime in {"be_small_business", "fr_franchise_base"}:
                    invoice["vat_mention"] = vat_regime_mention(company_country, vat_regime, invoice.get("invoice_date"), str(invoice.get("language") or "fr"))
                elif invoice.get("vat_treatment"):
                    invoice["vat_mention"] = invoice_zero_vat_mention(
                        company_country, str(invoice.get("vat_treatment")),
                        str(invoice.get("vat_mention_custom") or ""), invoice.get("invoice_date"), str(invoice.get("language") or "fr"),
                    )
                if not str(invoice.get("vat_mention") or "").strip():
                    raise ValueError("Facture historique à 0 % sans motif de TVA enregistré : sa mise à jour automatique est bloquée pour éviter d’inventer une justification fiscale.")
            version = 7
            invoice["invoice_pdf_version"] = version
        else:
            # Add the next explicit version step before raising INVOICE_PDF_VERSION.
            raise ValueError(f"Aucune migration de facture n’est définie depuis la version {version}.")
    payment = invoice_payment_details(invoice)
    existing_iban = normalize_iban(payment.get("iban"))
    current_iban = normalize_iban(current_settings.get("payment_iban"))
    iban = existing_iban if valid_iban(existing_iban) else current_iban
    if not valid_iban(iban):
        raise ValueError("Un IBAN valide doit être enregistré dans les paramètres pour mettre à jour les factures.")
    invoice["payment_details"] = {"iban": iban, "reference": str(invoice.get("invoice_number") or ""), "reference_type": "unstructured"}
    invoice["invoice_pdf_version"] = INVOICE_PDF_VERSION
    return invoice


@app.get("/api/documents/maintenance")
@app.get("/api/invoices/maintenance")
def document_maintenance_status() -> dict[str, Any]:
    state = read_state()
    outdated_quotes: list[dict[str, str]] = []
    outdated_invoices: list[dict[str, str]] = []
    unreadable_quotes = unreadable_invoices = 0
    newer_quote_versions = newer_invoice_versions = 0
    needs_current_iban = False

    for record in state.get("quotes", []):
        quote = read_quote_file(record)
        quote_id = str(record.get("id") or "")
        if quote is None:
            unreadable_quotes += 1
            continue
        if quote_document_version(quote) > QUOTE_PDF_VERSION:
            newer_quote_versions += 1
            continue
        pdf_path, _ = quote_file_paths(record, quote_id)
        if quote_needs_migration(quote) or not pdf_path.is_file():
            outdated_quotes.append({"id": quote_id, "number": str(quote.get("number") or "Devis sans référence")})

    for record in state.get("invoices", []):
        invoice = read_invoice_file(record)
        invoice_id = str(record.get("id") or "")
        if invoice is None:
            unreadable_invoices += 1
            continue
        if invoice_document_version(invoice) > INVOICE_PDF_VERSION:
            newer_invoice_versions += 1
            continue
        pdf_path, _ = invoice_paths(record, invoice_id)
        if invoice_needs_migration(invoice) or not pdf_path.is_file():
            outdated_invoices.append({"id": invoice_id, "number": str(invoice.get("invoice_number") or "Facture sans numéro")})
            payment = invoice_payment_details(invoice)
            needs_current_iban = needs_current_iban or not valid_iban(payment.get("iban"))
    configured_iban = normalize_iban(state.get("app_settings", {}).get("payment_iban"))
    invoices_ready = bool(outdated_invoices) and (not needs_current_iban or valid_iban(configured_iban))
    outdated_count = len(outdated_quotes) + len(outdated_invoices)
    return {"quote_pdf_version": QUOTE_PDF_VERSION, "invoice_pdf_version": INVOICE_PDF_VERSION,
            "outdated_quote_count": len(outdated_quotes), "outdated_invoice_count": len(outdated_invoices),
            "outdated_count": outdated_count, "unreadable_quote_count": unreadable_quotes, "unreadable_invoice_count": unreadable_invoices,
            "unreadable_count": unreadable_quotes + unreadable_invoices,
            "newer_quote_version_count": newer_quote_versions, "newer_invoice_version_count": newer_invoice_versions,
            "newer_version_count": newer_quote_versions + newer_invoice_versions,
            "outdated_quotes": outdated_quotes, "outdated_invoices": outdated_invoices,
            "needs_current_iban": needs_current_iban, "invoice_update_requires_iban": needs_current_iban and not valid_iban(configured_iban),
            "can_update": bool(outdated_quotes) or invoices_ready,
            "status": "outdated" if outdated_count else "current"}


def migrate_existing_documents() -> dict[str, Any]:
    with LOCK:
        state = read_state()
        current_settings = state.get("app_settings", {})
        quote_records = state.get("quotes", [])
        invoice_records = state.get("invoices", [])
        pending_quotes: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        pending_invoices: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
        unreadable_quote_count = 0
        unreadable_invoice_count = 0

        for index, record in enumerate(quote_records):
            quote = read_quote_file(record)
            if quote is None:
                unreadable_quote_count += 1
                continue
            if quote is not None and quote_document_version(quote) > QUOTE_PDF_VERSION:
                continue
            quote_id = str(record.get("id", ""))
            pdf_path, _ = quote_file_paths(record, quote_id) if quote_id.isalnum() else (None, None)
            if quote is not None and (quote_needs_migration(quote) or pdf_path is None or not pdf_path.is_file()):
                pending_quotes.append((index, record, quote))

        for index, record in enumerate(invoice_records):
            invoice = read_invoice_file(record)
            if invoice is None:
                unreadable_invoice_count += 1
                continue
            if invoice is not None and invoice_document_version(invoice) > INVOICE_PDF_VERSION:
                continue
            pdf_path, _ = invoice_paths(record, str(record.get("id", ""))) if str(record.get("id", "")).isalnum() else (None, None)
            if invoice is not None and (invoice_needs_migration(invoice) or pdf_path is None or not pdf_path.is_file()):
                pending_invoices.append((index, record, invoice))
        needs_current_iban = any(not valid_iban(invoice_payment_details(invoice).get("iban")) for _, _, invoice in pending_invoices)
        current_iban = normalize_iban(current_settings.get("payment_iban"))
        blocked_invoice_count = len(pending_invoices) if needs_current_iban and not valid_iban(current_iban) else 0

        updated_quotes: list[str] = []
        updated_invoices: list[str] = []
        failed_quotes: list[dict[str, str]] = []
        failed_invoices: list[dict[str, str]] = []
        for index, record, quote in pending_quotes:
            quote_id = str(quote.get("id") or record.get("id") or "")
            quote["id"] = quote_id
            pdf_path, json_path = quote_file_paths(record, quote_id)
            try:
                previous_version = quote_document_version(quote)
                quote = migrate_quote_document(quote, current_settings)
                if pdf_path.is_file():
                    archived_path = pdf_path.with_name(f"{pdf_path.stem}-before-v{QUOTE_PDF_VERSION}.pdf")
                    if not archived_path.exists():
                        shutil.copy2(pdf_path, archived_path)
                    archived_pdfs = quote.get("archived_pdfs")
                    if not isinstance(archived_pdfs, list):
                        archived_pdfs = []
                        quote["archived_pdfs"] = archived_pdfs
                    if archived_path.name not in archived_pdfs:
                        archived_pdfs.append(archived_path.name)
                migrations = quote.get("pdf_migrations")
                if not isinstance(migrations, list):
                    migrations = []
                    quote["pdf_migrations"] = migrations
                migrations.append({"at": now_iso(), "from_version": previous_version, "to_version": QUOTE_PDF_VERSION,
                                   "details": "Logo actuel du site appliqué au PDF; ancien PDF conservé."})
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                pdf_path.write_bytes(make_pdf(quote))
                json_path.write_text(json.dumps(quote, ensure_ascii=False, indent=2), encoding="utf-8")
                quote_records[index] = {**record, "quote_pdf_version": QUOTE_PDF_VERSION, "pdf_path": str(pdf_path), "json_path": str(json_path)}
                updated_quotes.append(str(quote.get("number") or quote_id))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                LOGGER.exception("Migration du devis %s (%s) impossible", quote_id, quote.get("number"))
                failed_quotes.append({"number": str(quote.get("number") or quote_id), "error": str(exc)})

        for index, record, invoice in ([] if blocked_invoice_count else pending_invoices):
            invoice_id = str(invoice.get("id") or record.get("id") or "")
            invoice["id"] = invoice_id
            pdf_path, json_path = invoice_paths(record, invoice_id)
            try:
                previous_version = invoice_document_version(invoice)
                invoice = migrate_invoice_document(invoice, current_settings)
                if pdf_path.is_file():
                    archived_path = pdf_path.with_name(f"{pdf_path.stem}-before-v{INVOICE_PDF_VERSION}.pdf")
                    if not archived_path.exists():
                        shutil.copy2(pdf_path, archived_path)
                    archived_pdfs = invoice.get("archived_pdfs")
                    if not isinstance(archived_pdfs, list):
                        archived_pdfs = []
                        invoice["archived_pdfs"] = archived_pdfs
                    if archived_path.name not in archived_pdfs:
                        archived_pdfs.append(archived_path.name)
                now = now_iso()
                invoice["updated_at"] = now
                events = invoice.get("events")
                if not isinstance(events, list):
                    events = []
                    invoice["events"] = events
                events.append({"at": now, "type": "document_migrated",
                               "details": f"PDF de facture mis à jour de la version {previous_version} à {INVOICE_PDF_VERSION}; ancien PDF conservé."})
                pdf_path.parent.mkdir(parents=True, exist_ok=True)
                pdf_path.write_bytes(make_pdf(invoice, "invoice"))
                json_path.write_text(json.dumps(invoice, ensure_ascii=False, indent=2), encoding="utf-8")
                invoice_records[index] = invoice_summary(invoice) | {"pdf_path": str(pdf_path), "json_path": str(json_path)}
                updated_invoices.append(str(invoice.get("invoice_number") or invoice_id))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                LOGGER.exception("Migration de la facture %s (%s) impossible", invoice_id, invoice.get("invoice_number"))
                failed_invoices.append({"invoice_number": str(invoice.get("invoice_number") or invoice_id), "error": str(exc)})
        if updated_quotes or updated_invoices:
            write_state(state)
        return {"updated_quote_count": len(updated_quotes), "updated_quotes": updated_quotes,
                "updated_invoice_count": len(updated_invoices), "updated_invoices": updated_invoices,
                "failed_quotes": failed_quotes, "failed_invoices": failed_invoices, "blocked_invoice_count": blocked_invoice_count,
                "unreadable_count": unreadable_quote_count + unreadable_invoice_count,
                "quote_pdf_version": QUOTE_PDF_VERSION, "invoice_pdf_version": INVOICE_PDF_VERSION}


@app.post("/api/documents/maintenance", status_code=202)
@app.post("/api/invoices/maintenance", status_code=202)
def enqueue_document_maintenance() -> dict[str, Any]:
    try:
        job, already_active = enqueue_background_task("app.tasks.migrate_documents_task", "document-migration", 7200)
    except Exception as exc:
        LOGGER.exception("Mise en file de la migration documentaire impossible")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; migration non lancée.") from exc
    return {"job_id": job.id, "status": "started" if already_active else "queued", "already_active": already_active}


@app.post("/api/quotes/{quote_id}/invoice")
def create_invoice_from_quote(quote_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not quote_id.isalnum():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    bill_to = payload.get("bill_to")
    if not isinstance(bill_to, dict):
        raise HTTPException(status_code=422, detail="Les coordonnées de facturation sont requises.")
    customer = {key: str(bill_to.get(key) or "").strip() for key in ("name", "email", "address", "vat_number")}
    if not customer["name"] or not customer["address"]:
        raise HTTPException(status_code=422, detail="Le nom légal et l’adresse de facturation du client sont obligatoires.")
    if len(customer["name"]) > 200 or len(customer["email"]) > 254 or len(customer["address"]) > 600 or len(customer["vat_number"]) > 40:
        raise HTTPException(status_code=422, detail="Un champ de facturation dépasse la longueur maximale autorisée.")
    if customer["email"] and not valid_email(customer["email"]):
        raise HTTPException(status_code=422, detail="L’adresse e-mail de facturation est invalide.")
    due_date_raw = str(payload.get("due_date") or "").strip()
    due_date = None
    try:
        due_date = date.fromisoformat(due_date_raw) if due_date_raw else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="La date d’échéance est invalide.") from exc
    with LOCK:
        state = read_state()
        state_date = datetime.now(app_timezone(state.get("app_settings", {})))
        invoice_date = state_date.date()
        if due_date and (due_date < invoice_date or due_date > invoice_date + timedelta(days=3650)):
            raise HTTPException(status_code=422, detail="La date d’échéance doit se situer dans les dix prochaines années.")
        existing = next((item for item in state.get("invoices", []) if item.get("source_quote_id") == quote_id and item.get("status") != "cancelled"), None)
        if existing:
            return invoice_summary(existing) | {"pdf_url": f"/api/invoices/{existing['id']}.pdf", "already_exists": True}
        quote_record = next((item for item in state.get("quotes", []) if item.get("id") == quote_id), None)
        if quote_record is None:
            raise HTTPException(status_code=404, detail="Devis introuvable.")
        _, quote_json = quote_file_paths(quote_record, quote_id)
        try:
            quote = json.loads(quote_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=404, detail="Le fichier du devis est introuvable ou illisible.") from exc
        if not quote.get("inputs") or not quote.get("calculation"):
            raise HTTPException(status_code=422, detail="Ce devis ne contient pas les données nécessaires pour créer une facture.")
        app_settings = {**seed_state()["app_settings"], **quote.get("app_settings", {})}
        current_settings = state.get("app_settings", {})
        if not str(current_settings.get("legal_name", "")).strip() or not str(current_settings.get("legal_address", "")).strip():
            raise HTTPException(status_code=422, detail="Renseignez le nom légal et l’adresse de l’émetteur dans Paramètres avant d’émettre une facture.")
        payment_iban = normalize_iban(current_settings.get("payment_iban", ""))
        if not valid_iban(payment_iban):
            raise HTTPException(status_code=422, detail="Renseignez un IBAN complet et valide dans Paramètres avant d’émettre une facture.")
        if due_date is None:
            try:
                payment_days = max(0, min(365, int(current_settings.get("payment_terms_days", 30))))
            except (TypeError, ValueError):
                payment_days = 30
            due_date = invoice_date + timedelta(days=payment_days)
        if due_date > invoice_date + timedelta(days=3650):
            raise HTTPException(status_code=422, detail="La date d’échéance doit se situer dans les dix prochaines années.")
        for key in ("legal_name", "legal_address", "legal_vat_number", "company_country", "vat_regime", "invoice_title", "payment_iban", "logo_url", "contact_email", "contact_phone", "contact_website", "site_title", "page_title", "guest_link_days"):
            app_settings[key] = current_settings.get(key, app_settings.get(key, ""))
        app_settings = document_settings_snapshot(app_settings)
        try:
            quote_vat_rate = float(quote.get("inputs", {}).get("vat_rate", 0) or 0)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Le taux de TVA enregistré dans le devis est invalide.") from exc
        if not math.isfinite(quote_vat_rate) or not 0 <= quote_vat_rate <= 1:
            raise HTTPException(status_code=422, detail="Le taux de TVA enregistré dans le devis est invalide.")
        company_country = str(current_settings.get("company_country", "BE"))
        vat_regime = str(current_settings.get("vat_regime", "standard"))
        if company_country not in {"BE", "FR", "OTHER"}:
            raise HTTPException(status_code=422, detail="Choisissez le pays de résidence de l’entreprise dans Paramètres avant d’émettre une facture.")
        vat_treatment = ""
        vat_mention = ""
        if vat_regime in {"be_small_business", "fr_franchise_base"}:
            if quote_vat_rate > 0:
                raise HTTPException(status_code=422, detail="Ce devis applique déjà de la TVA. Vérifiez ou recréez-le avant d’émettre une facture sous le régime de franchise.")
            document_language = str(quote.get("language") or app_settings.get("language") or "fr")
            vat_mention = vat_regime_mention(company_country, vat_regime, invoice_date, document_language)
            if not vat_mention:
                raise HTTPException(status_code=422, detail="Le pays et le régime de TVA de l’émetteur ne correspondent pas.")
        elif quote_vat_rate == 0:
            vat_treatment = str(payload.get("vat_treatment") or "").strip()
            custom_mention = " ".join(str(payload.get("vat_mention_custom") or "").split())
            allowed_treatments = {"reverse_charge", "other"}
            if company_country in {"BE", "FR"}:
                allowed_treatments |= {"intra_eu_goods", "export_goods", "non_eu_b2b_services"}
            if vat_treatment not in allowed_treatments:
                raise HTTPException(status_code=422, detail="Choisissez le motif légal qui justifie la TVA à 0 % sur cette facture.")
            if vat_treatment in {"reverse_charge", "intra_eu_goods"}:
                if not customer["vat_number"]:
                    raise HTTPException(status_code=422, detail="Le numéro de TVA du client est requis pour ce traitement.")
                if not str(current_settings.get("legal_vat_number") or "").strip():
                    raise HTTPException(status_code=422, detail="Le numéro de TVA de l’émetteur doit être renseigné dans Paramètres pour ce traitement.")
            if vat_treatment == "other" and (not custom_mention or len(custom_mention) > 500):
                raise HTTPException(status_code=422, detail="Saisissez la mention légale correspondant à l’autre motif (1 à 500 caractères).")
            vat_mention = invoice_zero_vat_mention(company_country, vat_treatment, custom_mention, invoice_date, str(quote.get("language") or app_settings.get("language") or "fr"))
            if not vat_mention:
                raise HTTPException(status_code=422, detail="Cette mention n’est pas disponible pour le pays de l’émetteur configuré.")
        try:
            seq = max(1, int(state.get("next_invoice_sequence", 1)))
        except (TypeError, ValueError):
            seq = 1
        for previous_invoice in state.get("invoices", []):
            match = re.search(r"-(\d{6,})$", str(previous_invoice.get("invoice_number", "")))
            if match:
                seq = max(seq, int(match.group(1)) + 1)
        invoice_prefix = str(current_settings.get("invoice_prefix", "RADIS-F"))
        invoice_number = f"{invoice_prefix}-{invoice_date.year}-{seq:06d}"
        invoice_id = uuid4().hex
        invoice = {"id": invoice_id, "document_type": "invoice", "invoice_number": invoice_number,
                   "source_quote_id": quote_id, "source_quote_number": quote["number"],
                   "invoice_date": invoice_date.isoformat(), "due_date": due_date.isoformat(), "status": "unpaid",
                   "bill_to": customer, "quote_snapshot": quote, "app_settings": app_settings,
                   "currency": quote.get("currency", "EUR"), "exchange_rate": quote.get("exchange_rate", 1),
                   "vat_treatment": vat_treatment, "vat_mention": vat_mention,
                   "language": quote.get("language", app_settings.get("language", "fr")), "created_by": request.state.user["username"],
                   "calculation": quote["calculation"], "created_at": now_iso(), "events": [],
                   "invoice_pdf_version": INVOICE_PDF_VERSION,
                   "payment_details": {"iban": payment_iban, "reference": invoice_number, "reference_type": "unstructured"}}
        invoice["events"].append({"at": invoice["created_at"], "type": "issued", "details": f"Émise depuis le devis {quote['number']}"})
        folder = QUOTE_DIR / "factures" / f"{invoice_date:%Y}" / f"{invoice_date:%m}" / f"{invoice_date:%d}"
        folder.mkdir(parents=True, exist_ok=True)
        pdf_path, json_path = folder / f"{invoice_id}.pdf", folder / f"{invoice_id}.json"
        invoice["pdf_path"], invoice["json_path"] = str(pdf_path), str(json_path)
        pdf_path.write_bytes(make_pdf(invoice, "invoice"))
        json_path.write_text(json.dumps(invoice, ensure_ascii=False, indent=2), encoding="utf-8")
        state.setdefault("invoices", []).insert(0, invoice_summary(invoice) | {"pdf_path": str(pdf_path), "json_path": str(json_path)})
        state["next_invoice_sequence"] = seq + 1
        write_state(state)
    return invoice_summary(invoice) | {"pdf_url": f"/api/invoices/{invoice_id}.pdf", "already_exists": False}


@app.get("/api/invoices")
def list_invoices(request: Request, mine: bool = False) -> list[dict[str, Any]]:
    invoices = read_state().get("invoices", [])
    if mine:
        username = request.state.user["username"].casefold()
        invoices = [invoice for invoice in invoices if str(invoice.get("created_by") or "").casefold() == username]
    delivery_map = latest_email_delivery_map("invoice", [str(item.get("id") or "") for item in invoices])
    return [invoice_summary(invoice) | {"email_delivery": delivery_map.get(str(invoice.get("id") or ""))} for invoice in invoices]


@app.delete("/api/invoices/{invoice_id}")
def delete_invoice(invoice_id: str, request: Request) -> dict[str, Any]:
    if not invoice_id.isalnum():
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    paths: set[Path] = set()
    number = invoice_id
    with LOCK:
        state = read_state()
        invoices = state.get("invoices", [])
        index = next((i for i, item in enumerate(invoices) if str(item.get("id")) == invoice_id), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Facture introuvable.")
        record = invoices[index]
        invoice = read_invoice_file(record) or record
        if invoice.get("status") == "paid" and "admin" not in request.state.user.get("roles", []):
            raise HTTPException(status_code=403, detail="Seul un administrateur peut supprimer une facture payée.")
        number = str(invoice.get("invoice_number") or invoice_id)
        paths = set(invoice_paths(record, invoice_id))
        audit_event(request.state.user["username"], "invoice_deleted", number,
                    {"invoice_id": invoice_id, "status": invoice.get("status", "unpaid")})
        from .notifications import invoice_alert_key
        current_connection().execute(
            "UPDATE radis_notifications SET is_active=FALSE,resolved_at=now(),updated_at=now() WHERE alert_key=%s AND is_active=TRUE",
            (invoice_alert_key(invoice_id),),
        )
        invoices.pop(index)
        write_state(state)
    remove_document_files(paths)
    return {"ok": True, "invoice_number": number}


@app.get("/api/invoices/{invoice_id}.pdf")
def get_invoice_pdf(invoice_id: str) -> Response:
    if not invoice_id.isalnum():
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    invoice = read_persisted_document("invoice", invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    pdf_path, _ = invoice_paths(invoice, invoice_id)
    if not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="Le PDF de la facture est introuvable.")
    file_number = re.sub(r"[^A-Za-z0-9_-]", "_", str(invoice.get("invoice_number", invoice_id)))[:80]
    return FileResponse(pdf_path, media_type="application/pdf", filename=f"facture-{file_number}.pdf")


@app.put("/api/invoices/{invoice_id}")
def update_invoice(invoice_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not invoice_id.isalnum():
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    with LOCK:
        state = read_state()
        invoices = state.get("invoices", [])
        index = next((i for i, item in enumerate(invoices) if item.get("id") == invoice_id), None)
        if index is None:
            raise HTTPException(status_code=404, detail="Facture introuvable.")
        record = invoices[index]
        _, json_path = invoice_paths(record, invoice_id)
        try:
            invoice = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=404, detail="Le fichier de la facture est introuvable ou illisible.") from exc
        new_status = str(payload.get("status", invoice.get("status", "unpaid")))
        if new_status not in {"unpaid", "paid", "cancelled"}:
            raise HTTPException(status_code=422, detail="État de facture non pris en charge.")
        if invoice.get("status") in {"paid", "cancelled"} and new_status != invoice["status"]:
            raise HTTPException(status_code=409, detail="Une facture payée ou annulée ne peut plus changer d’état.")
        if invoice.get("status") in {"paid", "cancelled"} and payload.get("due_date") and payload.get("due_date") != invoice.get("due_date"):
            raise HTTPException(status_code=409, detail="Une facture payée ou annulée ne peut plus être modifiée.")
        due_date_raw = str(payload.get("due_date", invoice.get("due_date", "")))
        try:
            due_date = date.fromisoformat(due_date_raw)
            issued = date.fromisoformat(invoice["invoice_date"])
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=422, detail="Date de facture invalide.") from exc
        if due_date < issued or due_date > issued + timedelta(days=3650):
            raise HTTPException(status_code=422, detail="La date d’échéance doit se situer après la date de facture.")
        events = invoice.setdefault("events", [])
        now = now_iso()
        if due_date_raw != invoice.get("due_date"):
            events.append({"at": now, "type": "due_date_changed", "details": f"Nouvelle échéance : {due_date_raw}"})
        if new_status != invoice.get("status"):
            event_type = "paid" if new_status == "paid" else "cancelled"
            events.append({"at": now, "type": event_type, "details": "État mis à jour depuis l’interface"})
        invoice["due_date"] = due_date_raw
        invoice["status"] = new_status
        invoice["paid_at"] = now if new_status == "paid" else invoice.get("paid_at")
        invoice["updated_at"] = now
        local_today = datetime.now(app_timezone(state.get("app_settings", {}))).date()
        if new_status in {"paid", "cancelled"} or due_date >= local_today:
            from .notifications import invoice_alert_key
            current_connection().execute(
                "UPDATE radis_notifications SET is_active=FALSE,resolved_at=now(),updated_at=now() WHERE alert_key=%s AND is_active=TRUE",
                (invoice_alert_key(invoice_id),),
            )
        pdf_path, _ = invoice_paths(invoice, invoice_id)
        pdf_path.write_bytes(make_pdf(invoice, "invoice"))
        json_path.write_text(json.dumps(invoice, ensure_ascii=False, indent=2), encoding="utf-8")
        invoices[index] = invoice_summary(invoice) | {"pdf_path": str(pdf_path), "json_path": str(json_path)}
        write_state(state)
    return invoice_summary(invoice) | {"pdf_url": f"/api/invoices/{invoice_id}.pdf"}


def create_guest_link(document_type: str, document_id: str, reference: str) -> tuple[str, str, str, datetime, int]:
    settings = read_state(include_documents=False).get("app_settings", {})
    base_url = str(settings.get("public_base_url") or "").rstrip("/")
    if not base_url:
        raise HTTPException(status_code=409, detail="Configurez le domaine public HTTPS dans Paramètres > Identité du site avant d’envoyer des documents.")
    days = max(1, min(365, int(settings.get("guest_link_days", 90))))
    token = secrets.token_urlsafe(32)
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    with LOCK:
        connection = current_connection()
        access_code = ""
        expires_at = None
        for _ in range(5):
            access_code = "".join(secrets.choice(alphabet) for _ in range(12))
            code_digest = hashlib.sha256(access_code.encode("ascii")).hexdigest()
            inserted = connection.execute(
                """INSERT INTO radis_guest_links(token_hash,access_code_hash,document_type,document_id,document_reference,expires_at)
                   VALUES (%s,%s,%s,%s,%s,now()+(%s * interval '1 day'))
                   ON CONFLICT (access_code_hash) WHERE access_code_hash IS NOT NULL DO NOTHING
                   RETURNING expires_at""",
                (token_digest, code_digest, document_type, document_id, reference[:80], days),
            ).fetchone()
            if inserted:
                expires_at = inserted[0]
                break
        if expires_at is None:
            raise HTTPException(status_code=503, detail="Impossible de générer un code invité unique. Réessayez.")
    return token, f"{base_url}/guest#token={quote_plus(token)}", access_code, expires_at, days


def guest_expiry_label(expires_at: datetime, settings: dict[str, Any], english: bool = False) -> str:
    local_expiry = expires_at.astimezone(app_timezone(settings))
    return local_expiry.strftime("%Y-%m-%d" if english else "%d/%m/%Y")


def document_pdf_for_email(document: dict[str, Any], document_type: str, path: Path, retention_days: int) -> bytes:
    pdf_document = dict(document)
    app_settings = dict(pdf_document.get("app_settings") or {})
    app_settings["guest_link_days"] = retention_days
    pdf_document["app_settings"] = app_settings
    try:
        return make_pdf(pdf_document, document_type)
    except Exception:
        LOGGER.exception("Could not render %s PDF for email; using the saved PDF", document_type)
        try:
            return path.read_bytes()
        except OSError as exc:
            raise HTTPException(status_code=404, detail="Le PDF du document est introuvable.") from exc


def revoke_guest_link(token: str) -> None:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with LOCK:
        current_connection().execute("UPDATE radis_guest_links SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL", (digest,))


def activate_guest_link(document_type: str, document_id: str, token: str) -> None:
    """Retire older links only after SMTP confirms delivery of the new one."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with LOCK:
        current_connection().execute(
            """UPDATE radis_guest_links SET revoked_at=now()
               WHERE document_type=%s AND document_id=%s AND token_hash<>%s AND revoked_at IS NULL""",
            (document_type, document_id, digest),
        )


def send_invoice_email_now(invoice_id: str, payload: dict[str, Any]) -> dict[str, str]:
    if not invoice_id.isalnum():
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    invoice = read_persisted_document("invoice", invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    if invoice.get("status") == "cancelled":
        raise HTTPException(status_code=409, detail="Une facture annulée ne peut pas être envoyée.")
    path, json_path = invoice_paths(invoice, invoice_id)
    try:
        complete = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=404, detail="Le fichier de la facture est introuvable ou illisible.") from exc
    recipient = str(payload.get("recipient") or complete.get("bill_to", {}).get("email", "")).strip()
    if not valid_email(recipient) or not path.is_file():
        raise HTTPException(status_code=422, detail="Vérifiez l’adresse e-mail et le PDF de la facture.")
    config = read_smtp_settings()
    if not config.get("sender_email") or not valid_email(config["sender_email"]):
        raise HTTPException(status_code=422, detail="Configurez une adresse d’expéditeur SMTP valide dans les paramètres.")
    number = re.sub(r"[^A-Za-z0-9_-]", "_", str(complete.get("invoice_number", invoice_id)))[:80]
    english = complete.get("language") == "en"
    seller = re.sub(r"[\r\n]", " ", str(complete.get("app_settings", {}).get("legal_name") or "RADIS Laboratory"))[:120]
    token, guest_url, access_code, expires_at, retention_days = create_guest_link("invoice", invoice_id, str(complete.get("invoice_number") or invoice_id))
    pdf_content = document_pdf_for_email(complete, "invoice", path, retention_days)
    expiry_date = guest_expiry_label(expires_at, read_state(include_documents=False).get("app_settings", {}), english)
    message = EmailMessage()
    message["Subject"] = f"{'Invoice' if english else 'Facture'} {number} — {seller}"
    message["From"] = formataddr((config.get("sender_name", ""), config["sender_email"]), charset="utf-8")
    message["To"] = recipient
    guest_text = (f"View your invoice: {guest_url}\nInvoice reference: {complete.get('invoice_number')}\nIdentification code: {access_code}\nOnline access: {retention_days} days, until {expiry_date}.\n" if english else f"Consultez votre facture : {guest_url}\nRéférence de facture : {complete.get('invoice_number')}\nCode d’identification : {access_code}\nAccès en ligne : {retention_days} jours, jusqu’au {expiry_date}.\n")
    message.set_content((f"Hello,\n\nPlease find attached invoice {number}.\n{guest_text}\nRegards,\n{seller}" if english else f"Bonjour,\n\nVeuillez trouver ci-joint la facture {number}.\n{guest_text}\nCordialement,\n{seller}"))
    message.add_attachment(pdf_content, maintype="application", subtype="pdf", filename=f"facture-{number}.pdf")
    try:
        smtp_send(message, config)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        revoke_guest_link(token)
        raise HTTPException(status_code=502, detail=f"Échec de l’envoi de la facture : {exc}") from exc
    try:
        activate_guest_link("invoice", invoice_id, token)
    except Exception:
        # SMTP accepted the message. Keep the successful result even if the
        # best-effort cleanup of older links cannot be recorded immediately.
        LOGGER.exception("Could not retire previous invoice guest links after email %s", invoice_id)
    try:
        path.write_bytes(pdf_content)
    except OSError:
        LOGGER.exception("Could not refresh invoice PDF after email %s", invoice_id)
    try:
        with LOCK:
            current_state = read_state()
            current = next((item for item in current_state.get("invoices", []) if item.get("id") == invoice_id), None)
            if current:
                event = {"at": now_iso(), "type": "emailed", "details": f"Envoyée à {recipient} avec lien invité"}
                current.setdefault("events", []).append(event)
                try:
                    complete = json.loads(json_path.read_text(encoding="utf-8"))
                    complete.setdefault("events", []).append(event)
                    complete["updated_at"] = event["at"]
                    json_path.write_text(json.dumps(complete, ensure_ascii=False, indent=2), encoding="utf-8")
                except (OSError, json.JSONDecodeError):
                    LOGGER.exception("Could not persist invoice email event %s", invoice_id)
                write_state(current_state)
    except Exception:
        # SMTP has already accepted the message. An audit/history write must not
        # turn a successful delivery into a retryable failure and cause a duplicate.
        LOGGER.exception("Could not record invoice email event after successful delivery %s", invoice_id)
    return {"status": "sent", "message": f"{'Invoice' if english else 'Facture'} {number} {'sent to' if english else 'envoyée à'} {recipient}."}


def send_quote_email_now(quote_id: str, payload: dict[str, Any]) -> dict[str, str]:
    if not quote_id.isalnum():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    quote = read_persisted_document("quote", quote_id)
    if quote is None:
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    legacy = DATA_DIR / "quotes" / f"{quote_id}.json"
    if not quote.get("inputs") and legacy.is_file():
        try:
            quote.update(json.loads(legacy.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    recipient = str(payload.get("recipient") or quote.get("client", {}).get("email", "")).strip()
    if not valid_email(recipient):
        raise HTTPException(status_code=422, detail="Ajoutez une adresse e-mail valide au devis.")
    path = Path(quote["pdf_path"]) if quote.get("pdf_path") else QUOTE_DIR / f"{quote_id}.pdf"
    if not path.is_file():
        path = DATA_DIR / "quotes" / f"{quote_id}.pdf"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Le PDF de ce devis est introuvable.")
    config = read_smtp_settings()
    if not config.get("sender_email") or not valid_email(config["sender_email"]):
        raise HTTPException(status_code=422, detail="Configurez une adresse d’expéditeur SMTP valide dans les paramètres.")
    safe_number = re.sub(r"[^A-Za-z0-9_-]", "_", str(quote.get("number", quote_id)))[:80] or quote_id
    english = quote.get("language") == "en"
    site_name = re.sub(r"[\r\n]", " ", str(quote.get("app_settings", {}).get("site_title", "RADIS Laboratory")))[:120]
    token, guest_url, access_code, expires_at, retention_days = create_guest_link("quote", quote_id, str(quote.get("number") or quote_id))
    pdf_content = document_pdf_for_email(quote, "quote", path, retention_days)
    expiry_date = guest_expiry_label(expires_at, read_state(include_documents=False).get("app_settings", {}), english)
    message = EmailMessage()
    message["Subject"] = f"{'Quote' if english else 'Devis'} {safe_number} v{quote.get('version', 1)} — {site_name}"
    message["From"] = formataddr((config.get("sender_name", ""), config["sender_email"]), charset="utf-8")
    message["To"] = recipient
    if english:
        message.set_content(f"Hello,\n\nPlease find attached quote {safe_number}, version {quote.get('version', 1)}, prepared by {site_name}.\nView your quote: {guest_url}\nQuote reference: {quote.get('number')}\nIdentification code: {access_code}\nOnline access: {retention_days} days, until {expiry_date}.\n\nRegards,\n{config.get('sender_name', 'RADIS Laboratory')}")
    else:
        message.set_content(f"Bonjour,\n\nVeuillez trouver ci-joint le devis {safe_number} version {quote.get('version', 1)} établi par {site_name}.\nConsultez votre devis : {guest_url}\nRéférence du devis : {quote.get('number')}\nCode d’identification : {access_code}\nAccès en ligne : {retention_days} jours, jusqu’au {expiry_date}.\n\nCordialement,\n{config.get('sender_name', 'RADIS Laboratory')}")
    message.add_attachment(pdf_content, maintype="application", subtype="pdf", filename=f"devis-{safe_number}-v{quote.get('version', 1)}.pdf")
    try:
        smtp_send(message, config)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        revoke_guest_link(token)
        raise HTTPException(status_code=502, detail=f"Échec de l’envoi du devis : {exc}") from exc
    try:
        activate_guest_link("quote", quote_id, token)
    except Exception:
        LOGGER.exception("Could not retire previous quote guest links after email %s", quote_id)
    try:
        path.write_bytes(pdf_content)
    except OSError:
        LOGGER.exception("Could not refresh quote PDF after email %s", quote_id)
    return {"status": "sent", "message": f"{'Quote' if english else 'Devis'} {safe_number} {'sent to' if english else 'envoyé à'} {recipient}."}


def queue_document_email(document_type: str, document_id: str, recipient: str, actor: str) -> dict[str, Any]:
    if not valid_email(recipient):
        raise HTTPException(status_code=422, detail="Saisissez une adresse e-mail valide.")
    config = read_smtp_settings()
    if not config.get("sender_email") or not valid_email(config["sender_email"]):
        raise HTTPException(status_code=422, detail="Configurez une adresse d’expéditeur SMTP valide dans les paramètres.")
    if document_type == "invoice":
        document = read_persisted_document("invoice", document_id)
        if not document:
            raise HTTPException(status_code=404, detail="Facture introuvable.")
        if document.get("status") == "cancelled":
            raise HTTPException(status_code=409, detail="Une facture annulée ne peut pas être envoyée.")
        file_path, _ = invoice_paths(document, document_id)
    else:
        document = read_persisted_document("quote", document_id)
        if not document:
            raise HTTPException(status_code=404, detail="Devis introuvable.")
        file_path = Path(document.get("pdf_path") or QUOTE_DIR / f"{document_id}.pdf")
        if not file_path.is_file():
            file_path = DATA_DIR / "quotes" / f"{document_id}.pdf"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Le PDF du document est introuvable.")

    outbox_id = uuid4().hex
    with connect_database() as connection:
        inserted = connection.execute(
            """INSERT INTO radis_email_outbox(id,document_type,document_id,recipient,requested_by,status)
               VALUES (%s,%s,%s,%s,%s,'queued') ON CONFLICT DO NOTHING RETURNING id""",
            (outbox_id, document_type, document_id, recipient, actor),
        ).fetchone()
        if not inserted:
            existing = connection.execute(
                """SELECT id,status,job_id FROM radis_email_outbox
                   WHERE document_type=%s AND document_id=%s AND lower(recipient)=lower(%s)
                     AND status IN ('queued','sending','uncertain') ORDER BY created_at DESC LIMIT 1""",
                (document_type, document_id, recipient),
            ).fetchone()
            if not existing:
                raise HTTPException(status_code=409, detail="Un autre envoi a été enregistré simultanément; actualisez la page.")
            message = "Vérifiez la boîte d’envoi SMTP avant de relancer cet envoi incertain." if existing[1] == "uncertain" else "Cet envoi est déjà en cours."
            return {"status": existing[1], "delivery_id": existing[0], "job_id": existing[2], "message": message}
    try:
        job, already_active = enqueue_background_task(
            "app.tasks.send_document_email_task", "document-email", 300,
            unique_key=outbox_id, task_args=(outbox_id,),
        )
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET job_id=%s,updated_at=now() WHERE id=%s", (job.id, outbox_id))
    except Exception as exc:
        LOGGER.exception("Mise en file de l’e-mail impossible")
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET status='failed',error=%s,updated_at=now() WHERE id=%s", ("La file de tâches est indisponible.", outbox_id))
        raise HTTPException(status_code=503, detail="La file de tâches est indisponible; l’e-mail n’a pas été envoyé.") from exc
    return {"status": "queued", "delivery_id": outbox_id, "job_id": job.id,
            "message": "Envoi ajouté à la file du worker." if not already_active else "Cet envoi est déjà en cours."}


@app.post("/api/invoices/{invoice_id}/email", status_code=202)
def email_invoice(invoice_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not invoice_id.isalnum():
        raise HTTPException(status_code=404, detail="Facture introuvable.")
    document = read_persisted_document("invoice", invoice_id) or {}
    recipient = str(payload.get("recipient") or document.get("bill_to", {}).get("email", "")).strip()
    return queue_document_email("invoice", invoice_id, recipient, request.state.user["username"])


@app.post("/api/quotes/{quote_id}/email", status_code=202)
def email_quote(quote_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not quote_id.isalnum():
        raise HTTPException(status_code=404, detail="Devis introuvable.")
    document = read_persisted_document("quote", quote_id) or {}
    recipient = str(payload.get("recipient") or document.get("client", {}).get("email", "")).strip()
    return queue_document_email("quote", quote_id, recipient, request.state.user["username"])


def process_document_email(outbox_id: str) -> dict[str, Any]:
    with connect_database() as connection:
        row = connection.execute(
            "SELECT document_type,document_id,recipient,status,attempts FROM radis_email_outbox WHERE id=%s FOR UPDATE",
            (outbox_id,),
        ).fetchone()
        if not row:
            return {"status": "missing"}
        document_type, document_id, recipient, status, attempts = row
        if status in {"sent", "sending", "uncertain"}:
            return {"status": status}
        if attempts >= 5:
            connection.execute("UPDATE radis_email_outbox SET status='failed',error='Nombre maximal de tentatives atteint.' WHERE id=%s", (outbox_id,))
            return {"status": "failed"}
        connection.execute(
            "UPDATE radis_email_outbox SET status='sending',attempts=attempts+1,started_at=now(),updated_at=now(),error='' WHERE id=%s",
            (outbox_id,),
        )
    try:
        send_now = send_invoice_email_now if document_type == "invoice" else send_quote_email_now
        result = send_now(document_id, {"recipient": recipient})
    except SMTPDeliveryUncertain as exc:
        detail = str(exc)[:500]
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET status='uncertain',error=%s,updated_at=now() WHERE id=%s",
                               (detail, outbox_id))
        return {"status": "uncertain", "error": detail}
    except Exception as exc:
        if isinstance(exc, HTTPException):
            detail = str(exc.detail)
        else:
            LOGGER.exception("Envoi du document %s impossible", outbox_id)
            detail = "Erreur du worker pendant l’envoi. Consultez les journaux du conteneur."
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET status='failed',error=%s,updated_at=now() WHERE id=%s", (detail[:500], outbox_id))
        return {"status": "failed", "error": detail[:500]}
    with connect_database() as connection:
        connection.execute("UPDATE radis_email_outbox SET status='sent',error='',sent_at=now(),updated_at=now() WHERE id=%s", (outbox_id,))
    return {"status": "sent", "message": result.get("message", "")}


def email_delivery_access(document_type: str, request: Request) -> None:
    roles = set(request.state.user.get("roles", []))
    required = "billing" if document_type == "invoice" else "quotes"
    if "admin" not in roles and required not in roles:
        raise HTTPException(status_code=403, detail="Accès refusé à cet envoi.")


@app.get("/api/email-deliveries/{delivery_id}")
def get_email_delivery(delivery_id: str, request: Request) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", delivery_id):
        raise HTTPException(status_code=404, detail="Envoi introuvable.")
    with connect_database() as connection:
        row = connection.execute(
            """SELECT document_type,document_id,recipient,status,attempts,error,created_at,started_at,sent_at
               FROM radis_email_outbox WHERE id=%s""", (delivery_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Envoi introuvable.")
    email_delivery_access(row[0], request)
    status = row[3]
    error_message = row[5]
    if status == "sending" and row[7] and (datetime.now(row[7].tzinfo) - row[7]).total_seconds() > 900:
        status = "uncertain"
        error_message = "L’envoi est resté sans confirmation. Vérifiez la boîte d’envoi SMTP avant de réessayer."
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET status='uncertain',error=%s,updated_at=now() WHERE id=%s AND status='sending'",
                               (error_message, delivery_id))
    return {"delivery_id": delivery_id, "document_type": row[0], "document_id": row[1], "recipient": row[2],
            "status": status, "attempts": row[4], "error": error_message, "created_at": row[6].isoformat(),
            "sent_at": row[8].isoformat() if row[8] else None}


@app.post("/api/email-deliveries/{delivery_id}/retry", status_code=202)
def retry_email_delivery(delivery_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", delivery_id):
        raise HTTPException(status_code=404, detail="Envoi introuvable.")
    with connect_database() as connection:
        row = connection.execute("SELECT document_type,status,attempts,started_at FROM radis_email_outbox WHERE id=%s FOR UPDATE", (delivery_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Envoi introuvable.")
        email_delivery_access(row[0], request)
        status = row[1]
        if status == "sending" and row[3] and (datetime.now(row[3].tzinfo) - row[3]).total_seconds() > 900:
            status = "uncertain"
            connection.execute("UPDATE radis_email_outbox SET status='uncertain',error=%s,updated_at=now() WHERE id=%s",
                ("L’envoi est resté sans confirmation. Vérifiez la boîte d’envoi SMTP avant de réessayer.", delivery_id))
        confirmed_uncertain = status == "uncertain" and payload.get("confirm_uncertain") is True
        if (status != "failed" and not confirmed_uncertain) or row[2] >= 5:
            raise HTTPException(status_code=409, detail="Un envoi en échec peut être relancé. Un envoi incertain exige une confirmation explicite après vérification SMTP; la limite est de cinq tentatives.")
        connection.execute("UPDATE radis_email_outbox SET status='queued',error='',updated_at=now() WHERE id=%s", (delivery_id,))
    try:
        job, _ = enqueue_background_task("app.tasks.send_document_email_task", "document-email", 300,
                                         unique_key=delivery_id, task_args=(delivery_id,))
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET job_id=%s,updated_at=now() WHERE id=%s", (job.id, delivery_id))
    except Exception as exc:
        with connect_database() as connection:
            connection.execute("UPDATE radis_email_outbox SET status='failed',error=%s,updated_at=now() WHERE id=%s",
                               ("La file de tâches est indisponible.", delivery_id))
        raise HTTPException(status_code=503, detail="La file de tâches est indisponible; relance non lancée.") from exc
    return {"status": "queued", "delivery_id": delivery_id, "job_id": job.id}


def stock_text(value: Any, label: str, limit: int, required: bool = False) -> str:
    text = str(value or "").strip()
    if (required and not text) or len(text) > limit or any(ord(char) < 32 and char not in "\t" for char in text):
        raise HTTPException(status_code=422, detail=f"Le champ {label} est invalide.")
    return text


def stock_decimal(value: Any, label: str, minimum: Decimal = Decimal("0"), maximum: Decimal = Decimal("1000000000")) -> Decimal:
    text = str(value).strip() if value is not None else ""
    if isinstance(value, str) and not re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", text):
        raise HTTPException(status_code=422, detail=f"Le champ {label} doit être un nombre valide (ex. 0,5).")
    try:
        number = Decimal(text.replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"Le champ {label} doit être un nombre valide (ex. 0,5).") from exc
    if not number.is_finite() or not minimum <= number <= maximum:
        raise HTTPException(status_code=422, detail=f"Le champ {label} est hors limites.")
    return number


def stock_require_precision(value: Decimal, label: str, decimal_places: int) -> Decimal:
    quantum = Decimal(1).scaleb(-decimal_places)
    if value != value.quantize(quantum):
        if label == "poids de bobine":
            detail = "Le poids de bobine ne peut pas comporter plus de deux décimales (0,01 g)."
        else:
            suffix = "" if decimal_places == 1 else "s"
            detail = f"Le champ {label} accepte au maximum {decimal_places} décimale{suffix}."
        raise HTTPException(status_code=422, detail=detail)
    return value


def stock_number(value: Any, label: str, minimum: float = 0, maximum: float = 1_000_000_000) -> float:
    return float(stock_decimal(value, label, Decimal(str(minimum)), Decimal(str(maximum))))


def stock_integer(value: Any, label: str, minimum: int = 0, maximum: int = 1_000_000_000) -> int:
    number = stock_decimal(value, label, Decimal(minimum), Decimal(maximum))
    if number != number.to_integral_value():
        raise HTTPException(status_code=422, detail=f"Le champ {label} doit être un nombre entier.")
    return int(number)


def stock_document_allocations(lines: Any) -> dict[str, Decimal]:
    allocations: dict[str, Decimal] = {}
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        item_id = str(line.get("stock_filament_id") or "")
        if not re.fullmatch(r"[a-f0-9]{32}", item_id):
            continue
        model_g = max(Decimal("0"), stock_decimal(line.get("model_g") or 0, "poids matière", Decimal("-1000000000")))
        support_g = max(Decimal("0"), stock_decimal(line.get("support_g") or 0, "poids support", Decimal("-1000000000")))
        grams = model_g + support_g
        if grams > 0:
            allocations[item_id] = allocations.get(item_id, Decimal("0")) + grams
    return allocations


def stock_material_signature(lines: Any) -> dict[str, tuple[Decimal, Decimal]]:
    """Capture per-spool model/support grams for consumed-quote edit protection."""
    signature: dict[str, list[Decimal]] = {}
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        item_id = str(line.get("stock_filament_id") or "")
        if not re.fullmatch(r"[a-f0-9]{32}", item_id):
            continue
        model_g = max(Decimal("0"), stock_decimal(line.get("model_g") or 0, "poids matière", Decimal("-1000000000")))
        support_g = max(Decimal("0"), stock_decimal(line.get("support_g") or 0, "poids support", Decimal("-1000000000")))
        if model_g or support_g:
            amounts = signature.setdefault(item_id, [Decimal("0"), Decimal("0")])
            amounts[0] += model_g
            amounts[1] += support_g
    return {item_id: (amounts[0], amounts[1]) for item_id, amounts in signature.items()}


def stock_lot_exists(connection: Any, lot_code: str, except_id: str = "") -> bool:
    query = "SELECT 1 FROM radis_stock_filaments WHERE lower(btrim(lot_code))=lower(btrim(%s))"
    params: tuple[Any, ...] = (lot_code,)
    if except_id:
        query += " AND id<>%s"
        params += (except_id,)
    return connection.execute(query, params).fetchone() is not None


def generate_stock_lot(connection: Any) -> str:
    for _ in range(20):
        candidate = f"BOB-{uuid4().hex[:12].upper()}"
        if not stock_lot_exists(connection, candidate):
            return candidate
    raise HTTPException(status_code=503, detail="Impossible de générer un identifiant de bobine unique.")


def filament_stock_row(row: tuple[Any, ...]) -> dict[str, Any]:
    return {"id": row[0], "brand": row[1], "material": row[2], "color": row[3], "product_key": row[4], "sku": row[5],
            "initial_weight_g": float(row[6]), "remaining_weight_g": float(row[7]), "purchase_cost_eur": float(row[8]),
            "location": row[9], "lot_code": row[10], "notes": row[11], "received_at": row[12].isoformat(), "created_by": row[13],
            "low_stock_alert_enabled": bool(row[14]), "low_stock_alert_mode": row[15],
            "low_stock_alert_threshold_g": float(row[16])}


def filament_stock_summary(filaments: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize remaining filament and prorated purchase value in EUR."""
    remaining_total = Decimal("0")
    estimated_value = Decimal("0")
    unpriced_spools = 0
    for filament in filaments:
        try:
            remaining = Decimal(str(filament.get("remaining_weight_g") or 0))
        except (InvalidOperation, TypeError, ValueError):
            remaining = Decimal("0")
        if not remaining.is_finite() or remaining < 0:
            remaining = Decimal("0")
        remaining_total += remaining
        if remaining <= 0:
            continue

        try:
            initial = Decimal(str(filament.get("initial_weight_g") or 0))
        except (InvalidOperation, TypeError, ValueError):
            initial = Decimal("0")
        try:
            price_value = filament.get("purchase_cost_eur")
            price = None if price_value is None else Decimal(str(price_value))
        except (InvalidOperation, TypeError, ValueError):
            price = None
        if (price is None or not price.is_finite() or price < 0
                or not initial.is_finite() or initial <= 0):
            unpriced_spools += 1
            continue
        estimated_value += price * min(remaining, initial) / initial

    return {
        "spool_count": len(filaments),
        "remaining_weight_g": float(remaining_total),
        "estimated_value_eur": float(estimated_value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "unpriced_spool_count": unpriced_spools,
        "value_complete": unpriced_spools == 0,
    }


def material_stock_row(row: tuple[Any, ...]) -> dict[str, Any]:
    return {"id": row[0], "name": row[1], "category": row[2], "quantity": float(row[3]), "unit": row[4],
            "minimum_quantity": float(row[5]), "unit_cost_eur": float(row[6]), "location": row[7], "sku": row[8],
            "notes": row[9], "created_by": row[10], "updated_at": row[11].isoformat(),
            "low_stock_alert_enabled": bool(row[12])}


def ensure_stock_category(connection: Any, name: str | None) -> str | None:
    if not name:
        return None
    existing = connection.execute("SELECT name FROM radis_stock_categories WHERE lower(name)=lower(%s)", (name,)).fetchone()
    if existing:
        return existing[0]
    connection.execute("INSERT INTO radis_stock_categories(id,name) VALUES (%s,%s) ON CONFLICT DO NOTHING", (uuid4().hex, name))
    existing = connection.execute("SELECT name FROM radis_stock_categories WHERE lower(name)=lower(%s)", (name,)).fetchone()
    return existing[0] if existing else name


@app.get("/api/stock")
def get_stock(history_limit: int = 1000) -> dict[str, Any]:
    history_limit = min(max(history_limit, 1), 5000)
    state = read_state(include_documents=False)
    app_settings = state.get("app_settings", {})
    if app_settings.get("stock_source") == "tigersystem":
        filament_error = ""
        try:
            inventory = read_tigersystem_inventory(
                str(app_settings.get("tigersystem_email") or ""),
                decrypt_tigersystem_password(app_settings),
            )
            filaments = inventory["filaments"]
        except TigerSystemError as exc:
            filament_error = str(exc)
            filaments = []
        except HTTPException as exc:
            filament_error = str(exc.detail)
            filaments = []
        stock_summary = filament_stock_summary(filaments) if not filament_error else None
        with connect_database() as connection:
            materials = connection.execute(
                """SELECT id,name,category,quantity,unit,minimum_quantity,unit_cost_eur,location,sku,notes,created_by,updated_at,low_stock_alert_enabled
                   FROM radis_stock_materials WHERE archived_at IS NULL ORDER BY lower(category),lower(name)"""
            ).fetchall()
            movements = connection.execute(
                """SELECT id,item_type,item_id,movement_type,quantity,unit,total_cost_eur,reference,details,actor,occurred_at,item_label
                   FROM radis_stock_movements WHERE item_type='material'
                   ORDER BY occurred_at DESC,id DESC LIMIT %s""", (history_limit,)
            ).fetchall()
            categories = connection.execute("SELECT id,name FROM radis_stock_categories ORDER BY lower(name)").fetchall()
        return {"filaments": filaments, "filament_error": filament_error,
                "stock_summary": stock_summary, "stock_summary_error": filament_error,
                "materials": [material_stock_row(row) for row in materials],
                "categories": [{"id": row[0], "name": row[1]} for row in categories],
                "movements": [{"id": row[0], "item_type": row[1], "item_id": row[2], "type": row[3], "quantity": float(row[4]),
                               "unit": row[5], "total_cost_eur": float(row[6]), "reference": row[7], "details": row[8],
                               "actor": row[9], "occurred_at": row[10].isoformat(), "item_label": row[11]} for row in movements],
                "catalog": [], "currency": app_settings.get("currency", "EUR"), "source": "tigersystem",
                "source_name": "TigerSystem", "read_only": False, "filaments_read_only": True,
                "label_printer": {"qr_enabled": False, "description_enabled": False},
                "language": app_settings.get("language", "fr")}
    with connect_database() as connection:
        filaments = connection.execute(
            """SELECT id,brand,material,color,product_key,sku,initial_weight_g,remaining_weight_g,purchase_cost_eur,location,lot_code,notes,received_at,created_by,
                      low_stock_alert_enabled,low_stock_alert_mode,low_stock_alert_threshold_g
               FROM radis_stock_filaments WHERE archived_at IS NULL ORDER BY lower(material),lower(color),received_at DESC"""
        ).fetchall()
        materials = connection.execute(
            """SELECT id,name,category,quantity,unit,minimum_quantity,unit_cost_eur,location,sku,notes,created_by,updated_at,low_stock_alert_enabled
               FROM radis_stock_materials WHERE archived_at IS NULL ORDER BY lower(category),lower(name)"""
        ).fetchall()
        movements = connection.execute(
            """SELECT id,item_type,item_id,movement_type,quantity,unit,total_cost_eur,reference,details,actor,occurred_at,item_label
               FROM radis_stock_movements ORDER BY occurred_at DESC,id DESC LIMIT %s""", (history_limit,)
        ).fetchall()
        categories = connection.execute("SELECT id,name FROM radis_stock_categories ORDER BY lower(name)").fetchall()
    filament_rows = [filament_stock_row(row) for row in filaments]
    stock_summary = filament_stock_summary(filament_rows)
    return {"filaments": filament_rows, "stock_summary": stock_summary, "stock_summary_error": "",
            "materials": [material_stock_row(row) for row in materials],
            "categories": [{"id": row[0], "name": row[1]} for row in categories],
            "movements": [{"id": row[0], "item_type": row[1], "item_id": row[2], "type": row[3], "quantity": float(row[4]),
                           "unit": row[5], "total_cost_eur": float(row[6]), "reference": row[7], "details": row[8],
                           "actor": row[9], "occurred_at": row[10].isoformat(), "item_label": row[11]} for row in movements],
            "catalog": state.get("catalog", []), "currency": state.get("app_settings", {}).get("currency", "EUR"),
            "source": "local", "source_name": "RADIS", "read_only": False,
            "filaments_read_only": False,
            "label_printer": {
                "qr_enabled": bool(state.get("app_settings", {}).get("stock_round_printer_enabled") and state.get("app_settings", {}).get("stock_round_printer_ip")),
                "description_enabled": bool(state.get("app_settings", {}).get("stock_description_printer_enabled") and state.get("app_settings", {}).get("stock_description_printer_ip")),
            },
            "language": state.get("app_settings", {}).get("language", "fr")}


def update_job_progress(job_id: str, stage: str, completed: int, total: int) -> None:
    if not job_id:
        return
    try:
        from rq import Job
        connection = redis_connection()
        job = Job.fetch(job_id, connection=connection)
        job.meta["progress"] = {"stage": stage, "completed": completed, "total": total,
                                 "percent": min(100, int(completed * 100 / max(1, total)))}
        job.save_meta()
    except Exception:
        LOGGER.debug("Progression de la tâche %s non enregistrée", job_id, exc_info=True)


_STOCK_IMPORT_MATCH_QUERY = """SELECT id,brand,material,color,sku,initial_weight_g,remaining_weight_g,
                                    purchase_cost_eur,location,lot_code,notes,external_source,external_id
                               FROM radis_stock_filaments WHERE ({condition}) AND archived_at IS NULL"""


def stock_import_matches(connection: Any, item: dict[str, Any]) -> list[tuple[Any, ...]]:
    """Find an imported spool by its stable source identity or its RADIS origin ID."""
    matches: dict[str, tuple[Any, ...]] = {}
    source = str(item.get("external_source") or "")
    external_id = str(item.get("external_id") or "")
    source_row_id = str(item.get("source_row_id") or "")
    conditions: list[str] = []
    params: list[Any] = []
    if source and external_id:
        conditions.append("(external_source=%s AND external_id=%s)")
        params.extend((source, external_id))
    local_ids: set[str] = set()
    if source_row_id:
        local_ids.add(source_row_id)
    # A RADIS-origin identity also matches a manually created row when a backup is
    # returned to its source database, where that row has no external identity yet.
    if source == "radis" and external_id:
        local_ids.add(external_id)
    for local_id in sorted(local_ids):
        conditions.append("id=%s")
        params.append(local_id)
    if not conditions:
        return []
    rows = connection.execute(_STOCK_IMPORT_MATCH_QUERY.format(condition=" OR ".join(conditions)), tuple(params)).fetchall()
    return list({str(row[0]): row for row in rows}.values())


def stock_import_conflicts(existing: tuple[Any, ...], item: dict[str, Any]) -> list[str]:
    fields = (
        ("brand", "marque", existing[1], item.get("brand")),
        ("material", "matière", existing[2], item.get("material")),
        ("color", "couleur", existing[3], item.get("color")),
        ("sku", "SKU", existing[4], item.get("sku")),
        ("initial_weight_g", "poids initial", existing[5], item.get("initial_weight_g")),
        ("remaining_weight_g", "poids restant", existing[6], item.get("remaining_weight_g")),
        ("purchase_cost_eur", "prix d’achat", existing[7], item.get("purchase_cost_eur")),
        ("location", "emplacement", existing[8], item.get("location")),
        ("lot_code", "lot", existing[9], item.get("lot_code")),
        ("notes", "notes", existing[10], item.get("notes")),
    )
    changed: list[str] = []
    for key, label, old, new in fields:
        if key in {"initial_weight_g", "remaining_weight_g", "purchase_cost_eur"}:
            same = Decimal(str(old or 0)).quantize(Decimal("0.01")) == Decimal(str(new or 0)).quantize(Decimal("0.01"))
        else:
            old_text = " ".join(str(old or "").split())
            new_text = " ".join(str(new or "").split())
            same = old_text == new_text
        if not same:
            changed.append(label)
    return changed


def review_stock_import(connection: Any, preview: dict[str, Any]) -> tuple[list[bool], list[dict[str, Any]]]:
    duplicates: list[bool] = []
    conflicts: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for item in preview["rows"]:
        identity = (str(item.get("external_source") or preview["source"]), str(item.get("external_id") or ""))
        previous = seen.get(identity)
        if previous is not None:
            previous_row = (None, previous.get("brand"), previous.get("material"), previous.get("color"),
                            previous.get("sku"), previous.get("initial_weight_g"), previous.get("remaining_weight_g"),
                            previous.get("purchase_cost_eur"), previous.get("location"), previous.get("lot_code"),
                            previous.get("notes"))
            changed = stock_import_conflicts(previous_row, item)
            if previous.get("source_row_id") and item.get("source_row_id") and previous["source_row_id"] != item["source_row_id"]:
                changed.append("plusieurs identifiants source pour la même bobine")
            duplicates.append(not changed)
            if changed:
                conflicts.append({"line": item.get("source_line", 0), "external_id": item.get("external_id", ""), "fields": changed})
            continue
        seen[identity] = item
        matches = stock_import_matches(connection, item)
        changed: list[str] = []
        if len(matches) > 1:
            changed = ["plusieurs bobines correspondent à la même identité"]
        elif matches:
            changed = stock_import_conflicts(matches[0], item)
        duplicates.append(bool(matches) and not changed)
        if changed:
            conflicts.append({"line": item.get("source_line", 0), "external_id": item.get("external_id", ""), "fields": changed})
    return duplicates, conflicts


def inspect_stock_import_preview(preview: dict[str, Any]) -> dict[str, Any]:
    with connect_database() as connection:
        duplicates, conflicts = review_stock_import(connection, preview)
    preview["duplicates"] = sum(duplicates)
    preview["conflicts"] = conflicts
    return preview


def commit_stock_preview(preview: dict[str, Any], actor: str, job_id: str = "") -> dict[str, Any]:
    imported = duplicates_count = renumbered_lots = 0
    total = len(preview["rows"])
    with LOCK:
        connection = current_connection()
        duplicate_rows, conflicts = review_stock_import(connection, preview)
        if conflicts:
            first = conflicts[0]
            raise ValueError(f"Import bloqué : conflit à la ligne {first['line']} ({', '.join(first['fields'])}). Réanalysez le fichier et vérifiez les données avant de recommencer.")
        duplicates_count = sum(duplicate_rows)
        for index, item in enumerate(preview["rows"], start=1):
            if duplicate_rows[index - 1]:
                continue
            lot_code = stock_text(item.get("lot_code"), "identification de la bobine", 120)
            notes = str(item.get("notes") or "")
            if not lot_code or stock_lot_exists(connection, lot_code):
                if lot_code:
                    notes = f"{notes}\nLot/ID source : {lot_code}".strip()
                lot_code = generate_stock_lot(connection)
                renumbered_lots += 1
            item_id = uuid4().hex
            connection.execute(
                """INSERT INTO radis_stock_filaments
                   (id,brand,material,color,product_key,sku,initial_weight_g,remaining_weight_g,purchase_cost_eur,location,lot_code,notes,created_by,external_source,external_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (item_id, item["brand"], item["material"], item["color"], item["product_key"], item["sku"],
                 item["initial_weight_g"], item["remaining_weight_g"], item["purchase_cost_eur"], item["location"],
                 lot_code, notes, actor, item.get("external_source") or preview["source"], item["external_id"]),
            )
            label = " · ".join(part for part in (item["brand"], item["material"], item["color"], item["sku"]) if part)
            connection.execute(
                """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,total_cost_eur,reference,details,actor,item_label)
                   VALUES ('filament',%s,'purchase',%s,'g',%s,%s,%s,%s,%s)""",
                (item_id, item["initial_weight_g"], item["purchase_cost_eur"], lot_code,
                 f"Import {preview['source']}", actor, label),
            )
            audit_event(actor, "stock_filament_imported", item_id, {"source": preview["source"], "external_id": item["external_id"]})
            imported += 1
            if job_id and (index == 1 or index % 50 == 0 or index == total):
                update_job_progress(job_id, "importing", index, total)
    return {"source": preview["source"], "imported": imported, "duplicates": duplicates_count,
            "renumbered_lots": renumbered_lots, "skipped_unavailable": preview["skipped_unavailable"],
            "warnings": preview["warnings"]}


def process_stock_import(import_id: str, filename: str, default_weight_g: float,
                         price_currency: str, actor: str, job_id: str = "") -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", import_id):
        raise ValueError("Identifiant d’import invalide.")
    extension = Path(filename).suffix.lower()
    if extension not in {".csv", ".tsv", ".txt", ".xlsx", ".json"}:
        raise ValueError("Format d’import invalide.")
    import_path = DATA_DIR / "stock-imports" / f"{import_id}{extension}"
    completed = False
    try:
        raw = import_path.read_bytes()
        state = read_state(include_documents=False)
        update_job_progress(job_id, "parsing", 0, 1)
        preview = parse_upload(filename, raw, default_weight_g,
                               state.get("currency_rates", {}).get("rates", {}), price_currency)
        result = commit_stock_preview(preview, actor, job_id)
        from .notifications import refresh_alerts

        refresh_alerts()
        completed = True
        return result
    finally:
        if completed:
            import_path.unlink(missing_ok=True)


@app.post("/api/stock/categories", status_code=201)
def create_stock_category(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    name = stock_text(payload.get("name"), "catégorie", 100, True)
    with LOCK:
        connection = current_connection()
        existing = connection.execute("SELECT id,name FROM radis_stock_categories WHERE lower(name)=lower(%s)", (name,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Cette catégorie existe déjà.")
        category_id = uuid4().hex
        connection.execute("INSERT INTO radis_stock_categories(id,name) VALUES (%s,%s)", (category_id, name))
        audit_event(request.state.user["username"], "stock_category_created", category_id, {"name": name})
    return {"id": category_id, "name": name}


@app.put("/api/stock/categories/{category_id}")
def update_stock_category(category_id: str, payload: dict[str, Any], request: Request) -> dict[str, bool]:
    if not re.fullmatch(r"[a-f0-9]{32}", category_id):
        raise HTTPException(status_code=404, detail="Catégorie introuvable.")
    name = stock_text(payload.get("name"), "catégorie", 100, True)
    with LOCK:
        connection = current_connection()
        old = connection.execute("SELECT name FROM radis_stock_categories WHERE id=%s FOR UPDATE", (category_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="Catégorie introuvable.")
        duplicate = connection.execute("SELECT 1 FROM radis_stock_categories WHERE lower(name)=lower(%s) AND id<>%s", (name, category_id)).fetchone()
        if duplicate:
            raise HTTPException(status_code=409, detail="Cette catégorie existe déjà.")
        connection.execute("UPDATE radis_stock_categories SET name=%s,updated_at=now() WHERE id=%s", (name, category_id))
        connection.execute("UPDATE radis_stock_materials SET category=%s,updated_at=now() WHERE lower(category)=lower(%s)", (name, old[0]))
        audit_event(request.state.user["username"], "stock_category_updated", category_id, {"name": name})
    return {"ok": True}


@app.delete("/api/stock/categories/{category_id}")
def delete_stock_category(category_id: str, request: Request) -> dict[str, bool]:
    if not re.fullmatch(r"[a-f0-9]{32}", category_id):
        raise HTTPException(status_code=404, detail="Catégorie introuvable.")
    with LOCK:
        connection = current_connection()
        category = connection.execute("SELECT name FROM radis_stock_categories WHERE id=%s FOR UPDATE", (category_id,)).fetchone()
        if not category:
            raise HTTPException(status_code=404, detail="Catégorie introuvable.")
        connection.execute("UPDATE radis_stock_materials SET category=NULL,updated_at=now() WHERE lower(category)=lower(%s)", (category[0],))
        connection.execute("DELETE FROM radis_stock_categories WHERE id=%s", (category_id,))
        audit_event(request.state.user["username"], "stock_category_deleted", category_id, {"name": category[0]})
    return {"ok": True}


@app.post("/api/stock/filaments/import")
def import_stock_filaments(request: Request, file: UploadFile = File(...), default_weight_g: float = Form(1000), price_currency: str = Form("EUR"), commit: bool = Form(False)) -> dict[str, Any]:
    if not file.filename or len(file.filename) > 255:
        raise HTTPException(status_code=422, detail="Nom de fichier invalide.")
    weight = stock_number(default_weight_g, "poids par défaut", .1, 100_000)
    price_currency = price_currency.upper().strip()
    if price_currency not in {"EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY"}:
        raise HTTPException(status_code=422, detail="Devise d’import non prise en charge.")
    raw = file.file.read(MAX_STOCK_IMPORT_BYTES + 1)
    file.file.close()
    if len(raw) > MAX_STOCK_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="Le fichier dépasse la limite de 10 Mo.")
    actor = request.state.user["username"]
    if commit:
        extension = Path(file.filename).suffix.lower()
        if extension not in {".csv", ".tsv", ".txt", ".xlsx", ".json"}:
            raise HTTPException(status_code=422, detail="Formats acceptés : CSV, TSV, XLSX ou JSON.")
        import_id = uuid4().hex
        import_dir = DATA_DIR / "stock-imports"
        import_dir.mkdir(parents=True, exist_ok=True)
        staged_path = import_dir / f"{import_id}{extension}"
        fd = os.open(staged_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        try:
            job, _ = enqueue_background_task("app.tasks.import_stock_task", "stock-import", 1800,
                unique_key=import_id, task_args=(import_id, file.filename, weight, price_currency, actor))
        except Exception as exc:
            staged_path.unlink(missing_ok=True)
            LOGGER.exception("Mise en file de l’import de stock impossible")
            raise HTTPException(status_code=503, detail="La file Redis est indisponible; import non lancé.") from exc
        return {"status": "queued", "job_id": job.id, "import_id": import_id,
                "message": "Import placé dans la file du worker."}
    try:
        state = read_state(include_documents=False)
        exchange_rates = state.get("currency_rates", {}).get("rates", {})
        preview = parse_upload(file.filename, raw, weight, exchange_rates, price_currency)
        preview = inspect_stock_import_preview(preview)
    except (ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {key: value for key, value in preview.items() if key != "rows"}


@app.get("/api/stock/import-jobs/{job_id}")
def get_stock_import_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    try:
        job = background_job_status(job_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="La file Redis est indisponible.") from exc
    if not job or job.get("task_kind") != "stock-import":
        raise HTTPException(status_code=404, detail="Tâche d’import introuvable ou expirée.")
    return job


@app.post("/api/stock/import-jobs/{job_id}/retry", status_code=202)
def retry_stock_import_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    from rq import Job
    try:
        connection = redis_connection()
        previous = Job.fetch(job_id, connection=connection)
        status = str(getattr(previous.get_status(refresh=True), "value", previous.get_status()))
        if previous.meta.get("task_kind") != "stock-import" or status not in {"failed", "stopped", "canceled"}:
            raise HTTPException(status_code=409, detail="Seul un import en échec peut être relancé.")
        args = previous.args
        if len(args) != 7:
            raise HTTPException(status_code=409, detail="Paramètres de relance de l’import introuvables.")
        _, _, import_id, filename, weight, currency, actor = args
        extension = Path(str(filename)).suffix.lower()
        staged = DATA_DIR / "stock-imports" / f"{import_id}{extension}"
        if not staged.is_file():
            raise HTTPException(status_code=410, detail="Le fichier temporaire de cet import a expiré.")
        queued, active = enqueue_background_task("app.tasks.import_stock_task", "stock-import", 1800,
            unique_key=str(import_id), task_args=(str(import_id), str(filename), float(weight), str(currency), str(actor)))
        queued.meta["retry_of"] = job_id; queued.save_meta()
        return {"status": "queued", "job_id": queued.id, "already_active": active}
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.exception("Relance de l’import de stock impossible")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; relance non lancée.") from exc


def serialize_stock_filaments(export_format: str, job_id: str = "") -> tuple[bytes, str]:
    with connect_database() as connection:
        rows = connection.execute(
            """SELECT id,brand,material,color,sku,initial_weight_g,remaining_weight_g,purchase_cost_eur,location,lot_code,notes,external_source,external_id
               FROM radis_stock_filaments WHERE archived_at IS NULL ORDER BY lower(material),lower(color),received_at,id"""
        ).fetchall()
    output = io.StringIO(newline="")
    def safe_csv_row(values: dict[str, Any]) -> dict[str, Any]:
        return {key: ("'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value) for key, value in values.items()}
    if export_format == "radis":
        headers = ["radis_format_version", "id", "external_source", "external_id", "brand", "material", "color", "sku", "initial_weight_g", "remaining_weight_g", "purchase_cost_eur", "location", "lot_code", "notes"]
        writer = csv.DictWriter(output, fieldnames=headers); writer.writeheader()
        for index,row in enumerate(rows,1):
            values = {
                "radis_format_version": RADIS_CSV_FORMAT_VERSION, "id": row[0],
                "external_source": row[11] or "", "external_id": row[12] or "",
                "brand": row[1], "material": row[2], "color": row[3], "sku": row[4],
                "initial_weight_g": row[5], "remaining_weight_g": row[6], "purchase_cost_eur": row[7],
                "location": row[8], "lot_code": row[9], "notes": row[10],
            }
            for field in ("id", "external_source", "external_id", "brand", "material", "color", "sku", "location", "lot_code", "notes"):
                values[field] = encode_radis_csv_text(values[field])
            writer.writerow(values)
            if job_id and (index % 500 == 0 or index == len(rows)): update_job_progress(job_id,"exporting",index,len(rows))
        filename = "radis-filaments-stock.csv"
    elif export_format == "spoolman":
        headers = ["id", "filament_name", "material", "color_name", "vendor_name", "initial_weight", "remaining_weight", "price", "location", "lot_nr", "comment"]
        writer = csv.DictWriter(output, fieldnames=headers); writer.writeheader()
        for index,row in enumerate(rows,1):
            writer.writerow(safe_csv_row({"id": row[0], "filament_name": " ".join(part for part in (row[2], row[3]) if part),
                "material": row[2], "color_name": row[3], "vendor_name": row[1], "initial_weight": row[5],
                "remaining_weight": row[6], "price": row[7], "location": row[8], "lot_nr": row[9], "comment": row[10]}))
            if job_id and (index % 500 == 0 or index == len(rows)): update_job_progress(job_id,"exporting",index,len(rows))
        filename = "spoolman-spools.csv"
    else:
        headers = ["ID", "Pièce", "Quantity", "Numéro de série", "Code de lot", "Emplacement du stock", "En Stock", "Prix d'achat", "Devise", "Pièce.Nom", "Pièce.Description", "Pièce fournisseur.SKU", "Poids initial (g)", "Poids restant (g)", "Marque"]
        writer = csv.DictWriter(output, fieldnames=headers); writer.writeheader()
        for index,row in enumerate(rows,1):
            writer.writerow(safe_csv_row({"ID": row[12] or row[0], "Pièce": row[4] or row[2], "Quantity": "1", "Numéro de série": row[9], "Code de lot": row[9],
                "Emplacement du stock": row[8], "En Stock": "True", "Prix d'achat": row[7], "Devise": "EUR",
                "Pièce.Nom": " ".join(part for part in (row[2], row[3]) if part), "Pièce.Description": row[10],
                "Pièce fournisseur.SKU": row[4], "Poids initial (g)": row[5], "Poids restant (g)": row[6], "Marque": row[1]}))
            if job_id and (index % 500 == 0 or index == len(rows)): update_job_progress(job_id,"exporting",index,len(rows))
        filename = "inventree-stock-items.csv"
    return ("\ufeff" + output.getvalue()).encode("utf-8"), filename


def process_stock_export(export_id: str, export_format: str, job_id: str = "") -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", export_id) or export_format not in {"radis", "spoolman", "inventree"}:
        raise ValueError("Paramètres d’export invalides.")
    update_job_progress(job_id, "preparing", 0, 1)
    data, filename = serialize_stock_filaments(export_format, job_id)
    export_dir = DATA_DIR / "stock-exports"; export_dir.mkdir(parents=True, exist_ok=True)
    target = export_dir / f"{export_id}.csv"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle: handle.write(data)
    update_job_progress(job_id, "ready", 1, 1)
    return {"status": "finished", "export_id": export_id, "filename": filename, "download_url": f"/api/stock/exports/{export_id}"}


@app.get("/api/stock/filaments/export")
def export_stock_filaments(request: Request, format: str = "radis") -> Response:
    export_format = format.lower()
    if export_format not in {"radis", "spoolman", "inventree"}:
        raise HTTPException(status_code=422, detail="Formats disponibles : radis, spoolman ou inventree.")
    with connect_database() as connection:
        count = connection.execute("SELECT count(*) FROM radis_stock_filaments WHERE archived_at IS NULL").fetchone()[0]
    if count >= 1000:
        export_id = uuid4().hex
        try:
            job, _ = enqueue_background_task("app.tasks.export_stock_task", "stock-export", 1800,
                unique_key=export_id, task_args=(export_id, export_format))
        except Exception as exc:
            LOGGER.exception("Mise en file de l’export de stock impossible")
            raise HTTPException(status_code=503, detail="La file Redis est indisponible; export non lancé.") from exc
        return JSONResponse(status_code=202, content={"status": "queued", "job_id": job.id, "export_id": export_id,
            "message": "Export placé dans la file du worker."})
    data, filename = serialize_stock_filaments(export_format)
    return Response(data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/stock/export-jobs/{job_id}")
def get_stock_export_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    try:
        job = background_job_status(job_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="La file Redis est indisponible.") from exc
    if not job or job.get("task_kind") != "stock-export":
        raise HTTPException(status_code=404, detail="Tâche d’export introuvable ou expirée.")
    return job


@app.get("/api/stock/exports/{export_id}")
def download_stock_export(export_id: str) -> Response:
    if not re.fullmatch(r"[a-f0-9]{32}", export_id):
        raise HTTPException(status_code=404, detail="Export introuvable.")
    root = (DATA_DIR / "stock-exports").resolve()
    target = (root / f"{export_id}.csv").resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404, detail="Export introuvable ou expiré.")
    return FileResponse(target, media_type="text/csv; charset=utf-8", filename="radis-filaments-stock.csv")


@app.get("/api/stock/filament-options")
def stock_filament_options() -> list[dict[str, Any]]:
    settings = read_state(include_documents=False).get("app_settings", {})
    if settings.get("stock_source") == "tigersystem":
        try:
            inventory = read_tigersystem_inventory(
                str(settings.get("tigersystem_email") or ""), decrypt_tigersystem_password(settings))
        except TigerSystemError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return [{"id": f"tigersystem:{row['external_id']}", "external_source": "tigersystem",
                 "external_id": row["external_id"], "brand": row["brand"], "material": row["material"],
                 "product_key": row.get("product_key", ""), "color": row["color"], "sku": row["sku"],
                 "lot_code": row.get("lot_code", ""), "initial_weight_g": float(row["initial_weight_g"]),
                 "remaining_weight_g": float(row["remaining_weight_g"]),
                 "purchase_cost_eur": row.get("purchase_cost_eur"),
                 "purchase_cost_source": row.get("purchase_cost_source", ""), "location": row.get("location", "")}
                for row in inventory["filaments"] if float(row.get("remaining_weight_g") or 0) > 0]
    with connect_database() as connection:
        rows = connection.execute(
            """SELECT id,brand,material,color,sku,initial_weight_g,remaining_weight_g,purchase_cost_eur,location
               FROM radis_stock_filaments WHERE archived_at IS NULL AND remaining_weight_g>0 ORDER BY lower(material),lower(color),received_at DESC"""
        ).fetchall()
    return [{"id": row[0], "brand": row[1], "material": row[2], "color": row[3], "sku": row[4],
             "initial_weight_g": float(row[5]), "remaining_weight_g": float(row[6]),
             "purchase_cost_eur": float(row[7]), "location": row[8]} for row in rows]


@app.post("/api/stock/filaments", status_code=201)
def create_stock_filament(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    brand = stock_text(payload.get("brand"), "marque", 120)
    material = stock_text(payload.get("material"), "matière", 160, True)
    color = stock_text(payload.get("color"), "couleur", 120)
    weight_decimal = stock_require_precision(stock_decimal(payload.get("initial_weight_g"), "poids de la bobine", Decimal("0.1"), Decimal("100000")), "poids de bobine", 2)
    weight = float(weight_decimal)
    cost = float(stock_require_precision(stock_decimal(payload.get("purchase_cost_eur"), "prix d’achat", Decimal("0"), Decimal("1000000")), "prix d’achat", 2))
    location = stock_text(payload.get("location"), "emplacement", 120)
    lot = stock_text(payload.get("lot_code"), "identification de la bobine", 120)
    notes = stock_text(payload.get("notes"), "notes", 2000)
    product_key = stock_text(payload.get("product_key"), "produit catalogue", 120)
    sku = stock_text(payload.get("sku"), "référence", 120)
    alert_enabled = payload.get("low_stock_alert_enabled", False)
    alert_mode = str(payload.get("low_stock_alert_mode") or "spool")
    alert_threshold = float(stock_require_precision(stock_decimal(payload.get("low_stock_alert_threshold_g", 0), "seuil d’alerte", Decimal("0"), Decimal("100000")), "seuil d’alerte", 2))
    if not isinstance(alert_enabled, bool) or alert_mode not in {"spool", "material"}:
        raise HTTPException(status_code=422, detail="Vérifiez les options d’alerte de la bobine.")
    item_id = uuid4().hex
    actor = request.state.user["username"]
    try:
        with LOCK:
            connection = current_connection()
            lot = lot or generate_stock_lot(connection)
            if stock_lot_exists(connection, lot):
                raise HTTPException(status_code=409, detail=f"Le Lot / ID « {lot} » est déjà utilisé. Choisissez-en un autre ou laissez le champ vide pour en générer un.")
            connection.execute(
                """INSERT INTO radis_stock_filaments(id,brand,material,color,product_key,sku,initial_weight_g,remaining_weight_g,purchase_cost_eur,location,lot_code,notes,created_by,
                   low_stock_alert_enabled,low_stock_alert_mode,low_stock_alert_threshold_g)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (item_id, brand, material, color, product_key, sku, weight, weight, cost, location, lot, notes, actor,
                 alert_enabled, alert_mode, alert_threshold),
            )
            connection.execute(
                """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,total_cost_eur,reference,details,actor,item_label)
                   VALUES ('filament',%s,'purchase',%s,'g',%s,%s,'Entrée initiale de bobine',%s,%s)""",
                (item_id, weight, cost, lot, actor, " · ".join(value for value in (brand, material, color, sku or lot) if value)),
            )
            audit_event(actor, "stock_filament_created", item_id, {"brand": brand, "material": material, "location": location, "lot_code": lot})
    except UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Ce Lot / ID de bobine est déjà utilisé.") from exc
    return {"id": item_id, "material": material, "lot_code": lot}


@app.put("/api/stock/filaments/{item_id}")
def update_stock_filament(item_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", item_id):
        raise HTTPException(status_code=404, detail="Bobine introuvable.")
    values = (stock_text(payload.get("brand"), "marque", 120), stock_text(payload.get("material"), "matière", 160, True),
              stock_text(payload.get("color"), "couleur", 120), stock_text(payload.get("product_key"), "produit catalogue", 120),
              stock_text(payload.get("sku"), "référence", 120), float(stock_require_precision(stock_decimal(payload.get("purchase_cost_eur"), "prix d’achat", Decimal("0"), Decimal("1000000")), "prix d’achat", 2)),
              stock_text(payload.get("location"), "emplacement", 120), stock_text(payload.get("lot_code"), "identification de la bobine", 120),
              stock_text(payload.get("notes"), "notes", 2000))
    actor = request.state.user["username"]
    try:
        with LOCK:
            connection = current_connection()
            existing = connection.execute(
                "SELECT initial_weight_g,remaining_weight_g,product_key,low_stock_alert_enabled,low_stock_alert_mode,low_stock_alert_threshold_g FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL FOR UPDATE",
                (item_id,),
            ).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Bobine introuvable.")
            initial = float(stock_require_precision(stock_decimal(payload.get("initial_weight_g", existing[0]), "poids initial", Decimal("0.1"), Decimal("100000")), "poids de bobine", 2))
            remaining = float(stock_require_precision(stock_decimal(payload.get("remaining_weight_g", existing[1]), "poids restant", Decimal("0"), Decimal("100000")), "poids de bobine", 2))
            product_key = stock_text(payload.get("product_key", existing[2]), "produit catalogue", 120)
            alert_enabled = payload.get("low_stock_alert_enabled", bool(existing[3]))
            alert_mode = str(payload.get("low_stock_alert_mode", existing[4]) or "spool")
            alert_threshold = float(stock_require_precision(stock_decimal(payload.get("low_stock_alert_threshold_g", existing[5]), "seuil d’alerte", Decimal("0"), Decimal("100000")), "seuil d’alerte", 2))
            if not isinstance(alert_enabled, bool) or alert_mode not in {"spool", "material"}:
                raise HTTPException(status_code=422, detail="Vérifiez les options d’alerte de la bobine.")
            if remaining > initial:
                raise HTTPException(status_code=422, detail="Le poids restant ne peut pas dépasser le poids initial.")
            lot = values[7] or generate_stock_lot(connection)
            if stock_lot_exists(connection, lot, item_id):
                raise HTTPException(status_code=409, detail=f"Le Lot / ID « {lot} » est déjà utilisé. Choisissez-en un autre ou laissez le champ vide pour en générer un.")
            connection.execute(
                """UPDATE radis_stock_filaments SET brand=%s,material=%s,color=%s,product_key=%s,sku=%s,
                   initial_weight_g=%s,remaining_weight_g=%s,purchase_cost_eur=%s,location=%s,lot_code=%s,notes=%s,
                   low_stock_alert_enabled=%s,low_stock_alert_mode=%s,low_stock_alert_threshold_g=%s,updated_at=now()
                   WHERE id=%s AND archived_at IS NULL""",
                (values[0], values[1], values[2], product_key, values[4], initial, remaining, values[5], values[6], lot, values[8],
                 alert_enabled, alert_mode, alert_threshold, item_id),
            )
            delta = remaining - float(existing[1])
            if delta:
                connection.execute(
                    """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,reference,details,actor,item_label)
                       VALUES ('filament',%s,'adjustment',%s,'g',%s,'Correction depuis les détails de la bobine',%s,%s)""",
                    (item_id, delta, lot, actor, " · ".join(value for value in (values[0], values[1], values[2], values[4]) if value)),
                )
            audit_event(actor, "stock_filament_updated", item_id, {"lot_code": lot, "remaining_delta_g": delta})
    except UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Ce Lot / ID de bobine est déjà utilisé.") from exc
    return {"ok": True, "lot_code": lot}


@app.post("/api/stock/filaments/bulk-delete")
def delete_stock_filaments(payload: dict[str, Any], request: Request) -> dict[str, int]:
    ids = payload.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > MAX_BULK_STOCK_DELETE:
        raise HTTPException(status_code=422, detail=f"Sélectionnez entre 1 et {MAX_BULK_STOCK_DELETE} bobines.")
    if any(not isinstance(item_id, str) or not re.fullmatch(r"[a-f0-9]{32}", item_id) for item_id in ids):
        raise HTTPException(status_code=422, detail="La sélection contient un identifiant de bobine invalide.")
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=422, detail="La sélection contient des identifiants en double.")

    with LOCK:
        connection = current_connection()
        rows = connection.execute(
            "SELECT id FROM radis_stock_filaments WHERE id=ANY(%s::text[]) AND archived_at IS NULL FOR UPDATE",
            (ids,),
        ).fetchall()
        if len(rows) != len(ids):
            raise HTTPException(status_code=404, detail="Une ou plusieurs bobines sélectionnées sont introuvables.")
        history_ids = {
            row[0] for row in connection.execute(
                "SELECT DISTINCT item_id FROM radis_stock_movements WHERE item_type='filament' AND item_id=ANY(%s::text[])",
                (ids,),
            ).fetchall()
        }
        archived_ids = [item_id for item_id in ids if item_id in history_ids]
        removed_ids = [item_id for item_id in ids if item_id not in history_ids]
        if archived_ids:
            connection.execute(
                "UPDATE radis_stock_filaments SET archived_at=now(),updated_at=now() WHERE id=ANY(%s::text[])",
                (archived_ids,),
            )
        if removed_ids:
            connection.execute(
                "DELETE FROM radis_stock_filaments WHERE id=ANY(%s::text[]) AND archived_at IS NULL",
                (removed_ids,),
            )
        actor = request.state.user["username"]
        for item_id in ids:
            audit_event(actor, "stock_filament_deleted", item_id, {"bulk": True})
    return {"deleted": len(ids), "archived": len(archived_ids), "removed": len(removed_ids)}


@app.delete("/api/stock/filaments/{item_id}")
def delete_stock_filament(item_id: str, request: Request) -> dict[str, bool]:
    with LOCK:
        connection = current_connection()
        has_history = connection.execute("SELECT 1 FROM radis_stock_movements WHERE item_type='filament' AND item_id=%s LIMIT 1", (item_id,)).fetchone()
        result = (connection.execute("UPDATE radis_stock_filaments SET archived_at=now(),updated_at=now() WHERE id=%s AND archived_at IS NULL", (item_id,))
                  if has_history else connection.execute("DELETE FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL", (item_id,)))
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="Bobine introuvable.")
        audit_event(request.state.user["username"], "stock_filament_deleted", item_id)
    return {"ok": True}


@app.post("/api/stock/materials", status_code=201)
def create_stock_material(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    name = stock_text(payload.get("name"), "nom du matériel", 160, True)
    category = stock_text(payload.get("category"), "catégorie", 100) or None
    quantity = stock_integer(payload.get("quantity"), "quantité initiale", 0, 1_000_000_000)
    unit = stock_text(payload.get("unit"), "unité", 32) or "pièce"
    minimum = stock_integer(payload.get("minimum_quantity"), "seuil minimum", 0, 1_000_000_000)
    cost = float(stock_require_precision(stock_decimal(payload.get("unit_cost_eur"), "prix unitaire", Decimal("0"), Decimal("1000000")), "prix unitaire", 2))
    location = stock_text(payload.get("location"), "emplacement", 120)
    sku = stock_text(payload.get("sku"), "référence", 120)
    notes = stock_text(payload.get("notes"), "notes", 2000)
    alert_enabled = payload.get("low_stock_alert_enabled", False)
    if not isinstance(alert_enabled, bool):
        raise HTTPException(status_code=422, detail="L’option d’alerte de stock doit être une case à cocher valide.")
    item_id, actor = uuid4().hex, request.state.user["username"]
    with LOCK:
        category = ensure_stock_category(current_connection(), category)
        current_connection().execute(
            """INSERT INTO radis_stock_materials(id,name,category,quantity,unit,minimum_quantity,unit_cost_eur,location,sku,notes,created_by,low_stock_alert_enabled)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (item_id, name, category, quantity, unit, minimum, cost, location, sku, notes, actor, alert_enabled),
        )
        if quantity > 0:
            current_connection().execute(
                """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,total_cost_eur,details,actor,item_label)
                   VALUES ('material',%s,'purchase',%s,%s,%s,'Entrée initiale de matériel',%s,%s)""",
                (item_id, quantity, unit, quantity * cost, actor, name),
            )
        audit_event(actor, "stock_material_created", item_id, {"name": name, "location": location})
    return {"id": item_id, "name": name}


@app.put("/api/stock/materials/{item_id}")
def update_stock_material(item_id: str, payload: dict[str, Any], request: Request) -> dict[str, bool]:
    if not re.fullmatch(r"[a-f0-9]{32}", item_id):
        raise HTTPException(status_code=404, detail="Matériel introuvable.")
    category = stock_text(payload.get("category"), "catégorie", 100) or None
    name = stock_text(payload.get("name"), "nom du matériel", 160, True)
    unit = stock_text(payload.get("unit"), "unité", 32) or "pièce"
    minimum = stock_integer(payload.get("minimum_quantity"), "seuil minimum", 0, 1_000_000_000)
    cost = float(stock_require_precision(stock_decimal(payload.get("unit_cost_eur"), "prix unitaire", Decimal("0"), Decimal("1000000")), "prix unitaire", 2))
    location = stock_text(payload.get("location"), "emplacement", 120)
    sku = stock_text(payload.get("sku"), "référence", 120)
    notes = stock_text(payload.get("notes"), "notes", 2000)
    with LOCK:
        connection = current_connection()
        existing = connection.execute(
            "SELECT quantity,unit,low_stock_alert_enabled FROM radis_stock_materials WHERE id=%s AND archived_at IS NULL FOR UPDATE", (item_id,)
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Matériel introuvable.")
        quantity = stock_number(payload.get("quantity", existing[0]), "quantité", 0, 1_000_000_000)
        alert_enabled = payload.get("low_stock_alert_enabled", bool(existing[2]))
        if not isinstance(alert_enabled, bool):
            raise HTTPException(status_code=422, detail="L’option d’alerte de stock doit être une case à cocher valide.")
        previous_quantity, previous_unit = float(existing[0]), str(existing[1])
        if quantity != previous_quantity and unit != previous_unit:
            raise HTTPException(status_code=422, detail="Enregistrez d’abord le changement d’unité, puis corrigez la quantité séparément pour conserver un historique cohérent.")
        category = ensure_stock_category(connection, category)
        connection.execute(
            """UPDATE radis_stock_materials SET name=%s,category=%s,quantity=%s,unit=%s,minimum_quantity=%s,
               unit_cost_eur=%s,location=%s,sku=%s,notes=%s,low_stock_alert_enabled=%s,updated_at=now() WHERE id=%s AND archived_at IS NULL""",
            (name, category, quantity, unit, minimum, cost, location, sku, notes, alert_enabled, item_id),
        )
        delta = quantity - previous_quantity
        if delta:
            connection.execute(
                """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,details,actor,item_label)
                   VALUES ('material',%s,'adjustment',%s,%s,'Correction depuis les détails du matériel',%s,%s)""",
                (item_id, delta, unit, request.state.user["username"], name),
            )
        audit_event(request.state.user["username"], "stock_material_updated", item_id,
                    {"quantity_delta": delta, "previous_unit": previous_unit, "unit": unit})
    return {"ok": True}


@app.delete("/api/stock/materials/{item_id}")
def delete_stock_material(item_id: str, request: Request) -> dict[str, bool]:
    with LOCK:
        connection = current_connection()
        has_history = connection.execute("SELECT 1 FROM radis_stock_movements WHERE item_type='material' AND item_id=%s LIMIT 1", (item_id,)).fetchone()
        result = (connection.execute("UPDATE radis_stock_materials SET archived_at=now(),updated_at=now() WHERE id=%s AND archived_at IS NULL", (item_id,))
                  if has_history else connection.execute("DELETE FROM radis_stock_materials WHERE id=%s AND archived_at IS NULL", (item_id,)))
        if result.rowcount != 1:
            raise HTTPException(status_code=404, detail="Matériel introuvable.")
        audit_event(request.state.user["username"], "stock_material_deleted", item_id)
    return {"ok": True}


def change_stock(item_type: str, item_id: str, payload: dict[str, Any], actor: str, source_document_id: str = "") -> dict[str, Any]:
    if item_type not in {"filament", "material"}:
        raise HTTPException(status_code=404, detail="Type de stock inconnu.")
    movement_type = str(payload.get("type") or "adjustment")
    if movement_type not in {"purchase", "consume", "adjustment"}:
        raise HTTPException(status_code=422, detail="Type de mouvement non pris en charge.")
    if movement_type == "adjustment":
        delta = stock_decimal(payload.get("adjustment"), "ajustement", Decimal("-1000000000"))
        if delta == 0:
            raise HTTPException(status_code=422, detail="L’ajustement doit être différent de zéro.")
        if item_type == "filament":
            stock_require_precision(delta, "poids de bobine", 2)
        quantity = abs(delta)
    else:
        quantity = stock_decimal(payload.get("quantity"), "quantité", Decimal("0.001"))
        if item_type == "filament":
            stock_require_precision(quantity, "poids de bobine", 2)
        delta = quantity if movement_type == "purchase" else -quantity
    total_cost = stock_decimal(payload.get("total_cost_eur", 0), "coût total")
    stock_require_precision(total_cost, "coût total", 2)
    reference = stock_text(payload.get("reference"), "référence", 120)
    details = stock_text(payload.get("details"), "détails", 500)
    with LOCK:
        connection = current_connection()
        if item_type == "filament":
            row = connection.execute("SELECT remaining_weight_g,brand,material,color,sku FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL FOR UPDATE", (item_id,)).fetchone()
            unit, table, field = "g", "radis_stock_filaments", "remaining_weight_g"
            if movement_type == "purchase":
                raise HTTPException(status_code=422, detail="Créez une ligne par bobine pour suivre séparément son lot, son poids et son prix d’achat.")
        else:
            row = connection.execute("SELECT quantity,unit,name FROM radis_stock_materials WHERE id=%s AND archived_at IS NULL FOR UPDATE", (item_id,)).fetchone()
            unit, table, field = (row[1], "radis_stock_materials", "quantity") if row else ("pièce", "radis_stock_materials", "quantity")
        if not row:
            raise HTTPException(status_code=404, detail="Élément de stock introuvable.")
        current_quantity = Decimal(str(row[0]))
        item_label = row[2] if item_type == "material" else " · ".join(value for value in (row[1], row[2], row[3], row[4]) if value)
        new_quantity = current_quantity + delta
        if new_quantity < 0:
            raise HTTPException(status_code=409, detail="Le stock disponible est insuffisant pour cette sortie.")
        connection.execute(
            pg_sql.SQL("UPDATE {} SET {}=%s,updated_at=now() WHERE id=%s AND archived_at IS NULL").format(
                pg_sql.Identifier(table), pg_sql.Identifier(field)
            ),
            (new_quantity, item_id),
        )
        connection.execute(
            """INSERT INTO radis_stock_movements(item_type,item_id,movement_type,quantity,unit,total_cost_eur,reference,details,actor,source_document_id,item_label)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (item_type, item_id, movement_type, delta, unit, total_cost, reference, details, actor, source_document_id, item_label),
        )
        audit_event(actor, f"stock_{item_type}_{movement_type}", item_id, {"quantity": float(delta), "reference": reference})
    return {"ok": True, "remaining": float(new_quantity), "unit": unit}


@app.post("/api/stock/{item_type}/{item_id}/movement")
def create_stock_movement(item_type: str, item_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", item_id):
        raise HTTPException(status_code=404, detail="Élément de stock introuvable.")
    return change_stock(item_type, item_id, payload, request.state.user["username"])


@app.get("/api/stock/documents")
def stock_documents() -> list[dict[str, Any]]:
    state = read_state(include_documents=True)
    result: list[dict[str, Any]] = []
    for kind, documents in (("quote", state.get("quotes", [])), ("invoice", state.get("invoices", []))):
        for summary in documents:
            if kind == "invoice" and summary.get("status") == "cancelled":
                continue
            full = read_quote_file(summary) if kind == "quote" else read_invoice_file(summary)
            if not full:
                continue
            if kind == "invoice" and full.get("status") == "cancelled":
                continue
            quote = full.get("quote_snapshot", {}) if kind == "invoice" else full
            allocations = stock_document_allocations((quote.get("inputs") or {}).get("materials", []))
            if allocations:
                reference = full.get("number") if kind == "quote" else full.get("invoice_number")
                source_id = f"quote:{full['id']}" if kind == "quote" else f"quote:{full.get('source_quote_id') or full['id']}"
                with connect_database() as connection:
                    consumed = connection.execute("SELECT count(*) FROM radis_stock_movements WHERE source_document_id=%s AND movement_type='consume'", (source_id,)).fetchone()[0] > 0
                result.append({"type": kind, "id": full["id"], "reference": reference, "consumed": consumed})
    return result


@app.post("/api/stock/consume-document")
def consume_stock_for_document(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    kind, document_id = str(payload.get("type") or ""), str(payload.get("id") or "")
    if kind not in {"quote", "invoice"} or not re.fullmatch(r"[a-f0-9]{32}", document_id):
        raise HTTPException(status_code=422, detail="Sélectionnez un devis ou une facture valide.")
    with LOCK:
        # Re-read the authoritative record while holding the same database lock
        # used by invoice status changes. A cancelled invoice must never consume
        # stock, even when a stale client still submits it.
        record = read_persisted_document(kind, document_id)
        if not record:
            raise HTTPException(status_code=404, detail="Document introuvable.")
        if kind == "invoice" and record.get("status") == "cancelled":
            raise HTTPException(status_code=409, detail="Une facture annulée ne peut pas déduire le stock.")
        document = read_quote_file(record) if kind == "quote" else read_invoice_file(record)
        if not document:
            raise HTTPException(status_code=404, detail="Document introuvable.")
        if kind == "invoice" and document.get("status") == "cancelled":
            raise HTTPException(status_code=409, detail="Une facture annulée ne peut pas déduire le stock.")
        quote = document if kind == "quote" else document.get("quote_snapshot", {})
        lines = quote.get("inputs", {}).get("materials", []) if isinstance(quote, dict) else []
        allocations = stock_document_allocations(lines)
        if not allocations:
            raise HTTPException(status_code=409, detail="Ce document ne réserve aucune bobine du stock.")
        reference = str(document.get("number") if kind == "quote" else document.get("invoice_number"))
        source_quote_id = document_id if kind == "quote" else str(document.get("source_quote_id") or "")
        source_document_id = f"quote:{source_quote_id}" if re.fullmatch(r"[a-f0-9]{32}", source_quote_id) else f"{kind}:{document_id}"
        if current_connection().execute("SELECT 1 FROM radis_stock_movements WHERE source_document_id=%s AND movement_type='consume' LIMIT 1", (source_document_id,)).fetchone():
            raise HTTPException(status_code=409, detail="La consommation de ce document a déjà été enregistrée.")
        for item_id, grams in allocations.items():
            change_stock("filament", item_id, {"type": "consume", "quantity": grams, "reference": reference, "details": f"Consommation liée au document {reference}"}, request.state.user["username"], source_document_id)
    return {"ok": True, "reference": reference, "consumed_lots": len(allocations)}


@app.get("/api/stock/filaments/{item_id}/label.pdf")
def filament_label_pdf(item_id: str, request: Request, format: str = "qr") -> Response:
    if not re.fullmatch(r"[a-f0-9]{32}", item_id) or format not in {"qr", "description"}:
        raise HTTPException(status_code=404, detail="Étiquette introuvable.")
    with connect_database() as connection:
        row = connection.execute("SELECT id,brand,material,color,sku,remaining_weight_g,location,lot_code FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL", (item_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bobine introuvable.")
    settings = read_state(include_documents=False).get("app_settings", {})
    output = BytesIO()
    if format == "qr":
        public_base = str(settings.get("public_base_url") or "").strip().rstrip("/")
        if not public_base:
            raise HTTPException(status_code=409, detail="Configurez d’abord le domaine HTTPS public dans Identité du site pour créer une étiquette QR utilisable.")
        side = float(settings.get("stock_qr_label_mm", 24)) * mm
        pdf = pdfcanvas.Canvas(output, pagesize=(side, side))
        qr = QrCodeWidget(f"{public_base}/stock?filament={item_id}")
        x1, y1, x2, y2 = qr.getBounds(); width, height = x2-x1, y2-y1
        drawing = Drawing(side-4*mm, side-4*mm, transform=[(side-4*mm)/width,0,0,(side-4*mm)/height,0,0]);drawing.add(qr)
        renderPDF.draw(drawing, pdf, 2*mm, 2*mm)
        pdf.setStrokeColor(colors.HexColor("#33485d"));pdf.roundRect(1*mm,1*mm,side-2*mm,side-2*mm,side/2,stroke=1,fill=0)
        pdf.showPage();pdf.save()
    else:
        width = float(settings.get("stock_label_width_mm",54))*mm;height=float(settings.get("stock_label_height_mm",17))*mm
        label_image, _ = direct_filament_label_image(row, settings, "description")
        pdf=pdfcanvas.Canvas(output,pagesize=(width,height))
        pdf.drawImage(ImageReader(label_image),0,0,width=width,height=height,mask="auto")
        pdf.showPage();pdf.save()
    output.seek(0)
    return Response(output.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="bobine-{item_id[:8]}-{format}.pdf"'})


def stock_label_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_name = "VeraBd.ttf" if bold else "Vera.ttf"
    font_path = Path(reportlab.__file__).parent / "fonts" / font_name
    try:
        return ImageFont.truetype(str(font_path), size=size)
    except OSError:
        return ImageFont.load_default(size=size)


def stock_label_favicon(settings: dict[str, Any], size: int = 32) -> Image.Image:
    image: Image.Image | None = None
    if settings.get("favicon_url") == "/uploads/favicon.png":
        favicon_path = UPLOAD_DIR / "favicon.png"
        if not favicon_path.is_symlink() and favicon_path.is_file():
            try:
                with Image.open(favicon_path) as source:
                    source.load()
                    image = source.convert("RGBA")
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                image = None
    if image is None:
        image = Image.new("RGBA", (64, 64), (255, 255, 255, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((1, 1, 63, 63), radius=16, fill="#14283f")
        draw.polygon(((18, 47), (18, 17), (25, 17), (45, 36), (45, 17), (52, 17),
                      (52, 47), (45, 47), (25, 28), (25, 47)), fill="#b8e0dd")
    image.thumbnail((size, size), Image.Resampling.LANCZOS)
    background = Image.new("RGBA", image.size, (255, 255, 255, 255))
    background.alpha_composite(image)
    grayscale = ImageOps.autocontrast(background.convert("RGB").convert("L"))
    monochrome = grayscale.point(lambda value: 255 if value >= 130 else 0)
    return monochrome.resize((size, size), Image.Resampling.LANCZOS).convert("RGB")


def stock_label_fit_text(draw: ImageDraw.ImageDraw, text: str, max_width: int,
                         max_size: int, min_size: int, bold: bool = False) -> tuple[str, ImageFont.FreeTypeFont | ImageFont.ImageFont]:
    text = unicodedata.normalize("NFC", str(text or "")).strip()
    for size in range(max_size, min_size - 1, -1):
        font = stock_label_font(size, bold)
        if draw.textlength(text, font=font) <= max_width:
            return text, font
    font = stock_label_font(min_size, bold)
    suffix = "…"
    while text and draw.textlength(text + suffix, font=font) > max_width:
        text = text[:-1]
    return (text.rstrip() + suffix if text else suffix), font


def draw_stock_label_code128(draw: ImageDraw.ImageDraw, spool_id: str,
                             image_width: int, y: int, height: int) -> None:
    """Render the UUID as a compact Code 128 barcode for keyboard-wedge scanners."""
    barcode_value = "R" + str(int(spool_id.replace("-", ""), 16))
    barcode = Code128(barcode_value, barWidth=1, barHeight=1, quiet=False)
    barcode.validate()
    barcode.encode()
    barcode.decompose()
    pattern = barcode.decomposed
    units = sum(ord(char) - (ord("a") - 1 if char.islower() else ord("A") - 1) for char in pattern)
    if not units:
        return
    quiet_zone_modules = 10
    edge_safety_px = 2
    module_px = (image_width - 2 * edge_safety_px) / (units + 2 * quiet_zone_modules)
    pattern_width = units * module_px
    cursor = edge_safety_px + quiet_zone_modules * module_px
    for char in pattern:
        char_width = ord(char) - (ord("a") - 1 if char.islower() else ord("A") - 1)
        next_cursor = cursor + char_width * module_px
        if char.isupper():
            left = max(0, int(round(cursor)))
            right = min(image_width - 1, int(round(next_cursor)) - 1)
            if right >= left:
                draw.rectangle((left, y, right, y + height - 1), fill="black")
        cursor = next_cursor


def direct_filament_label_image(row: tuple[Any, ...], settings: dict[str, Any], label_format: str) -> tuple[Image.Image, str]:
    """Build a raster label at the Brother QL media's printable dot dimensions."""
    if label_format == "qr":
        public_base = str(settings.get("public_base_url") or "").strip().rstrip("/")
        if not public_base:
            raise HTTPException(status_code=409, detail="Configurez d’abord le domaine HTTPS public pour créer une étiquette QR utilisable.")
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
        qr.add_data(f"{public_base}/stock?filament={row[0]}")
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        image = image.resize((236, 236), Image.Resampling.NEAREST)
        return image, "d24"

    width, height = 566, 165
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    image.paste(stock_label_favicon(settings, size=40), (6, 5))
    title_parts = [str(value).strip() for value in (row[1], row[2], row[3]) if str(value or "").strip()]
    title = " · ".join(title_parts) or "Filament"
    lot = str(row[7] or str(row[0])[:8])
    remaining = f"{float(row[5]):.2f}".rstrip("0").rstrip(".")
    sku = str(row[4] or "-").strip()
    location = str(row[6] or "Sans emplacement").strip()
    english = settings.get("language") == "en"
    lot_line = f"Lot {lot} | {remaining} g remaining" if english else f"Lot {lot} | {remaining} g restants"
    detail_line = f"SKU {sku} | Location {location}" if english else f"Réf. {sku} | Emplacement {location}"
    for text, y, max_size, min_size, bold in (
        (title, 8, 19, 12, True),
        (lot_line, 37, 17, 11, False),
        (detail_line, 66, 16, 10, False),
    ):
        fitted, font = stock_label_fit_text(draw, text, width - 62, max_size, min_size, bold)
        draw.text((54, y), fitted, font=font, fill="black")
    draw_stock_label_code128(draw, str(row[0]), width, 89, 70)
    return image, "17x54"


def printer_bridge_token() -> str:
    token_file = Path(os.environ.get("BROTHER_PRINT_TOKEN_FILE", str(DATA_DIR / ".brother-print-token")))
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if token_file.is_symlink():
        raise RuntimeError("Le fichier d’accès au service d’impression n’est pas sûr.")
    try:
        token = token_file.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        token = secrets.token_urlsafe(48)
        try:
            descriptor = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            token = token_file.read_text(encoding="ascii").strip()
        else:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="ascii") as handle:
                handle.write(token)
    if len(token) < 32:
        raise RuntimeError("Le fichier d’accès au service d’impression est invalide.")
    return token


def configured_printer_ips(settings: dict[str, Any]) -> list[str]:
    addresses = []
    for kind in ("round", "description"):
        value = str(settings.get(f"stock_{kind}_printer_ip") or "").strip()
        if not settings.get(f"stock_{kind}_printer_enabled") or not value:
            continue
        try:
            address = ipaddress.ip_address(value)
        except ValueError as exc:
            raise RuntimeError("Une adresse d’imprimante configurée est invalide.") from exc
        private_networks = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"))
        if address.version != 4 or not any(address in network for network in private_networks):
            raise RuntimeError("Une imprimante configurée doit utiliser une adresse IPv4 privée.")
        addresses.append(str(address))
    return sorted(set(addresses))


def write_printer_allowlist(printer_ips: list[str]) -> None:
    """Publish the current print targets to the read-only bridge policy volume."""
    private_networks = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"))
    allowed = set()
    for value in printer_ips:
        try:
            address = ipaddress.ip_address(str(value).strip())
        except ValueError as exc:
            raise RuntimeError("L’adresse d’une imprimante Brother est invalide.") from exc
        if address.version != 4 or not any(address in network for network in private_networks):
            raise RuntimeError("Les imprimantes Brother doivent utiliser des adresses IPv4 privées.")
        allowed.add(str(address))
    if len(allowed) > 4:
        raise RuntimeError("La liste des imprimantes Brother autorisées est invalide.")

    allowlist_file = Path(os.environ.get("BROTHER_PRINT_ALLOWED_IPS_FILE", str(DATA_DIR / ".brother-print-allowed-ips.json")))
    allowlist_file.parent.mkdir(parents=True, exist_ok=True)
    if allowlist_file.is_symlink():
        raise RuntimeError("Le fichier de politique du service d’impression n’est pas sûr.")
    temporary = allowlist_file.with_name(f".{allowlist_file.name}.{uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(sorted(allowed), handle)
        os.replace(temporary, allowlist_file)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Fichier temporaire de politique d’impression non supprimé")


def direct_test_label_image(label_format: str, settings: dict[str, Any] | None = None) -> tuple[Image.Image, str]:
    """Build a clearly marked, fictitious test label for the selected media."""
    if label_format == "qr":
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=4)
        qr.add_data("RADIS-3D-TEST-PRINT")
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        return image.resize((236, 236), Image.Resampling.NEAREST), "d24"
    if label_format == "description":
        sample = ("ffffffffffffffffffffffffffffffff", "RADIS", "PLA", "TEST", "TEST-001",
                  750, "Étagère A", "TEST")
        return direct_filament_label_image(sample, settings or {}, "description")
    raise HTTPException(status_code=422, detail="Choisissez une imprimante QR ronde ou descriptive.")


def send_direct_label_to_printer(image: Image.Image, media: str, printer_ip: str, model: str,
                                 allowed_printer_ips: list[str]) -> None:
    image_buffer = BytesIO()
    image.save(image_buffer, format="PNG", optimize=True)
    request_payload = json.dumps({
        "printer_ip": printer_ip,
        "model": model,
        "media": media,
        "image_base64": base64.b64encode(image_buffer.getvalue()).decode("ascii"),
    }).encode("utf-8")
    try:
        write_printer_allowlist(allowed_printer_ips)
        try:
            normalized_printer_ip = str(ipaddress.ip_address(printer_ip))
        except ValueError as exc:
            raise RuntimeError("L’adresse de l’imprimante demandée est invalide.") from exc
        if normalized_printer_ip not in set(allowed_printer_ips):
            raise RuntimeError("L’imprimante demandée n’est pas dans la liste autorisée.")
        token = printer_bridge_token()
        bridge_request = urllib.request.Request(
            "http://radis-brother-print:8090/print",
            data=request_payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
            method="POST",
        )
        with urllib.request.urlopen(bridge_request, timeout=12) as bridge_response:
            bridge_result = json.loads(bridge_response.read(4096).decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            details = json.loads(error.read(4096).decode("utf-8"))
            message = str(details.get("detail") or "Le service d’impression a refusé la demande.")
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = "Le service d’impression a refusé la demande."
        raise HTTPException(status_code=502, detail=message) from error
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, json.JSONDecodeError, UnicodeDecodeError) as error:
        LOGGER.warning("Transmission d’une étiquette Brother impossible (%s).", type(error).__name__)
        raise HTTPException(status_code=503, detail="Service d’impression indisponible. Vérifiez que le service Brother est démarré dans Docker.") from error
    if not bridge_result.get("ok"):
        raise HTTPException(status_code=502, detail="L’imprimante n’a pas accepté l’étiquette.")


def process_stock_label_print(item_ids: list[str], label_format: str, job_id: str = "") -> dict[str, Any]:
    """Send a stock-label batch sequentially and expose accepted-label progress."""
    total = len(item_ids)
    settings = read_state(include_documents=False).get("app_settings", {})
    label_kind = "round" if label_format == "qr" else "description"
    enabled_key = f"stock_{label_kind}_printer_enabled"
    ip_key = f"stock_{label_kind}_printer_ip"
    if not settings.get(enabled_key) or not settings.get(ip_key):
        destination = "l’imprimante QR" if label_format == "qr" else "l’imprimante descriptive"
        return {"status": "failed", "accepted": 0, "total": total, "remaining": total,
                "error": f"Configurez et activez {destination} dans Paramètres."}
    if label_format == "qr" and not str(settings.get("public_base_url") or "").strip():
        return {"status": "failed", "accepted": 0, "total": total, "remaining": total,
                "error": "Configurez d’abord le domaine HTTPS public pour créer une étiquette QR utilisable."}

    with connect_database() as connection:
        rows = connection.execute(
            "SELECT id,brand,material,color,sku,remaining_weight_g,location,lot_code "
            "FROM radis_stock_filaments WHERE id=ANY(%s::text[]) AND archived_at IS NULL",
            (item_ids,),
        ).fetchall()
    rows_by_id = {str(row[0]): row for row in rows}
    missing = [item_id for item_id in item_ids if item_id not in rows_by_id]
    if missing:
        return {"status": "failed", "accepted": 0, "total": total, "remaining": total,
                "error": "Une ou plusieurs bobines sélectionnées sont introuvables."}

    update_job_progress(job_id, "printing", 0, total)
    accepted = 0
    model_key = f"stock_{label_kind}_printer_model"
    for item_id in item_ids:
        try:
            image, media = direct_filament_label_image(rows_by_id[item_id], settings, label_format)
            send_direct_label_to_printer(image, media, settings[ip_key], settings.get(model_key, "QL-820NWB"),
                                         configured_printer_ips(settings))
        except HTTPException as exc:
            uncertain = exc.status_code == 503
            status = "uncertain" if uncertain else ("partial" if accepted else "failed")
            return {"status": status, "accepted": accepted, "total": total,
                    "remaining": total - accepted, "uncertain": uncertain, "error": exc.detail}
        except Exception:
            LOGGER.exception("Impression groupée interrompue pour une bobine")
            return {"status": "partial" if accepted else "failed", "accepted": accepted,
                    "total": total, "remaining": total - accepted,
                    "error": "Erreur inattendue pendant l’impression; vérifiez l’imprimante avant de relancer."}
        accepted += 1
        update_job_progress(job_id, "printing", accepted, total)

    return {"status": "finished", "accepted": accepted, "total": total, "remaining": 0}


@app.post("/api/stock/filaments/{item_id}/print-label")
def print_filament_label(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", item_id):
        raise HTTPException(status_code=404, detail="Bobine introuvable.")
    label_format = str(payload.get("format") or "")
    if label_format not in {"qr", "description"}:
        raise HTTPException(status_code=422, detail="Choisissez une étiquette QR ou descriptive.")
    settings = read_state(include_documents=False).get("app_settings", {})
    label_kind = "round" if label_format == "qr" else "description"
    enabled_key = f"stock_{label_kind}_printer_enabled"
    ip_key = f"stock_{label_kind}_printer_ip"
    model_key = f"stock_{label_kind}_printer_model"
    if not settings.get(enabled_key) or not settings.get(ip_key):
        destination = "l’imprimante QR" if label_format == "qr" else "l’imprimante descriptive"
        raise HTTPException(status_code=409, detail=f"Configurez et activez {destination} dans Paramètres.")
    with connect_database() as connection:
        row = connection.execute("SELECT id,brand,material,color,sku,remaining_weight_g,location,lot_code FROM radis_stock_filaments WHERE id=%s AND archived_at IS NULL", (item_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Bobine introuvable.")
    image, media = direct_filament_label_image(row, settings, label_format)
    send_direct_label_to_printer(image, media, settings[ip_key], settings.get(model_key, "QL-820NWB"),
                                 configured_printer_ips(settings))
    return {"ok": True, "status": "sent", "message": "Instructions envoyées. L’imprimante ne fournit pas de confirmation d’impression.", "format": label_format}


@app.post("/api/stock/filaments/print-queue", status_code=202)
def queue_stock_label_print(payload: dict[str, Any], request: Request) -> dict[str, Any]:
    item_ids = payload.get("ids")
    label_format = str(payload.get("format") or "")
    request_id = str(payload.get("request_id") or "")
    if label_format not in {"qr", "description"}:
        raise HTTPException(status_code=422, detail="Choisissez une étiquette QR ou descriptive.")
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise HTTPException(status_code=422, detail="Identifiant de file d’impression invalide.")
    if not isinstance(item_ids, list) or not item_ids or len(item_ids) > MAX_BULK_LABEL_PRINT:
        raise HTTPException(status_code=422, detail=f"Sélectionnez entre 1 et {MAX_BULK_LABEL_PRINT} bobines pour l’impression.")
    if any(not isinstance(item_id, str) or not re.fullmatch(r"[a-f0-9]{32}", item_id) for item_id in item_ids):
        raise HTTPException(status_code=422, detail="La sélection contient un identifiant de bobine invalide.")
    if len(set(item_ids)) != len(item_ids):
        raise HTTPException(status_code=422, detail="La sélection contient des identifiants en double.")

    username = str(request.state.user.get("username") or "").strip().casefold()
    if not username:
        raise HTTPException(status_code=401, detail="Connexion requise.")
    scope_key = hashlib.sha256(f"stock-label-print|{username}".encode("utf-8")).hexdigest()
    request_fingerprint = hashlib.sha256(json.dumps(
        {"ids": item_ids, "format": label_format}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()

    # Look up the durable key before revalidating stock or printer settings. A
    # lost HTTP response must resume the original batch even if settings changed
    # or the selected stock was edited after the worker started.
    try:
        existing_job = find_idempotent_background_job(
            "stock-label-print", scope_key, request_id, request_fingerprint,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except Exception as exc:
        LOGGER.exception("Lecture de l’idempotence de la file d’impression impossible")
        raise HTTPException(status_code=503, detail="La file Redis est indisponible; réessayez avec le même identifiant de requête.") from exc
    if existing_job:
        return {"status": "queued", "job_id": existing_job.id, "total": len(item_ids),
                "format": label_format, "reused": True}

    settings = read_state(include_documents=False).get("app_settings", {})
    label_kind = "round" if label_format == "qr" else "description"
    if not settings.get(f"stock_{label_kind}_printer_enabled") or not settings.get(f"stock_{label_kind}_printer_ip"):
        destination = "l’imprimante QR" if label_format == "qr" else "l’imprimante descriptive"
        raise HTTPException(status_code=409, detail=f"Configurez et activez {destination} dans Paramètres.")
    if label_format == "qr" and not str(settings.get("public_base_url") or "").strip():
        raise HTTPException(status_code=409, detail="Configurez d’abord le domaine HTTPS public pour créer une étiquette QR utilisable.")

    with connect_database() as connection:
        rows = connection.execute(
            "SELECT id FROM radis_stock_filaments WHERE id=ANY(%s::text[]) AND archived_at IS NULL",
            (item_ids,),
        ).fetchall()
    if len(rows) != len(item_ids):
        raise HTTPException(status_code=404, detail="Une ou plusieurs bobines sélectionnées sont introuvables.")

    try:
        job, already_active = enqueue_idempotent_background_task(
            "app.tasks.print_stock_labels_task", "stock-label-print", 3600,
            scope_key=scope_key, request_id=request_id, fingerprint=request_fingerprint,
            task_args=(item_ids, label_format),
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IdempotencyExpired as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except IdempotencyPending as exc:
        raise HTTPException(status_code=503, detail="La mise en file est en cours; réessayez avec le même identifiant.") from exc
    except Exception as exc:
        LOGGER.exception("Mise en file de l’impression d’étiquettes impossible")
        raise HTTPException(status_code=503, detail="La file du worker est indisponible; réessayez avec le même identifiant de requête.") from exc
    return {"status": "queued", "job_id": job.id, "total": len(item_ids), "format": label_format,
            "reused": bool(already_active)}


@app.get("/api/stock/print-jobs/{job_id}")
def get_stock_label_print_job(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(status_code=404, detail="Tâche introuvable.")
    try:
        job = background_job_status(job_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="La file Redis est indisponible.") from exc
    if not job or job.get("task_kind") != "stock-label-print":
        raise HTTPException(status_code=404, detail="Tâche d’impression introuvable ou expirée.")
    return job


@app.post("/api/settings/test-print")
def test_label_printer(payload: dict[str, Any]) -> dict[str, Any]:
    label_format = str(payload.get("format") or "")
    if label_format not in {"qr", "description"}:
        raise HTTPException(status_code=422, detail="Choisissez une imprimante QR ronde ou descriptive.")
    settings = read_state(include_documents=False).get("app_settings", {})
    printer_ip = str(payload.get("printer_ip") or "").strip()
    if len(printer_ip) > 45 or "\n" in printer_ip or "\r" in printer_ip:
        raise HTTPException(status_code=422, detail="L’adresse IP de l’imprimante Brother est invalide.")
    try:
        parsed_printer_ip = ipaddress.ip_address(printer_ip)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Saisissez une adresse IPv4 privée pour l’imprimante Brother.") from exc
    private_networks = (ipaddress.ip_network("10.0.0.0/8"), ipaddress.ip_network("172.16.0.0/12"), ipaddress.ip_network("192.168.0.0/16"))
    if parsed_printer_ip.version != 4 or not any(parsed_printer_ip in network for network in private_networks):
        raise HTTPException(status_code=422, detail="L’imprimante doit utiliser une adresse IPv4 privée du réseau local.")
    model = str(payload.get("model") or "").strip()
    if model not in {"QL-810W", "QL-820NWB"}:
        raise HTTPException(status_code=422, detail="Choisissez un modèle Brother QL-810W ou QL-820NWB.")
    image, media = direct_test_label_image(label_format, settings)
    configured_ips = configured_printer_ips(settings)
    try:
        send_direct_label_to_printer(
            image, media, str(parsed_printer_ip), model,
            sorted(set(configured_ips + [str(parsed_printer_ip)])),
        )
    finally:
        try:
            write_printer_allowlist(configured_ips)
        except (OSError, RuntimeError):
            LOGGER.exception("Impossible de rétablir les IP Brother enregistrées après l’étiquette test")
    return {"ok": True, "status": "sent", "format": label_format,
            "message": "Étiquette test envoyée. Vérifiez sa sortie sur l’imprimante."}


@app.get("/api/budget")
def get_budget(invoice_page: int = 1, invoice_search: str = "", invoice_status: str = "",
               purchase_page: int = 1, purchase_search: str = "",
               period_start: str = "", period_end: str = "") -> dict[str, Any]:
    state = read_state(include_documents=False)
    app_settings = state.get("app_settings", {})
    timezone_name = str(app_settings.get("time_zone") or "Europe/Brussels")
    timezone = app_timezone(app_settings)
    language = app_settings.get("language", "fr")
    stock_source = "tigersystem" if app_settings.get("stock_source") == "tigersystem" else "local"
    stock_summary = None
    stock_summary_error = ""
    stock_summary_status = "pending" if stock_source == "tigersystem" else "ready"
    today = datetime.now(timezone).date()
    if not period_start:
        period_start = f"{today.year:04d}-01"
    if not period_end:
        period_end = f"{today.year:04d}-12"
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period_start) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period_end):
        raise HTTPException(status_code=422, detail="La période doit être au format AAAA-MM.")
    start_year, start_month = (int(part) for part in period_start.split("-"))
    end_year, end_month = (int(part) for part in period_end.split("-"))
    start_date, end_date = date(start_year, start_month, 1), date(end_year, end_month, 1)
    month_count = (end_year - start_year) * 12 + end_month - start_month + 1
    if month_count < 1 or month_count > 120:
        raise HTTPException(status_code=422, detail="Choisissez une période comprise entre 1 et 120 mois.")
    if end_month == 12:
        end_exclusive_date = date(end_year + 1, 1, 1)
    else:
        end_exclusive_date = date(end_year, end_month + 1, 1)
    start_at = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone)
    end_at = datetime.combine(end_exclusive_date, datetime.min.time(), tzinfo=timezone)
    invoice_search = invoice_search.strip()[:160]
    purchase_search = purchase_search.strip()[:160]
    invoice_status = invoice_status if invoice_status in {"", "unpaid", "overdue", "paid", "cancelled"} else ""
    page_size = 25
    search_like = f"%{invoice_search}%"
    purchase_like = f"%{purchase_search}%"
    invoice_date_expr = pg_sql.SQL("CASE WHEN payload->>'invoice_date' ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN (payload->>'invoice_date')::date END")
    due_date_expr = pg_sql.SQL("CASE WHEN payload->>'due_date' ~ '^\\d{4}-\\d{2}-\\d{2}$' THEN (payload->>'due_date')::date END")
    invoice_where = pg_sql.SQL(
        "WHERE {} >= %s AND {} < %s AND (%s='' OR invoice_number ILIKE %s OR client_name ILIKE %s OR status ILIKE %s)"
    ).format(invoice_date_expr, invoice_date_expr)
    invoice_params: list[Any] = [start_date, end_exclusive_date, invoice_search, search_like, search_like, search_like]
    if invoice_status == "overdue":
        invoice_where += pg_sql.SQL(" AND status='unpaid' AND {} < (now() AT TIME ZONE %s)::date").format(due_date_expr)
        invoice_params.append(timezone_name)
    elif invoice_status == "unpaid":
        invoice_where += pg_sql.SQL(" AND status='unpaid' AND ({} IS NULL OR {} >= (now() AT TIME ZONE %s)::date)").format(due_date_expr, due_date_expr)
        invoice_params.append(timezone_name)
    elif invoice_status:
        invoice_where += pg_sql.SQL(" AND status=%s")
        invoice_params.append(invoice_status)
    purchase_where = pg_sql.SQL("WHERE movement_type='purchase' AND occurred_at >= %s AND occurred_at < %s AND (%s='' OR item_label ILIKE %s OR details ILIKE %s OR reference ILIKE %s OR actor ILIKE %s)")
    purchase_params = [start_at, end_at, purchase_search, purchase_like, purchase_like, purchase_like, purchase_like]

    number_pattern = r"^-?[0-9]+(\.[0-9]+)?$"
    numeric_pattern = pg_sql.Literal(number_pattern)
    calc_expr = pg_sql.SQL("payload->'calculation'")
    inputs_expr = pg_sql.SQL("COALESCE(payload->'quote_snapshot'->'inputs', payload->'inputs', '{}'::jsonb)")
    quantity_text = inputs_expr + pg_sql.SQL("->>'quantity'")
    vat_text = inputs_expr + pg_sql.SQL("->>'vat_rate'")
    quantity_expr = pg_sql.SQL("GREATEST(1::numeric, CASE WHEN ({}) ~ {} THEN ({})::numeric ELSE 1::numeric END)").format(quantity_text, numeric_pattern, quantity_text)
    vat_rate_expr = pg_sql.SQL("GREATEST(0::numeric, CASE WHEN ({}) ~ {} THEN ({})::numeric ELSE 0::numeric END)").format(vat_text, numeric_pattern, vat_text)
    gross_total_text = calc_expr + pg_sql.SQL("->>'sale_ttc_total'")
    gross_each_text = calc_expr + pg_sql.SQL("->>'sale_ttc_each'")
    ht_total_text = calc_expr + pg_sql.SQL("->>'sale_ht_total'")
    ht_each_text = calc_expr + pg_sql.SQL("->>'sale_ht_each'")
    vat_total_text = calc_expr + pg_sql.SQL("->>'sale_vat_total'")
    gross_expr = pg_sql.SQL("COALESCE(CASE WHEN ({}) ~ {} THEN ({})::numeric END, CASE WHEN ({}) ~ {} THEN ({})::numeric * ({}) END, 0::numeric)").format(
        gross_total_text, numeric_pattern, gross_total_text, gross_each_text, numeric_pattern, gross_each_text, quantity_expr
    )
    ht_total_expr = pg_sql.SQL("CASE WHEN ({}) ~ {} THEN ({})::numeric END").format(ht_total_text, numeric_pattern, ht_total_text)
    ht_each_expr = pg_sql.SQL("CASE WHEN ({}) ~ {} THEN ({})::numeric END").format(ht_each_text, numeric_pattern, ht_each_text)
    vat_total_expr = pg_sql.SQL("CASE WHEN ({}) ~ {} THEN GREATEST(({})::numeric, 0::numeric) END").format(vat_total_text, numeric_pattern, vat_total_text)
    invoice_values_cte = pg_sql.SQL("""
        WITH invoice_base AS (
          SELECT {invoice_date_expr} AS invoice_date,
                 COALESCE(NULLIF(payload->>'currency',''),'EUR') AS currency,
                 COALESCE(NULLIF(status,''),'unpaid') AS status,
                 {gross_expr} AS gross,
                 {ht_total_expr} AS ht_total,
                 {ht_each_expr} AS ht_each,
                 {vat_total_expr} AS vat_total,
                 {quantity_expr} AS quantity,
                 {vat_rate_expr} AS vat_rate
          FROM radis_invoices
          WHERE {invoice_date_expr} >= %s AND {invoice_date_expr} < %s
        ), invoice_net AS (
          SELECT *, COALESCE(ht_total,
                    CASE WHEN gross > 0 AND vat_rate >= 0 THEN gross / (1 + vat_rate) END,
                    ht_each * quantity, gross) AS amount_ht
          FROM invoice_base
        ), invoice_values AS (
          SELECT *,
                 ROUND(amount_ht, CASE WHEN upper(currency)='JPY' THEN 0 ELSE 2 END) AS amount_ht_rounded,
                 ROUND(COALESCE(vat_total, GREATEST(gross - amount_ht, 0)),
                       CASE WHEN upper(currency)='JPY' THEN 0 ELSE 2 END) AS vat_amount_rounded
          FROM invoice_net
        )
    """).format(
        invoice_date_expr=invoice_date_expr,
        gross_expr=gross_expr,
        ht_total_expr=ht_total_expr,
        ht_each_expr=ht_each_expr,
        vat_total_expr=vat_total_expr,
        quantity_expr=quantity_expr,
        vat_rate_expr=vat_rate_expr,
    )
    with connect_database() as connection:
        expense_total = connection.execute(
            "SELECT COALESCE(SUM(total_cost_eur),0) FROM radis_stock_movements WHERE movement_type='purchase' AND occurred_at >= %s AND occurred_at < %s",
            (start_at, end_at),
        ).fetchone()[0]
        invoice_total_rows = connection.execute(
            invoice_values_cte + pg_sql.SQL("""SELECT currency,
                SUM(CASE WHEN status='paid' THEN amount_ht_rounded ELSE 0 END),
                SUM(CASE WHEN status IN ('unpaid','overdue') THEN amount_ht_rounded ELSE 0 END),
                SUM(CASE WHEN status='cancelled' THEN amount_ht_rounded ELSE 0 END),
                SUM(CASE WHEN status IN ('paid','unpaid','overdue') THEN vat_amount_rounded ELSE 0 END)
                FROM invoice_values GROUP BY currency ORDER BY currency"""),
            (start_date, end_exclusive_date),
        ).fetchall()
        invoice_totals = {row[0]: {"paid": float(row[1] or 0), "pending": float(row[2] or 0), "cancelled": float(row[3] or 0), "vat": float(row[4] or 0)} for row in invoice_total_rows}
        invoice_trends = connection.execute(
            invoice_values_cte + pg_sql.SQL("""SELECT to_char(invoice_date, 'YYYY-MM'), currency,
                SUM(CASE WHEN status='paid' THEN amount_ht_rounded ELSE 0 END),
                SUM(CASE WHEN status IN ('unpaid','overdue') THEN amount_ht_rounded ELSE 0 END)
                FROM invoice_values GROUP BY 1,2 ORDER BY 1,2"""),
            (start_date, end_exclusive_date),
        ).fetchall()
        months = []
        cursor_month = start_date
        for _ in range(month_count):
            months.append(cursor_month.strftime("%Y-%m"))
            year = cursor_month.year + (cursor_month.month // 12)
            month = cursor_month.month % 12 + 1
            cursor_month = date(year, month, 1)
        expense_trends = connection.execute(
            """SELECT to_char(date_trunc('month', occurred_at AT TIME ZONE %s), 'YYYY-MM'), COALESCE(SUM(total_cost_eur),0)
               FROM radis_stock_movements
               WHERE movement_type='purchase' AND occurred_at >= %s AND occurred_at < %s
               GROUP BY 1 ORDER BY 1""", (timezone_name, start_at, end_at)
        ).fetchall()
        invoice_count = connection.execute(
            pg_sql.SQL("SELECT count(*) FROM radis_invoices {}").format(invoice_where), invoice_params
        ).fetchone()[0]
        invoice_pages = max(1, math.ceil(int(invoice_count) / page_size))
        invoice_page = min(max(1, invoice_page), invoice_pages)
        invoice_rows = connection.execute(
            pg_sql.SQL("SELECT invoice_number,client_name,status,payload FROM radis_invoices {} ORDER BY position ASC LIMIT %s OFFSET %s").format(invoice_where),
            invoice_params + [page_size, (invoice_page - 1) * page_size],
        ).fetchall()
        purchase_count = connection.execute(
            pg_sql.SQL("SELECT count(*) FROM radis_stock_movements {}").format(purchase_where), purchase_params
        ).fetchone()[0]
        purchase_pages = max(1, math.ceil(int(purchase_count) / page_size))
        purchase_page = min(max(1, purchase_page), purchase_pages)
        purchase_rows = connection.execute(
            pg_sql.SQL("SELECT item_type,item_id,quantity,unit,total_cost_eur,reference,details,actor,occurred_at,item_label FROM radis_stock_movements {} ORDER BY occurred_at DESC,id DESC LIMIT %s OFFSET %s").format(purchase_where),
            purchase_params + [page_size, (purchase_page - 1) * page_size],
        ).fetchall()
        if stock_source == "local":
            local_filament_rows = connection.execute(
                "SELECT initial_weight_g,remaining_weight_g,purchase_cost_eur FROM radis_stock_filaments WHERE archived_at IS NULL"
            ).fetchall()
            stock_summary = filament_stock_summary([
                {"initial_weight_g": row[0], "remaining_weight_g": row[1], "purchase_cost_eur": row[2]}
                for row in local_filament_rows
            ])
        material_stock_value = connection.execute(
            "SELECT COALESCE(SUM(quantity * unit_cost_eur),0) FROM radis_stock_materials WHERE archived_at IS NULL"
        ).fetchone()[0]
    invoice_trend_map: dict[str, dict[str, dict[str, float]]] = {}
    for month, currency, paid, pending in invoice_trends:
        invoice_trend_map.setdefault(str(currency), {})[month] = {"paid": float(paid or 0), "pending": float(pending or 0)}
    expenses_by_month = {row[0]: float(row[1] or 0) for row in expense_trends}
    invoices_json = []
    for reference, client_name, status, payload in invoice_rows:
        document = dict(payload or {})
        currency = str(document.get("currency") or "EUR")
        calculation = document.get("calculation") or {}
        quote_snapshot = document.get("quote_snapshot") if isinstance(document.get("quote_snapshot"), dict) else {}
        quote_inputs = quote_snapshot.get("inputs") if isinstance(quote_snapshot.get("inputs"), dict) else document.get("inputs", {})
        amount_ht, invoice_vat, _ = sale_totals(calculation, quote_inputs or {}, currency)
        invoices_json.append({"number": reference, "client": client_name, "status": status or "unpaid",
                              "amount_ht": amount_ht, "vat": invoice_vat,
                              "currency": currency, "due_date": document.get("due_date"), "date": document.get("invoice_date")})
    purchases_json = [{"item_type": row[0], "item_id": row[1], "quantity": float(row[2]), "unit": row[3], "cost_eur": float(row[4]),
                       "reference": row[5], "details": row[6], "actor": row[7], "date": row[8].isoformat(), "item_label": row[9]} for row in purchase_rows]
    machine_prices = []
    configured_machines = state.get("machines")
    if not isinstance(configured_machines, dict):
        configured_machines = {}
    for machine_name, configuration in configured_machines.items():
        if not isinstance(configuration, dict):
            continue
        try:
            purchase_eur = float(configuration.get("purchase_eur") or 0)
            if not math.isfinite(purchase_eur):
                purchase_eur = 0.0
            purchase_eur = max(0.0, purchase_eur)
        except (TypeError, ValueError):
            purchase_eur = 0.0
        machine_prices.append({"name": str(machine_name), "purchase_eur": purchase_eur})
    machine_prices.sort(key=lambda machine: machine["name"].casefold())
    return {"purchases": purchases_json, "invoices": invoices_json, "invoice_totals": invoice_totals,
            "machines": machine_prices, "machine_purchase_total_eur": sum(machine["purchase_eur"] for machine in machine_prices),
            "expense_total_eur": float(expense_total or 0), "currency_rates": state.get("currency_rates", {}).get("rates", {"EUR": 1}),
            "material_stock_value_eur": float(material_stock_value or 0),
            "stock_source": stock_source, "stock_summary": stock_summary, "stock_summary_error": stock_summary_error,
            "stock_summary_status": stock_summary_status, "stock_summary_updated_at": None,
            "language": language, "currency": app_settings.get("currency", "EUR"), "time_zone": timezone_name,
            "invoice_page": invoice_page, "invoice_pages": invoice_pages, "invoice_count": int(invoice_count),
            "purchase_page": purchase_page, "purchase_pages": purchase_pages, "purchase_count": int(purchase_count),
            "period_start": period_start, "period_end": period_end,
            "monthly": {"months": months, "expenses_eur": [expenses_by_month.get(month, 0.0) for month in months],
                        "invoices": {currency: {"paid": [values.get(month, {}).get("paid", 0.0) for month in months],
                                                "pending": [values.get(month, {}).get("pending", 0.0) for month in months]}
                                     for currency, values in invoice_trend_map.items()},
                        "available_currencies": sorted(set(invoice_totals) | set(invoice_trend_map))}}


@app.get("/api/budget/stock-summary")
def get_budget_stock_summary() -> dict[str, Any]:
    """Load stock valuation independently from Budget's local financial data."""
    state = read_state(include_documents=False)
    app_settings = state.get("app_settings", {})
    stock_source = "tigersystem" if app_settings.get("stock_source") == "tigersystem" else "local"
    stock_summary: dict[str, Any] | None = None
    stock_summary_error = ""
    if stock_source == "tigersystem":
        try:
            tiger_inventory = read_tigersystem_inventory(
                str(app_settings.get("tigersystem_email") or ""),
                decrypt_tigersystem_password(app_settings),
            )
            stock_summary = filament_stock_summary(tiger_inventory["filaments"])
        except TigerSystemError as exc:
            stock_summary_error = str(exc)
        except HTTPException as exc:
            stock_summary_error = str(exc.detail)
    else:
        with connect_database() as connection:
            local_filament_rows = connection.execute(
                "SELECT initial_weight_g,remaining_weight_g,purchase_cost_eur FROM radis_stock_filaments WHERE archived_at IS NULL"
            ).fetchall()
        stock_summary = filament_stock_summary([
            {"initial_weight_g": row[0], "remaining_weight_g": row[1], "purchase_cost_eur": row[2]}
            for row in local_filament_rows
        ])
    return {
        "stock_source": stock_source,
        "stock_summary": stock_summary,
        "stock_summary_error": stock_summary_error,
        "stock_summary_status": "ready" if stock_summary is not None else "error",
        "stock_summary_updated_at": datetime.now(timezone.utc).isoformat(),
    }

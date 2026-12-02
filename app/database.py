"""PostgreSQL persistence for shared application state and documents."""

from __future__ import annotations

import json
import logging
import os
import threading
from uuid import uuid4
from pathlib import Path
from typing import Any, Callable

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

LOGGER = logging.getLogger(__name__)
STATE_LOCK_KEY = 784329105612
CURRENT_SCHEMA_VERSION = 13
_local = threading.local()

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS radis_app_state (
        id SMALLINT PRIMARY KEY CHECK (id = 1),
        payload JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS radis_quotes (
        id TEXT PRIMARY KEY,
        reference TEXT,
        client_name TEXT NOT NULL DEFAULT '',
        position INTEGER NOT NULL,
        payload JSONB NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS radis_invoices (
        id TEXT PRIMARY KEY,
        invoice_number TEXT,
        source_quote_id TEXT,
        client_name TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'unpaid',
        position INTEGER NOT NULL,
        payload JSONB NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS radis_quotes_reference_idx ON radis_quotes (reference)",
    "CREATE INDEX IF NOT EXISTS radis_quotes_client_idx ON radis_quotes (lower(client_name))",
    "CREATE INDEX IF NOT EXISTS radis_invoices_number_idx ON radis_invoices (invoice_number)",
    "CREATE INDEX IF NOT EXISTS radis_invoices_source_quote_idx ON radis_invoices (source_quote_id)",
    "CREATE INDEX IF NOT EXISTS radis_invoices_client_idx ON radis_invoices (lower(client_name))",
    "CREATE INDEX IF NOT EXISTS radis_invoices_status_idx ON radis_invoices (status)",
    """CREATE TABLE IF NOT EXISTS radis_users (
        username TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('admin', 'quotes', 'billing', 'stock', 'budget')),
        roles TEXT[],
        enabled BOOLEAN NOT NULL DEFAULT TRUE,
        must_change_password BOOLEAN NOT NULL DEFAULT TRUE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """DO $$ BEGIN
         IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='radis_users'::regclass AND conname='radis_users_role_check' AND pg_get_constraintdef(oid) LIKE '%budget%') THEN
           ALTER TABLE radis_users DROP CONSTRAINT IF EXISTS radis_users_role_check;
           ALTER TABLE radis_users ADD CONSTRAINT radis_users_role_check CHECK (role IN ('admin', 'quotes', 'billing', 'stock', 'budget'));
         END IF;
       END $$""",
    "ALTER TABLE radis_users ADD COLUMN IF NOT EXISTS roles TEXT[]",
    "UPDATE radis_users SET roles=ARRAY[role] WHERE roles IS NULL",
    "ALTER TABLE radis_users ALTER COLUMN roles SET DEFAULT ARRAY['quotes']::TEXT[]",
    "ALTER TABLE radis_users ALTER COLUMN roles SET NOT NULL",
    """DO $$ BEGIN
         IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='radis_users'::regclass AND conname='radis_users_roles_valid' AND pg_get_constraintdef(oid) LIKE '%budget%') THEN
           ALTER TABLE radis_users DROP CONSTRAINT IF EXISTS radis_users_roles_valid;
           ALTER TABLE radis_users ADD CONSTRAINT radis_users_roles_valid CHECK (cardinality(roles) > 0 AND roles <@ ARRAY['admin','quotes','billing','stock','budget']::TEXT[]);
         END IF;
       END $$""",
    """CREATE TABLE IF NOT EXISTS radis_sessions (
        token_hash TEXT PRIMARY KEY,
        username TEXT NOT NULL REFERENCES radis_users(username) ON DELETE CASCADE,
        csrf_hash TEXT NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS radis_sessions_user_idx ON radis_sessions (username)",
    "CREATE INDEX IF NOT EXISTS radis_sessions_expiry_idx ON radis_sessions (expires_at)",
    """CREATE TABLE IF NOT EXISTS radis_auth_bootstrap (
        id SMALLINT PRIMARY KEY CHECK (id = 1),
        completed_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS radis_audit_log (
        id BIGSERIAL PRIMARY KEY,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        target TEXT NOT NULL,
        details JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS radis_audit_created_idx ON radis_audit_log (created_at DESC)",
    """CREATE TABLE IF NOT EXISTS radis_login_activity (
        username TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        last_login_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        last_ip TEXT NOT NULL DEFAULT '',
        country_code TEXT NOT NULL DEFAULT '',
        profile_claims JSONB NOT NULL DEFAULT '{}'::jsonb
    )""",
    "ALTER TABLE radis_login_activity ADD COLUMN IF NOT EXISTS display_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE radis_login_activity ADD COLUMN IF NOT EXISTS profile_claims JSONB NOT NULL DEFAULT '{}'::jsonb",
    """DELETE FROM radis_login_activity AS legacy USING radis_login_activity AS namespaced
       WHERE legacy.provider IN ('authentik','oidc') AND legacy.username NOT LIKE legacy.provider || ':%'
         AND namespaced.username = legacy.provider || ':' || legacy.username""",
    """UPDATE radis_login_activity SET username=provider || ':' || username
       WHERE provider IN ('authentik','oidc') AND username NOT LIKE provider || ':%'""",
    """CREATE TABLE IF NOT EXISTS radis_guest_links (
        token_hash TEXT PRIMARY KEY,
        document_type TEXT NOT NULL CHECK (document_type IN ('quote', 'invoice')),
        document_id TEXT NOT NULL,
        document_reference TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        expires_at TIMESTAMPTZ NOT NULL,
        revoked_at TIMESTAMPTZ
    )""",
    "ALTER TABLE radis_guest_links ADD COLUMN IF NOT EXISTS access_code_hash TEXT",
    "CREATE UNIQUE INDEX IF NOT EXISTS radis_guest_access_code_hash_idx ON radis_guest_links (access_code_hash) WHERE access_code_hash IS NOT NULL",
    "UPDATE radis_guest_links SET revoked_at=now() WHERE access_code_hash IS NULL AND revoked_at IS NULL",
    "CREATE INDEX IF NOT EXISTS radis_guest_document_idx ON radis_guest_links (document_type, document_id, expires_at DESC)",
    """CREATE TABLE IF NOT EXISTS radis_stock_filaments (
        id TEXT PRIMARY KEY,
        brand TEXT NOT NULL DEFAULT '',
        material TEXT NOT NULL,
        color TEXT NOT NULL DEFAULT '',
        product_key TEXT NOT NULL DEFAULT '',
        sku TEXT NOT NULL DEFAULT '',
        initial_weight_g NUMERIC(12,2) NOT NULL CHECK (initial_weight_g >= 0),
        remaining_weight_g NUMERIC(12,2) NOT NULL CHECK (remaining_weight_g >= 0),
        purchase_cost_eur NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (purchase_cost_eur >= 0),
        location TEXT NOT NULL DEFAULT '',
        lot_code TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        created_by TEXT NOT NULL DEFAULT '',
        external_source TEXT NOT NULL DEFAULT '',
        external_id TEXT NOT NULL DEFAULT '',
        archived_at TIMESTAMPTZ,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS external_source TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS external_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS low_stock_alert_enabled BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS low_stock_alert_mode TEXT NOT NULL DEFAULT 'spool' CHECK (low_stock_alert_mode IN ('spool','material'))",
    "ALTER TABLE radis_stock_filaments ADD COLUMN IF NOT EXISTS low_stock_alert_threshold_g NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (low_stock_alert_threshold_g >= 0)",
    "CREATE UNIQUE INDEX IF NOT EXISTS radis_stock_filament_external_idx ON radis_stock_filaments (external_source,external_id) WHERE external_source <> '' AND external_id <> '' AND archived_at IS NULL",
    "CREATE INDEX IF NOT EXISTS radis_stock_filament_lookup_idx ON radis_stock_filaments (lower(brand), lower(material), lower(color))",
    "CREATE INDEX IF NOT EXISTS radis_stock_filament_location_idx ON radis_stock_filaments (lower(location))",
    """CREATE TABLE IF NOT EXISTS radis_stock_materials (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        category TEXT DEFAULT NULL,
        quantity NUMERIC(12,3) NOT NULL DEFAULT 0 CHECK (quantity >= 0),
        unit TEXT NOT NULL DEFAULT 'pièce',
        minimum_quantity NUMERIC(12,3) NOT NULL DEFAULT 0 CHECK (minimum_quantity >= 0),
        unit_cost_eur NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (unit_cost_eur >= 0),
        location TEXT NOT NULL DEFAULT '',
        sku TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL DEFAULT '',
        archived_at TIMESTAMPTZ,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE radis_stock_materials ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "ALTER TABLE radis_stock_materials ALTER COLUMN category DROP NOT NULL",
    "ALTER TABLE radis_stock_materials ALTER COLUMN category DROP DEFAULT",
    "ALTER TABLE radis_stock_materials ADD COLUMN IF NOT EXISTS low_stock_alert_enabled BOOLEAN NOT NULL DEFAULT FALSE",
    "CREATE INDEX IF NOT EXISTS radis_stock_material_name_idx ON radis_stock_materials (lower(name))",
    "CREATE INDEX IF NOT EXISTS radis_stock_material_location_idx ON radis_stock_materials (lower(location))",
    """CREATE TABLE IF NOT EXISTS radis_stock_categories (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS radis_stock_category_name_idx ON radis_stock_categories (lower(name))",
    "INSERT INTO radis_stock_categories(id,name) SELECT md5(lower(trim(category))),trim(category) FROM radis_stock_materials WHERE category IS NOT NULL AND trim(category)<>'' ON CONFLICT DO NOTHING",
    """CREATE TABLE IF NOT EXISTS radis_stock_movements (
        id BIGSERIAL PRIMARY KEY,
        item_type TEXT NOT NULL CHECK (item_type IN ('filament', 'material')),
        item_id TEXT NOT NULL,
        movement_type TEXT NOT NULL CHECK (movement_type IN ('purchase', 'consume', 'adjustment')),
        quantity NUMERIC(12,3) NOT NULL,
        unit TEXT NOT NULL DEFAULT '',
        total_cost_eur NUMERIC(12,2) NOT NULL DEFAULT 0,
        reference TEXT NOT NULL DEFAULT '',
        details TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        item_label TEXT NOT NULL DEFAULT '',
        occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "ALTER TABLE radis_stock_movements ADD COLUMN IF NOT EXISTS source_document_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE radis_stock_movements ADD COLUMN IF NOT EXISTS item_label TEXT NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS radis_stock_movements_date_idx ON radis_stock_movements (occurred_at DESC)",
    "CREATE INDEX IF NOT EXISTS radis_stock_purchases_date_idx ON radis_stock_movements (occurred_at DESC,id DESC) WHERE movement_type='purchase'",
    "CREATE INDEX IF NOT EXISTS radis_stock_movements_item_idx ON radis_stock_movements (item_type, item_id, occurred_at DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS radis_stock_document_consumption_idx ON radis_stock_movements (source_document_id,item_type,item_id) WHERE movement_type='consume' AND source_document_id <> ''",
    """CREATE TABLE IF NOT EXISTS radis_notifications (
        id TEXT PRIMARY KEY,
        alert_key TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL CHECK (category IN ('stock','billing')),
        alert_type TEXT NOT NULL CHECK (alert_type IN ('filament_low','material_low','invoice_overdue')),
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        target_url TEXT NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        triggered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        resolved_at TIMESTAMPTZ
    )""",
    "CREATE INDEX IF NOT EXISTS radis_notifications_active_idx ON radis_notifications (is_active,category,triggered_at DESC)",
    """CREATE TABLE IF NOT EXISTS radis_notification_digests (
        schedule_key TEXT PRIMARY KEY,
        status TEXT NOT NULL CHECK (status IN ('sending','sent','failed','uncertain')),
        error TEXT NOT NULL DEFAULT '',
        attempted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        sent_at TIMESTAMPTZ
    )""",
    """DO $$ BEGIN
         IF NOT EXISTS (
           SELECT 1 FROM pg_constraint
           WHERE conrelid='radis_notification_digests'::regclass
             AND conname='radis_notification_digests_status_check'
             AND pg_get_constraintdef(oid) LIKE '%uncertain%'
         ) THEN
           ALTER TABLE radis_notification_digests DROP CONSTRAINT IF EXISTS radis_notification_digests_status_check;
           ALTER TABLE radis_notification_digests ADD CONSTRAINT radis_notification_digests_status_check
             CHECK (status IN ('sending','sent','failed','uncertain'));
         END IF;
       END $$""",
    """CREATE TABLE IF NOT EXISTS radis_email_outbox (
        id TEXT PRIMARY KEY,
        document_type TEXT NOT NULL CHECK (document_type IN ('quote','invoice')),
        document_id TEXT NOT NULL,
        recipient TEXT NOT NULL,
        requested_by TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK (status IN ('queued','sending','sent','failed','uncertain')),
        attempts INTEGER NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '',
        job_id TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        started_at TIMESTAMPTZ,
        sent_at TIMESTAMPTZ,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX IF NOT EXISTS radis_email_outbox_recent_idx ON radis_email_outbox (created_at DESC,status)",
    "CREATE INDEX IF NOT EXISTS radis_email_outbox_recipient_recent_idx ON radis_email_outbox (document_type,document_id,lower(recipient),created_at DESC,id DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS radis_email_outbox_active_uncertain_idx ON radis_email_outbox (document_type,document_id,lower(recipient)) WHERE status IN ('queued','sending','uncertain')",
    "DROP INDEX IF EXISTS radis_email_outbox_active_idx",
    """CREATE TABLE IF NOT EXISTS radis_schema_version (
        version INTEGER PRIMARY KEY,
        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
)


def connect_database() -> psycopg.Connection:
    """Connect using libpq PG* variables supplied by Docker Compose."""
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        return psycopg.connect(dsn, connect_timeout=10)
    return psycopg.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "radis"),
        user=os.getenv("PGUSER", "radis"),
        password=os.getenv("PGPASSWORD", ""),
        connect_timeout=10,
    )


class DatabaseLock:
    """Serialize read/modify/write sections across API and worker processes."""

    def __enter__(self) -> "DatabaseLock":
        depth = getattr(_local, "lock_depth", 0)
        if depth:
            _local.lock_depth = depth + 1
            return self
        connection = connect_database()
        try:
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (STATE_LOCK_KEY,))
        except Exception:
            connection.rollback()
            connection.close()
            raise
        _local.connection = connection
        _local.lock_depth = 1
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        depth = getattr(_local, "lock_depth", 0)
        if depth > 1:
            _local.lock_depth = depth - 1
            return
        connection = getattr(_local, "connection", None)
        _local.connection = None
        _local.lock_depth = 0
        if connection is None:
            return
        try:
            if exc_type is None:
                connection.commit()
            else:
                connection.rollback()
        finally:
            connection.close()


def current_connection() -> psycopg.Connection | None:
    return getattr(_local, "connection", None)


def initial_admin_password_from_env() -> str:
    password = os.getenv("INITIAL_ADMIN_PASSWORD", "")
    if len(password) < 16 or len(password) > 1024:
        raise RuntimeError(
            "Pour une nouvelle base, définissez INITIAL_ADMIN_PASSWORD avec au moins 16 caractères. "
            "Supprimez ce secret après la création du compte Admin."
        )
    return password


def _document_values(document: dict[str, Any], kind: str, position: int) -> tuple[str, str | None, str, str, str, int, dict[str, Any]]:
    document_id = str(document.get("id") or "")
    if not document_id:
        raise ValueError(f"Document {kind} sans identifiant, impossible à enregistrer.")
    if kind == "quote":
        reference = document.get("number")
        client = document.get("client")
        client_name = str(client.get("name") or "") if isinstance(client, dict) else ""
        return document_id, str(reference) if reference else None, client_name, "", "", position, document
    reference = document.get("invoice_number")
    bill_to = document.get("bill_to")
    client_name = str(bill_to.get("name") or "") if isinstance(bill_to, dict) else ""
    return (document_id, str(reference) if reference else None, client_name,
            str(document.get("source_quote_id") or ""), str(document.get("status") or "unpaid"), position, document)


def _sync_documents(connection: psycopg.Connection, documents: list[dict[str, Any]], kind: str) -> None:
    table = {"quote": "radis_quotes", "invoice": "radis_invoices"}.get(kind)
    if table is None:
        raise ValueError(f"Type de document inconnu: {kind}")
    retained_ids: list[str] = []
    for position, document in enumerate(documents):
        values = _document_values(document, kind, position)
        document_id, reference, client_name, relation, status, sort_position, payload = values
        retained_ids.append(document_id)
        if kind == "quote":
            connection.execute(
                """INSERT INTO radis_quotes (id, reference, client_name, position, payload)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET reference=EXCLUDED.reference,
                     client_name=EXCLUDED.client_name, position=EXCLUDED.position, payload=EXCLUDED.payload
                   WHERE (radis_quotes.reference, radis_quotes.client_name, radis_quotes.position, radis_quotes.payload)
                     IS DISTINCT FROM (EXCLUDED.reference, EXCLUDED.client_name, EXCLUDED.position, EXCLUDED.payload)""",
                (document_id, reference, client_name, sort_position, Jsonb(payload)),
            )
        else:
            connection.execute(
                """INSERT INTO radis_invoices
                     (id, invoice_number, client_name, source_quote_id, status, position, payload)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET invoice_number=EXCLUDED.invoice_number,
                     client_name=EXCLUDED.client_name, source_quote_id=EXCLUDED.source_quote_id,
                     status=EXCLUDED.status, position=EXCLUDED.position, payload=EXCLUDED.payload
                   WHERE (radis_invoices.invoice_number, radis_invoices.client_name, radis_invoices.source_quote_id,
                          radis_invoices.status, radis_invoices.position, radis_invoices.payload)
                     IS DISTINCT FROM (EXCLUDED.invoice_number, EXCLUDED.client_name, EXCLUDED.source_quote_id,
                                       EXCLUDED.status, EXCLUDED.position, EXCLUDED.payload)""",
                (document_id, reference, client_name, relation or None, status, sort_position, Jsonb(payload)),
            )
    if retained_ids:
        connection.execute(
            sql.SQL("DELETE FROM {} WHERE id <> ALL(%s)").format(sql.Identifier(table)),
            (retained_ids,),
        )
    else:
        connection.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))


def persist_state(connection: psycopg.Connection, state: dict[str, Any]) -> None:
    payload = {key: value for key, value in state.items() if key not in {"quotes", "invoices"}}
    connection.execute(
        """INSERT INTO radis_app_state (id, payload) VALUES (1, %s)
           ON CONFLICT (id) DO UPDATE SET payload=EXCLUDED.payload, updated_at=now()
           WHERE radis_app_state.payload IS DISTINCT FROM EXCLUDED.payload""",
        (Jsonb(payload),),
    )
    if "quotes" in state:
        _sync_documents(connection, state["quotes"], "quote")
    if "invoices" in state:
        _sync_documents(connection, state["invoices"], "invoice")


def initialize_database(seed_factory: Callable[[], dict[str, Any]], legacy_path: Path) -> None:
    """Create schema and atomically import the old JSON state on first boot."""
    with connect_database() as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (STATE_LOCK_KEY,))
        for statement in SCHEMA:
            connection.execute(statement)
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (1) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (2) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (3) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (4) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (5) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (6) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (7) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (8) ON CONFLICT DO NOTHING")
        # Older stock rows may have empty or duplicated lot IDs. Keep every spool,
        # preserve the first existing ID, and assign stable, traceable replacements
        # before enforcing the unique index.
        stock_lots = connection.execute(
            "SELECT id,lot_code,notes FROM radis_stock_filaments ORDER BY received_at,id FOR UPDATE"
        ).fetchall()
        existing_lots = {str(row[1] or "").strip().casefold() for row in stock_lots if str(row[1] or "").strip()}
        seen_lots: set[str] = set()
        repaired = 0
        for item_id, raw_lot, notes in stock_lots:
            old_lot = str(raw_lot or "").strip()
            normalized = old_lot.casefold()
            if normalized and normalized not in seen_lots:
                if old_lot != raw_lot:
                    connection.execute("UPDATE radis_stock_filaments SET lot_code=%s WHERE id=%s", (old_lot, item_id))
                seen_lots.add(normalized)
                continue
            while True:
                replacement = f"BOB-{uuid4().hex[:12].upper()}"
                normalized_replacement = replacement.casefold()
                if normalized_replacement not in existing_lots and normalized_replacement not in seen_lots:
                    break
            seen_lots.add(normalized_replacement)
            existing_lots.add(normalized_replacement)
            if old_lot:
                note = f"Lot/ID dupliqué avant migration : {old_lot}"
                updated_notes = f"{str(notes or '').strip()}\n{note}".strip()
            else:
                updated_notes = notes or ""
            connection.execute(
                "UPDATE radis_stock_filaments SET lot_code=%s,notes=%s,updated_at=now() WHERE id=%s",
                (replacement, updated_notes, item_id),
            )
            repaired += 1
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS radis_stock_filament_lot_unique_idx "
            "ON radis_stock_filaments (lower(btrim(lot_code)))"
        )
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (9) ON CONFLICT DO NOTHING")
        # Keep imported source IDs unique among active spools. Archived rows retain
        # their movement history, but must not prevent a later re-import from
        # creating a fresh active spool for the same InvenTree/Spoolman item.
        version_10 = connection.execute(
            "SELECT 1 FROM radis_schema_version WHERE version=10"
        ).fetchone()
        if not version_10:
            connection.execute("DROP INDEX IF EXISTS radis_stock_filament_external_idx")
            connection.execute(
                "CREATE UNIQUE INDEX radis_stock_filament_external_idx "
                "ON radis_stock_filaments (external_source,external_id) "
                "WHERE external_source <> '' AND external_id <> '' AND archived_at IS NULL"
            )
            connection.execute("INSERT INTO radis_schema_version (version) VALUES (10) ON CONFLICT DO NOTHING")
        version_11 = connection.execute(
            "SELECT 1 FROM radis_schema_version WHERE version=11"
        ).fetchone()
        if not version_11:
            connection.execute("INSERT INTO radis_schema_version (version) VALUES (11) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (12) ON CONFLICT DO NOTHING")
        connection.execute("INSERT INTO radis_schema_version (version) VALUES (13) ON CONFLICT DO NOTHING")
        if repaired:
            LOGGER.warning("Migration stock : %s Lot/ID vide(s) ou dupliqué(s) remplacé(s), aucune bobine supprimée.", repaired)
        bootstrapped = connection.execute("SELECT 1 FROM radis_auth_bootstrap WHERE id=1").fetchone()
        if not bootstrapped:
            has_users = connection.execute("SELECT 1 FROM radis_users LIMIT 1").fetchone()
            if not has_users:
                from .passwords import hash_password

                initial_admin_password = initial_admin_password_from_env()

                connection.execute(
                    """INSERT INTO radis_users (username, display_name, password_hash, role, roles, enabled, must_change_password)
                       VALUES ('admin', 'Admin', %s, 'admin', ARRAY['admin']::TEXT[], TRUE, TRUE)""",
                    (hash_password(initial_admin_password),),
                )
                LOGGER.warning("Compte initial Admin créé à partir de INITIAL_ADMIN_PASSWORD; changez-le après la première connexion.")
            connection.execute("INSERT INTO radis_auth_bootstrap (id) VALUES (1) ON CONFLICT DO NOTHING")
        exists = connection.execute("SELECT 1 FROM radis_app_state WHERE id=1").fetchone()
        if exists:
            return

        state = seed_factory()
        if legacy_path.is_file():
            try:
                legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
                if isinstance(legacy, dict):
                    state.update({key: value for key, value in legacy.items() if key != "app_settings"})
                    seed_settings = seed_factory().get("app_settings", {})
                    legacy_settings = legacy.get("app_settings")
                    state["app_settings"] = {**seed_settings, **(legacy_settings if isinstance(legacy_settings, dict) else {})}
            except (OSError, json.JSONDecodeError, TypeError) as exc:
                LOGGER.exception("Import de l’ancien state.json impossible; démarrage avec les réglages par défaut: %s", exc)
        for key in ("quotes", "invoices"):
            if not isinstance(state.get(key), list):
                state[key] = []
        persist_state(connection, state)
        LOGGER.info("PostgreSQL initialisé; import de %s document(s) historiques", len(state["quotes"]) + len(state["invoices"]))


def read_persisted_state(include_documents: bool = True) -> dict[str, Any]:
    query = (
        """SELECT app.payload,
                  COALESCE((SELECT jsonb_agg(q.payload ORDER BY q.position) FROM radis_quotes q), '[]'::jsonb),
                  COALESCE((SELECT jsonb_agg(i.payload ORDER BY i.position) FROM radis_invoices i), '[]'::jsonb)
           FROM radis_app_state app WHERE app.id=1"""
        if include_documents else "SELECT payload FROM radis_app_state WHERE id=1"
    )
    connection = current_connection()
    if connection is None:
        with connect_database() as connection:
            row = connection.execute(query).fetchone()
    else:
        row = connection.execute(query).fetchone()
    if row is None:
        raise RuntimeError("PostgreSQL n’est pas initialisé; l’application doit terminer son démarrage avant de traiter les requêtes.")
    state = dict(row[0])
    if include_documents:
        state["quotes"] = row[1] or []
        state["invoices"] = row[2] or []
    return state


def read_persisted_document(kind: str, document_id: str) -> dict[str, Any] | None:
    """Fetch one saved document without aggregating the complete history."""
    table = {"quote": "radis_quotes", "invoice": "radis_invoices"}.get(kind)
    if table is None:
        raise ValueError(f"Type de document inconnu: {kind}")
    connection = current_connection()
    if connection is None:
        with connect_database() as connection:
            row = connection.execute(
                sql.SQL("SELECT payload FROM {} WHERE id=%s").format(sql.Identifier(table)),
                (document_id,),
            ).fetchone()
    else:
        row = connection.execute(
            sql.SQL("SELECT payload FROM {} WHERE id=%s").format(sql.Identifier(table)),
            (document_id,),
        ).fetchone()
    return dict(row[0]) if row else None


def write_persisted_state(state: dict[str, Any]) -> None:
    connection = current_connection()
    if connection is None:
        raise RuntimeError("Toute modification de l’état doit être protégée par DatabaseLock.")
    persist_state(connection, state)

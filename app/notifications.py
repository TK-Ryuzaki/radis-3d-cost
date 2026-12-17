"""Daily inventory and invoice alert evaluation and internal email digests."""

from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from uuid import uuid4

from .database import connect_database

LOGGER = logging.getLogger(__name__)


def _key(*parts: object) -> str:
    value = "\x1f".join(str(part or "").strip().casefold() for part in parts)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def invoice_alert_key(invoice_id: str) -> str:
    return f"invoice:{_key('invoice', invoice_id)}"


def refresh_alerts() -> int:
    """Reconcile active alerts with the current stock and unpaid invoices."""
    from .main import LOCK, app_timezone, read_state

    active: dict[str, tuple[str, str, str, str, str]] = {}
    # Serialize the snapshot and alert reconciliation against stock and invoice
    # writes so a concurrent payment or stock recovery cannot be overwritten by
    # a stale worker read.
    with LOCK:
        state = read_state(include_documents=False)
        settings = state.get("app_settings", {})
        with connect_database() as connection:
            if settings.get("notifications_stock_enabled", True):
                if settings.get("stock_source", "local") == "local":
                    filaments = connection.execute(
                        """SELECT id,brand,material,color,remaining_weight_g,low_stock_alert_enabled,
                                  low_stock_alert_mode,low_stock_alert_threshold_g
                           FROM radis_stock_filaments WHERE archived_at IS NULL"""
                    ).fetchall()
                    grouped: dict[str, list[tuple[Any, ...]]] = {}
                    for row in filaments:
                        if not row[5]:
                            continue
                        if row[6] == "material":
                            material = str(row[2] or "").strip()
                            if material:
                                grouped.setdefault(material.casefold(), []).append(row)
                            continue
                        remaining, threshold = float(row[4]), float(row[7])
                        if remaining <= threshold:
                            identity = _key("spool", row[0])
                            label = " · ".join(str(value).strip() for value in (row[1], row[2], row[3], row[0][:8]) if value)
                            active[f"filament:{identity}"] = (
                                "stock", "filament_low", f"Bobine sous le seuil : {label}",
                                f"Poids restant {remaining:g} g (seuil {threshold:g} g).", "/stock",
                            )
                    # A material-level alert is unique for each normalized material even when
                    # several spool rows opted into that mode.
                    for normalized, rows in grouped.items():
                        material = str(rows[0][2]).strip()
                        total = sum(float(row[4]) for row in filaments if str(row[2] or "").strip().casefold() == normalized)
                        threshold = max(float(row[7]) for row in rows)
                        if total <= threshold:
                            identity = _key("material", normalized)
                            active[f"filament:{identity}"] = (
                                "stock", "filament_low", f"Stock bas : {material}",
                                f"Stock total {total:g} g (seuil {threshold:g} g).", "/stock",
                            )
                materials = connection.execute(
                    """SELECT id,name,quantity,unit,minimum_quantity
                       FROM radis_stock_materials WHERE archived_at IS NULL AND low_stock_alert_enabled=TRUE"""
                ).fetchall()
                for row in materials:
                    quantity, threshold = float(row[2]), float(row[4])
                    if quantity <= threshold:
                        identity = _key("material-item", row[0])
                        active[f"material:{identity}"] = (
                            "stock", "material_low", f"Stock bas : {row[1]}",
                            f"Quantité restante {quantity:g} {row[3]} (seuil {threshold:g} {row[3]}).", "/stock",
                        )

            if settings.get("notifications_overdue_enabled", True):
                today = datetime.now(app_timezone(settings)).date()
                invoices = connection.execute(
                    "SELECT id,invoice_number,payload FROM radis_invoices WHERE status='unpaid'"
                ).fetchall()
                for row in invoices:
                    payload = row[2] if isinstance(row[2], dict) else {}
                    raw_due = str(payload.get("due_date") or "")
                    try:
                        due = date.fromisoformat(raw_due)
                    except ValueError:
                        continue
                    if due >= today:
                        continue
                    number = str(row[1] or payload.get("invoice_number") or row[0])[:100]
                    identity = _key("invoice", row[0])
                    days = (today - due).days
                    active[f"invoice:{identity}"] = (
                        "billing", "invoice_overdue", f"Facture en retard : {number}",
                        f"Échéance {due.isoformat()} · {days} jour(s) de retard.", "/invoices",
                    )

            if active:
                for alert_key, (category, alert_type, title, message, target) in active.items():
                    connection.execute(
                        """INSERT INTO radis_notifications
                           (id,alert_key,category,alert_type,title,message,target_url,is_active,triggered_at,updated_at,resolved_at)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE,now(),now(),NULL)
                           ON CONFLICT (alert_key) DO UPDATE SET category=EXCLUDED.category,alert_type=EXCLUDED.alert_type,
                             title=EXCLUDED.title,message=EXCLUDED.message,target_url=EXCLUDED.target_url,is_active=TRUE,
                             triggered_at=CASE WHEN radis_notifications.is_active THEN radis_notifications.triggered_at ELSE now() END,
                             updated_at=now(),resolved_at=NULL""",
                        (uuid4().hex, alert_key, category, alert_type, title, message, target),
                    )
                connection.execute(
                    """UPDATE radis_notifications SET is_active=FALSE,resolved_at=now(),updated_at=now()
                       WHERE is_active=TRUE AND NOT (alert_key = ANY(%s::text[]))""",
                    (list(active),),
                )
            else:
                connection.execute(
                    "UPDATE radis_notifications SET is_active=FALSE,resolved_at=now(),updated_at=now() WHERE is_active=TRUE"
                )
    return len(active)


def _digest_due(settings: dict[str, Any], now: datetime) -> tuple[bool, str]:
    local_now = now
    time_value = str(settings.get("notification_time") or "08:00")
    try:
        hour, minute = (int(value) for value in time_value.split(":", 1))
    except (TypeError, ValueError):
        hour, minute = 8, 0
    if (local_now.hour, local_now.minute) < (hour, minute):
        return False, ""
    frequency = settings.get("notification_frequency", "daily")
    if frequency == "weekly":
        if local_now.weekday() != int(settings.get("notification_weekday", 0)):
            return False, ""
        return True, f"weekly:{local_now.isocalendar().year}-W{local_now.isocalendar().week:02d}"
    if frequency == "selected_days" and local_now.weekday() not in set(settings.get("notification_weekdays") or []):
        return False, ""
    return True, f"daily:{local_now.date().isoformat()}"


def _send_digest(schedule_key: str, recipients: list[str], settings: dict[str, Any]) -> None:
    from .main import read_smtp_settings, smtp_send

    with connect_database() as connection:
        alerts = connection.execute(
            "SELECT title,message,category,triggered_at FROM radis_notifications WHERE is_active=TRUE ORDER BY category,triggered_at"
        ).fetchall()
    if not alerts:
        return
    config = read_smtp_settings()
    if not config.get("sender_email"):
        raise ValueError("L’adresse d’expédition SMTP n’est pas configurée.")
    english = settings.get("language") == "en"
    message = EmailMessage()
    message["Subject"] = "RADIS — notification stock et factures" if not english else "RADIS — stock and invoice alerts"
    message["From"] = config["sender_email"]
    message["To"] = "undisclosed-recipients:;"
    message["Bcc"] = ", ".join(recipients)
    heading = "Récapitulatif des alertes actives" if not english else "Active alerts summary"
    lines = [heading, ""]
    for title, body, category, triggered_at in alerts:
        label = "Stock" if category == "stock" else ("Facturation" if not english else "Billing")
        lines.append(f"[{label}] {title} — {body}")
    lines.extend(["", "Ce message est interne. Il ne contient aucun lien invité."] if not english else ["", "This is an internal message and contains no guest links."])
    message.set_content("\n".join(lines))
    smtp_send(message, config)


def run_notification_cycle(redis: Any | None = None) -> dict[str, Any]:
    """Evaluate alerts once per local day and send a de-duplicated internal digest."""
    from .main import app_timezone, read_state

    state = read_state(include_documents=False)
    settings = state.get("app_settings", {})
    zone = app_timezone(settings)
    now = datetime.now(zone)
    redis_key = f"radis:notification-check:{now.date().isoformat()}"
    if redis is None or redis.set(redis_key, "running", nx=True, ex=36 * 3600):
        try:
            active_count = refresh_alerts()
            if redis is not None:
                redis.set(redis_key, "done", ex=36 * 3600)
        except Exception:
            if redis is not None:
                redis.delete(redis_key)
            raise
    else:
        active_count = -1

    email_sent = False
    if settings.get("notification_email_enabled") and settings.get("notification_recipients"):
        due, schedule_key = _digest_due(settings, now)
        if due:
            with connect_database() as connection:
                claimed = connection.execute(
                    """INSERT INTO radis_notification_digests(schedule_key,status,error,attempted_at,sent_at)
                       VALUES (%s,'sending','',now(),NULL)
                       ON CONFLICT (schedule_key) DO UPDATE SET status='sending',error='',attempted_at=now(),sent_at=NULL
                       WHERE radis_notification_digests.status='failed'
                         AND radis_notification_digests.attempted_at < now()-interval '1 hour'
                       RETURNING schedule_key""",
                    (schedule_key,),
                ).fetchone()
                if not claimed:
                    return {"alerts": active_count, "digest": "already_claimed"}
            try:
                _send_digest(schedule_key, list(settings["notification_recipients"]), settings)
                with connect_database() as connection:
                    connection.execute(
                        "UPDATE radis_notification_digests SET status='sent',error='',sent_at=now() WHERE schedule_key=%s",
                        (schedule_key,),
                    )
                email_sent = True
            except Exception as exc:
                from .main import SMTPDeliveryUncertain

                status = "uncertain" if isinstance(exc, SMTPDeliveryUncertain) else "failed"
                if status == "uncertain":
                    LOGGER.error("L’envoi du récapitulatif %s est incertain; aucune relance automatique ne sera faite.", schedule_key)
                else:
                    LOGGER.exception("Envoi du récapitulatif interne impossible")
                with connect_database() as connection:
                    connection.execute(
                        "UPDATE radis_notification_digests SET status=%s,error=%s WHERE schedule_key=%s",
                        (status, str(exc)[:500], schedule_key),
                    )
    return {"alerts": active_count, "digest": "sent" if email_sent else "idle"}


def cleanup_expired_data() -> dict[str, int]:
    """Prune expired auth records and old temporary exports without deleting documents."""
    with connect_database() as connection:
        sessions = connection.execute("DELETE FROM radis_sessions WHERE expires_at <= now()").rowcount
        links = connection.execute(
            """DELETE FROM radis_guest_links WHERE expires_at < now() - interval '30 days'
               OR revoked_at < now() - interval '30 days'"""
        ).rowcount
        digests = connection.execute(
            "DELETE FROM radis_notification_digests WHERE attempted_at < now() - interval '180 days' AND status <> 'sending'"
        ).rowcount
        notifications = connection.execute(
            "DELETE FROM radis_notifications WHERE is_active=FALSE AND resolved_at < now() - interval '180 days'"
        ).rowcount
    # SMTP outbox history remains available for operations/audit. This cleanup only
    # removes temporary stock files, never quote or invoice PDFs.
    data_dir = Path(__import__("os").getenv("DATA_DIR", "/data"))
    removed = 0
    for dirname in ("stock-imports", "stock-exports"):
        folder = data_dir / dirname
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            try:
                if path.is_file() and (datetime.now(timezone.utc).timestamp() - path.stat().st_mtime) > 7 * 86400:
                    path.unlink()
                    removed += 1
            except OSError:
                LOGGER.warning("Impossible de nettoyer le fichier temporaire %s", path.name)
    return {"sessions": sessions, "guest_links": links, "digests": digests, "notifications": notifications, "files": removed}

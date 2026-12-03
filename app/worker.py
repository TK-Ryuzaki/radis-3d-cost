"""Background queue consumer and source refresh scheduler."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from redis import Redis
from rq import Queue, Worker

from .database import initialize_database
from .jobs import QUEUE_NAME, REDIS_URL, enqueue_background_task
from .releases import check_public_release
from .notifications import cleanup_expired_data, run_notification_cycle

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
STATE_FILE = DATA_DIR / "state.json"
QUOTE_DIR = Path(os.getenv("QUOTE_DIR", "/devis"))
LOGGER = logging.getLogger("radis.worker")
AUTO_REFRESH_INTERVAL = timedelta(hours=12)


def _parse_utc(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def auto_refresh_due(catalog_sync: object, now: datetime | None = None) -> bool:
    """Refresh only when both the last success and last attempt are at least 12h old."""
    sync = catalog_sync if isinstance(catalog_sync, dict) else {}
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    last_success = _parse_utc(sync.get("fetched_at"))
    attempts = [_parse_utc(sync.get(key)) for key in ("last_attempt", "last_auto_attempt")]
    last_attempt = max((value for value in attempts if value is not None), default=None)
    if last_success and current - last_success < AUTO_REFRESH_INTERVAL:
        return False
    if last_attempt and current - last_attempt < AUTO_REFRESH_INTERVAL:
        return False
    return True


def enqueue_refresh() -> None:
    from .main import LOCK, read_state, write_state

    reservation = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with LOCK:
            state = read_state(include_documents=False)
            catalog_sync = state.get("catalog_sync")
            if not isinstance(catalog_sync, dict):
                catalog_sync = state["catalog_sync"] = {}
            if not auto_refresh_due(catalog_sync):
                LOGGER.info("Actualisation automatique ignorée : le dernier succès ou essai date de moins de 12 h.")
                return
            catalog_sync["last_auto_attempt"] = reservation
            write_state(state)
        job, already_active = enqueue_background_task("app.tasks.refresh_sources_task", "catalog-refresh", 3600)
        LOGGER.info("Actualisation mise en file (job=%s, déjà active=%s)", job.id, already_active)
    except Exception:
        try:
            with LOCK:
                state = read_state(include_documents=False)
                catalog_sync = state.get("catalog_sync", {})
                if isinstance(catalog_sync, dict) and catalog_sync.get("last_auto_attempt") == reservation:
                    catalog_sync.pop("last_auto_attempt", None)
                    write_state(state)
        except Exception:
            LOGGER.exception("Impossible d’annuler la réservation d’actualisation automatique")
        LOGGER.exception("Impossible de mettre l’actualisation en file")


def enqueue_rate_limited_catalogs() -> None:
    """Queue only catalogues whose persisted Retry-After pause has elapsed."""
    from .main import LOCK, read_state

    try:
        now = datetime.now(timezone.utc)
        with LOCK:
            state = read_state(include_documents=False)
            sources = state.get("catalog_sources", [])
            source_states = state.get("catalog_sync", {}).get("sources", {})
            if not isinstance(sources, list) or not isinstance(source_states, dict):
                return
            due_ids = []
            for source in sources:
                source_id = str(source.get("id", source.get("name", "catalogue")))
                previous = source_states.get(source_id, {})
                retry_at = _parse_utc(previous.get("retry_at")) if isinstance(previous, dict) else None
                last_attempt = _parse_utc(previous.get("last_attempt")) if isinstance(previous, dict) else None
                if (source.get("enabled", True) and isinstance(previous, dict)
                        and previous.get("rate_limited") is True
                        and (retry_at or now) <= now
                        # If a worker process dies during the retry before it can
                        # persist another Retry-After, do not hammer the shop once
                        # per scheduler tick using the old expired deadline.
                        and (last_attempt is None or now - last_attempt >= timedelta(minutes=5))):
                    due_ids.append(source_id)
        if not due_ids:
            return
        job, already_active = enqueue_background_task(
            "app.tasks.refresh_sources_task", "catalog-refresh", 3600,
            task_args=(due_ids,),
        )
        LOGGER.info("Reprise après HTTP 429 mise en file pour %s catalogue(s) (job=%s, déjà active=%s)",
                    len(due_ids), job.id, already_active)
    except Exception:
        LOGGER.exception("Impossible de remettre en file les catalogues limités par HTTP 429")


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    QUOTE_DIR.mkdir(parents=True, exist_ok=True)
    initialize_database(seed_state, STATE_FILE)

    from .main import app_timezone, read_state

    redis = Redis.from_url(REDIS_URL, socket_connect_timeout=5)
    queue = Queue(QUEUE_NAME, connection=redis)
    settings = read_state(include_documents=False).get("app_settings", {})
    scheduler = BackgroundScheduler(timezone=app_timezone(settings))
    scheduler.add_job(
        enqueue_refresh, "interval", hours=1, id="catalog-refresh-check",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.add_job(
        enqueue_rate_limited_catalogs, "interval", minutes=1, id="catalog-rate-limit-retry",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.add_job(
        check_public_release, "interval", hours=1, args=(redis,), id="public-release-check",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.add_job(
        run_notification_cycle, "interval", minutes=15, args=(redis,), id="notification-cycle",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.add_job(
        cleanup_expired_data, "interval", hours=24, id="expired-data-cleanup",
        replace_existing=True, max_instances=1, coalesce=True,
    )
    scheduler.start()
    enqueue_refresh()
    check_public_release(redis)
    try:
        run_notification_cycle(redis)
        cleanup_expired_data()
    except Exception:
        LOGGER.exception("Vérification des alertes ou nettoyage périodique impossible")
    LOGGER.info("Worker actif sur la file Redis %s", QUEUE_NAME)
    try:
        Worker([queue], connection=redis).work(with_scheduler=False)
    finally:
        scheduler.shutdown(wait=False)
        redis.close()


def seed_state() -> dict:
    # Import lazily so this module can be used as the container entry point.
    from .main import seed_state as build_seed_state

    return build_seed_state()


if __name__ == "__main__":
    main()

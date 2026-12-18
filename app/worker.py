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
AUTO_REFRESH_INTERVAL = timedelta(hours=24)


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


def auto_refresh_due(catalog_sync: object, now: datetime | None = None,
                     *, fallback_success: object = None, fallback_attempt: object = None) -> bool:
    """Refresh one source only when its last success and attempt are at least 24h old."""
    sync = catalog_sync if isinstance(catalog_sync, dict) else {}
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    if sync.get("rate_limited") is True:
        # A separate scheduler honors the provider's recorded Retry-After.
        return False
    last_success = _parse_utc(sync.get("last_success") or sync.get("fetched_at") or fallback_success)
    last_attempt = _parse_utc(sync.get("last_attempt"))
    reservation_times = [_parse_utc(sync.get("last_auto_attempt")), _parse_utc(fallback_attempt)]
    last_reservation = max((value for value in reservation_times if value is not None), default=None)
    if last_success and current - last_success < AUTO_REFRESH_INTERVAL:
        return False
    if last_attempt and current - last_attempt < AUTO_REFRESH_INTERVAL:
        return False
    if last_reservation and current - last_reservation < timedelta(minutes=10):
        return False
    return True


def _reference_refresh_due(electricity: object, currency_rates: object, last_auto_attempt: object,
                           now: datetime) -> bool:
    """Keep the shared CREG and ECB refresh on a daily cadence without refreshing every catalogue."""
    records = [item for item in (electricity, currency_rates) if isinstance(item, dict)]
    successes = [_parse_utc(item.get("fetched_at")) for item in records]
    if len(successes) != 2 or any(value is None for value in successes):
        last_success = None
    else:
        last_success = min(successes)
    attempts = [_parse_utc(item.get("last_attempt")) for item in records]
    attempts = [value for value in attempts if value is not None]
    last_attempt = max(attempts, default=None)
    return auto_refresh_due(
        {"last_success": last_success.isoformat() if last_success else None,
         "last_attempt": last_attempt.isoformat() if last_attempt else None},
        now,
        fallback_attempt=last_auto_attempt,
    )


def enqueue_refresh() -> None:
    from .main import LOCK, read_state, write_state

    reservation = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reserved_ids: list[str] = []
    reserved_references = False
    try:
        with LOCK:
            state = read_state(include_documents=False)
            catalog_sync = state.get("catalog_sync")
            if not isinstance(catalog_sync, dict):
                catalog_sync = state["catalog_sync"] = {}
            sources = state.get("catalog_sources", [])
            source_states = catalog_sync.get("sources", {})
            if not isinstance(sources, list):
                sources = []
            if not isinstance(source_states, dict):
                source_states = catalog_sync["sources"] = {}
            now = datetime.now(timezone.utc)
            global_success = catalog_sync.get("fetched_at")
            legacy_attempt = catalog_sync.get("last_auto_attempt")
            due_ids: list[str] = []
            for source in sources:
                if not isinstance(source, dict) or not source.get("enabled", True):
                    continue
                source_id = str(source.get("id", source.get("name", "catalogue")))
                previous = source_states.get(source_id)
                previous = previous if isinstance(previous, dict) else {}
                # Use the old global timestamp only to migrate existing sources
                # that predate per-catalogue success timestamps. New sources are
                # due immediately even if another catalogue was just refreshed.
                fallback_success = global_success if source_id in source_states and not previous.get("last_success") else None
                fallback_attempt = legacy_attempt if source_id in source_states and not previous.get("last_attempt") else None
                if auto_refresh_due(previous, now, fallback_success=fallback_success, fallback_attempt=fallback_attempt):
                    due_ids.append(source_id)

            references_due = _reference_refresh_due(
                state.get("electricity"), state.get("currency_rates"),
                catalog_sync.get("reference_last_auto_attempt"), now,
            )
            if not due_ids and not references_due:
                LOGGER.info("Actualisation automatique ignorée : tous les catalogues et tarifs ont été actualisés dans les dernières 24 h.")
                return
            for source_id in due_ids:
                source_state = source_states.setdefault(source_id, {})
                if not isinstance(source_state, dict):
                    source_state = source_states[source_id] = {}
                source_state["last_auto_attempt"] = reservation
            if references_due:
                catalog_sync["reference_last_auto_attempt"] = reservation
                reserved_references = True
            reserved_ids = list(due_ids)
            catalog_sync["sources"] = source_states
            write_state(state)
        job, already_active = enqueue_background_task(
            "app.tasks.refresh_sources_task", "catalog-refresh", 3600,
            task_args=(due_ids, references_due),
        )
        if already_active:
            with LOCK:
                state = read_state(include_documents=False)
                catalog_sync = state.get("catalog_sync", {})
                if isinstance(catalog_sync, dict):
                    source_states = catalog_sync.get("sources", {})
                    if isinstance(source_states, dict):
                        for source_id in reserved_ids:
                            source_state = source_states.get(source_id)
                            if isinstance(source_state, dict) and source_state.get("last_auto_attempt") == reservation:
                                source_state.pop("last_auto_attempt", None)
                    if reserved_references and catalog_sync.get("reference_last_auto_attempt") == reservation:
                        catalog_sync.pop("reference_last_auto_attempt", None)
                    write_state(state)
        LOGGER.info("Actualisation mise en file (job=%s, déjà active=%s)", job.id, already_active)
    except Exception:
        try:
            with LOCK:
                state = read_state(include_documents=False)
                catalog_sync = state.get("catalog_sync", {})
                if isinstance(catalog_sync, dict):
                    source_states = catalog_sync.get("sources", {})
                    if isinstance(source_states, dict):
                        for source_id in reserved_ids:
                            source_state = source_states.get(source_id)
                            if isinstance(source_state, dict) and source_state.get("last_auto_attempt") == reservation:
                                source_state.pop("last_auto_attempt", None)
                    if reserved_references and catalog_sync.get("reference_last_auto_attempt") == reservation:
                        catalog_sync.pop("reference_last_auto_attempt", None)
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

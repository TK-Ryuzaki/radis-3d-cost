"""Background queue consumer and sole daily refresh scheduler."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from redis import Redis
from rq import Queue, Worker

from .database import initialize_database
from .jobs import QUEUE_NAME, REDIS_URL, enqueue_background_task

DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
STATE_FILE = DATA_DIR / "state.json"
QUOTE_DIR = Path(os.getenv("QUOTE_DIR", "/devis"))
LOGGER = logging.getLogger("radis.worker")


def enqueue_refresh() -> None:
    try:
        job, already_active = enqueue_background_task("app.tasks.refresh_sources_task", "catalog-refresh", 3600)
        LOGGER.info("Actualisation mise en file (job=%s, déjà active=%s)", job.id, already_active)
    except Exception:
        LOGGER.exception("Impossible de mettre l’actualisation en file")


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
    scheduler.add_job(enqueue_refresh, "cron", hour=4, minute=0, id="daily-refresh", replace_existing=True)
    scheduler.start()
    if os.getenv("REFRESH_ON_START", "true").lower() == "true":
        enqueue_refresh()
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

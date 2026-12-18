"""Redis/RQ job queue helpers shared by the API and worker."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from redis import Redis
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job

QUEUE_NAME = os.getenv("RQ_QUEUE", "radis-background")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
ACTIVE_JOB_TTL = 24 * 60 * 60
JOB_HISTORY_KEY = "radis:background-jobs"
JOB_HISTORY_LIMIT = 100
JOB_RETENTION_SECONDS = 30 * 24 * 60 * 60
IDEMPOTENCY_LOCK_TTL = 60
LOGGER = logging.getLogger(__name__)

# The retry API can only enqueue these fixed, application-owned task paths.
BACKGROUND_TASKS: dict[str, dict[str, object]] = {
    "catalog-refresh": {
        "task_path": "app.tasks.refresh_sources_task",
        "label": "Actualisation des catalogues, tarifs et devises",
        "timeout": 3600,
    },
    "catalog-discovery": {
        "task_path": "app.tasks.discover_catalogs_task",
        "label": "Recherche de catalogues de filament",
        "timeout": 3600,
    },
    "document-migration": {
        "task_path": "app.tasks.migrate_documents_task",
        "label": "Migration des documents PDF",
        "timeout": 7200,
    },
    "document-email": {"task_path": "app.tasks.send_document_email_task", "label": "Envoi d’un devis ou d’une facture", "timeout": 300},
    "stock-import": {"task_path": "app.tasks.import_stock_task", "label": "Import du stock de filaments", "timeout": 1800},
    "stock-export": {"task_path": "app.tasks.export_stock_task", "label": "Export du stock de filaments", "timeout": 1800},
    "stock-label-print": {"task_path": "app.tasks.print_stock_labels_task", "label": "Impression d’étiquettes de stock", "timeout": 3600},
}


def redis_connection() -> Redis:
    return Redis.from_url(REDIS_URL, socket_connect_timeout=5, socket_timeout=5)


def background_queue(connection: Redis | None = None) -> Queue:
    return Queue(QUEUE_NAME, connection=connection or redis_connection())


class IdempotencyConflict(ValueError):
    """The same idempotency key was reused for a different request."""


class IdempotencyPending(RuntimeError):
    """A matching job is being created; the caller can retry the same key."""


class IdempotencyExpired(LookupError):
    """The original job record expired, so creating a replacement is unsafe."""


def _idempotency_key(task_kind: str, scope_key: str, request_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9-]{1,48}", task_kind):
        raise ValueError("Type de tâche invalide.")
    if not re.fullmatch(r"[a-f0-9]{32,64}", scope_key):
        raise ValueError("Portée d’idempotence invalide.")
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise ValueError("Identifiant de requête invalide.")
    return f"radis:idempotent-job:{task_kind}:{scope_key}:{request_id}"


def _read_idempotency_record(connection: Redis, key: str, fingerprint: str) -> dict[str, str] | None:
    raw_record = connection.get(key)
    if not raw_record:
        return None
    try:
        record = json.loads(raw_record.decode("utf-8") if isinstance(raw_record, bytes) else str(raw_record))
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise IdempotencyExpired("La référence du lot d’impression est illisible; aucun doublon n’a été créé.") from exc
    if not isinstance(record, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(record.get("job_id") or "")):
        raise IdempotencyExpired("La référence du lot d’impression est invalide; aucun doublon n’a été créé.")
    if not secrets.compare_digest(str(record.get("fingerprint") or ""), fingerprint):
        raise IdempotencyConflict("Cet identifiant de requête est déjà associé à une autre sélection d’étiquettes.")
    return {str(key): str(value) for key, value in record.items()}


def find_idempotent_background_job(task_kind: str, scope_key: str, request_id: str,
                                    fingerprint: str) -> Job | None:
    """Return the original request's job, including completed jobs, if retained."""
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise ValueError("Empreinte de requête invalide.")
    connection = redis_connection()
    key = _idempotency_key(task_kind, scope_key, request_id)
    record = _read_idempotency_record(connection, key, fingerprint)
    if not record:
        return None
    try:
        return Job.fetch(record["job_id"], connection=connection)
    except NoSuchJobError as exc:
        if record.get("state") == "submitted":
            raise IdempotencyExpired("Le suivi de ce lot a expiré; vérifiez l’imprimante et l’historique avant de créer une nouvelle file.") from exc
        return None


def enqueue_idempotent_background_task(task_path: str, task_kind: str, timeout: int, *,
                                       scope_key: str, request_id: str, fingerprint: str,
                                       task_args: tuple[object, ...] = ()) -> tuple[Job, bool]:
    """Enqueue once per user-scoped request ID, even after the job has finished."""
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise ValueError("Empreinte de requête invalide.")
    key = _idempotency_key(task_kind, scope_key, request_id)
    connection = redis_connection()
    existing = _read_idempotency_record(connection, key, fingerprint)
    if existing:
        try:
            return Job.fetch(existing["job_id"], connection=connection), True
        except NoSuchJobError as exc:
            if existing.get("state") == "submitted":
                raise IdempotencyExpired("Le suivi de ce lot a expiré; vérifiez l’imprimante et l’historique avant de créer une nouvelle file.") from exc

    lock_key = f"{key}:lock"
    lock_token = uuid4().hex
    if not connection.set(lock_key, lock_token, nx=True, ex=IDEMPOTENCY_LOCK_TTL):
        raise IdempotencyPending("La mise en file de ce lot est en cours; réessayez avec le même identifiant.")
    try:
        existing = _read_idempotency_record(connection, key, fingerprint)
        if existing:
            try:
                return Job.fetch(existing["job_id"], connection=connection), True
            except NoSuchJobError as exc:
                if existing.get("state") == "submitted":
                    raise IdempotencyExpired("Le suivi de ce lot a expiré; vérifiez l’imprimante et l’historique avant de créer une nouvelle file.") from exc
                job_id = existing["job_id"]
        else:
            job_id = uuid4().hex
            record = {"job_id": job_id, "fingerprint": fingerprint, "state": "reserved"}
            connection.set(key, json.dumps(record, separators=(",", ":")), ex=JOB_RETENTION_SECONDS)

        unique_key = hashlib.sha256(f"{scope_key}:{request_id}".encode("ascii")).hexdigest()[:32]
        job, already_active = enqueue_background_task(
            task_path, task_kind, timeout, unique_key=unique_key, task_args=task_args,
            job_id_override=job_id,
        )
        record = {"job_id": job.id, "fingerprint": fingerprint, "state": "submitted"}
        connection.set(key, json.dumps(record, separators=(",", ":")), ex=JOB_RETENTION_SECONDS)
        return job, already_active
    finally:
        connection.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
            1, lock_key, lock_token,
        )


def enqueue_background_task(task_path: str, task_kind: str, timeout: int, *, unique_key: str = "", task_args: tuple[object, ...] = (), job_id_override: str | None = None) -> tuple[Job, bool]:
    """Enqueue one known task per kind; repeated requests reuse the active job."""
    definition = BACKGROUND_TASKS.get(task_kind)
    if not definition or task_path != definition["task_path"]:
        raise ValueError("Type de tâche en arrière-plan non autorisé.")
    if unique_key and not re.fullmatch(r"[a-f0-9]{32}", unique_key):
        raise ValueError("Clé de tâche invalide.")
    if job_id_override is not None and not re.fullmatch(r"[a-f0-9]{32}", job_id_override):
        raise ValueError("Identifiant de tâche invalide.")
    connection = redis_connection()
    queue = background_queue(connection)
    active_key = f"radis:active-job:{task_kind}:{unique_key}" if unique_key else f"radis:active-job:{task_kind}"
    for _ in range(2):
        existing_id = connection.get(active_key)
        if existing_id:
            job_id = existing_id.decode("utf-8")
            try:
                existing = Job.fetch(job_id, connection=connection)
                status = existing.get_status(refresh=True)
                status_value = getattr(status, "value", str(status))
                if status_value in {"queued", "started", "deferred", "scheduled"}:
                    return existing, True
            except NoSuchJobError:
                pass
            connection.delete(active_key)

        job_id = job_id_override or uuid4().hex
        if not connection.set(active_key, job_id, nx=True, ex=ACTIVE_JOB_TTL):
            continue
        try:
            job = queue.enqueue(
                task_path,
                job_id=job_id,
                args=(job_id, active_key, *task_args),
                job_timeout=timeout,
                result_ttl=7 * 24 * 60 * 60,
                failure_ttl=JOB_RETENTION_SECONDS,
            )
            try:
                job.meta.update({
                    "task_kind": task_kind,
                    "task_label": definition["label"],
                    "queued_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })
                job.save_meta()
            except Exception:
                LOGGER.exception("Impossible d’enregistrer les métadonnées de la tâche %s", job.id)
            try:
                connection.zadd(JOB_HISTORY_KEY, {job.id: datetime.now(timezone.utc).timestamp()})
                connection.zremrangebyrank(JOB_HISTORY_KEY, 0, -(JOB_HISTORY_LIMIT + 1))
                connection.expire(JOB_HISTORY_KEY, JOB_RETENTION_SECONDS)
            except Exception:
                # Job execution must not fail because the optional history index is unavailable.
                LOGGER.exception("Impossible d’ajouter la tâche %s à l’historique Redis", job.id)
            return job, False
        except Exception:
            if connection.get(active_key) == job_id.encode("utf-8"):
                connection.delete(active_key)
            raise
    raise RuntimeError("Une tâche de même type vient d’être mise en file; réessayez dans un instant.")


def release_active_job(active_key: str, job_id: str) -> None:
    connection = redis_connection()
    connection.eval(
        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end",
        1,
        active_key,
        job_id,
    )


def background_job_status(job_id: str) -> dict[str, object] | None:
    connection = redis_connection()
    try:
        job = Job.fetch(job_id, connection=connection)
    except NoSuchJobError:
        return None
    return _serialize_job(job, refresh=True, include_result=True)


def background_job_history(limit: int = 30) -> list[dict[str, object]]:
    """Return recent jobs, including their current RQ status and safe error text."""
    connection = redis_connection()
    job_ids = connection.zrevrange(JOB_HISTORY_KEY, 0, max(0, min(limit, JOB_HISTORY_LIMIT) - 1))
    jobs: list[dict[str, object]] = []
    missing: list[bytes] = []
    for raw_id in job_ids:
        job_id = raw_id.decode("utf-8", errors="ignore")
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            missing.append(raw_id)
            continue
        try:
            job = Job.fetch(job_id, connection=connection)
        except NoSuchJobError:
            missing.append(raw_id)
            continue
        jobs.append(_serialize_job(job, refresh=True, include_result=False))
    if missing:
        connection.zrem(JOB_HISTORY_KEY, *missing)
    return jobs


def prune_resolved_job_history(task_kind: str, successful_job_id: str, result: object) -> int:
    """Hide older failed/partial jobs of this kind after a complete success.

    Successful history is retained. The Redis queue's own job records are left
    to expire according to their normal RQ retention settings.
    """
    if (task_kind not in BACKGROUND_TASKS or not isinstance(result, dict)
            or str(result.get("status") or "").lower() != "finished"
            or _result_indicates_problem(result)):
        return 0

    try:
        connection = redis_connection()
        successful_scope: set[str] | None = None
        if task_kind == "catalog-refresh":
            try:
                successful_job = Job.fetch(successful_job_id, connection=connection)
                if len(successful_job.args) > 2 and isinstance(successful_job.args[2], (list, tuple)):
                    successful_scope = {str(item) for item in successful_job.args[2]}
            except NoSuchJobError:
                return 0
        old_ids = connection.zrange(JOB_HISTORY_KEY, 0, -1)
        resolved: list[bytes] = []
        for raw_id in old_ids:
            old_id = raw_id.decode("utf-8", errors="ignore")
            if old_id == successful_job_id or not re.fullmatch(r"[a-f0-9]{32}", old_id):
                continue
            try:
                previous = Job.fetch(old_id, connection=connection)
            except NoSuchJobError:
                continue
            if str(previous.meta.get("task_kind") or "") != task_kind:
                continue
            if task_kind == "catalog-refresh" and successful_scope is not None:
                previous_scope = None
                if len(previous.args) > 2 and isinstance(previous.args[2], (list, tuple)):
                    previous_scope = {str(item) for item in previous.args[2]}
                # A scoped success can resolve a previous retry for the same
                # source set (or a subset), but cannot clear a full refresh or
                # a failure that covered additional catalogues.
                if previous_scope is None or not previous_scope.issubset(successful_scope):
                    continue
            status = _status_value(previous.get_status(refresh=True))
            previous_partial = status == "finished" and _result_indicates_problem(previous.result)
            if status in {"failed", "stopped", "canceled"} or previous_partial:
                resolved.append(raw_id)
        if resolved:
            connection.zrem(JOB_HISTORY_KEY, *resolved)
        return len(resolved)
    except Exception:
        # History cleanup is best effort; never turn a completed task into a failure.
        LOGGER.exception("Impossible de nettoyer l’historique des anciennes tâches %s", task_kind)
        return 0


def retry_background_job(job_id: str) -> tuple[Job, bool]:
    """Requeue only a failed or partially completed, known application task."""
    connection = redis_connection()
    try:
        previous = Job.fetch(job_id, connection=connection)
    except NoSuchJobError as exc:
        raise LookupError("Tâche introuvable ou expirée.") from exc
    status = _status_value(previous.get_status(refresh=True))
    result = previous.result if status == "finished" else None
    failed = status in {"failed", "stopped", "canceled"}
    partial = status == "finished" and _result_indicates_problem(result)
    if not (failed or partial):
        raise ValueError("Cette tâche n’est pas en échec et ne nécessite pas de relance.")

    task_kind = str(previous.meta.get("task_kind") or "")
    if task_kind not in {"catalog-refresh", "catalog-discovery", "document-migration"}:
        raise ValueError("Cette tâche doit être relancée depuis son écran de suivi.")
    if task_kind == "catalog-discovery" and isinstance(result, dict) and result.get("rate_limited"):
        try:
            delay = max(0, min(int(result.get("retry_after_seconds") or 0), 24 * 60 * 60))
            completed_at = previous.ended_at
            if completed_at and completed_at.tzinfo is None:
                completed_at = completed_at.replace(tzinfo=timezone.utc)
            if delay and completed_at and datetime.now(timezone.utc) < completed_at + timedelta(seconds=delay):
                raise ValueError("La boutique a demandé une pause. Attendez l’expiration de Retry-After avant de relancer cette recherche.")
        except (TypeError, ValueError):
            raise
    definition = BACKGROUND_TASKS.get(task_kind)
    if not definition or previous.func_name != definition["task_path"]:
        raise ValueError("Le type de cette tâche ne peut pas être relancé depuis l’interface.")
    task_args: tuple[object, ...] = ()
    if task_kind == "catalog-refresh" and len(previous.args) > 2:
        previous_ids = previous.args[2]
        if isinstance(previous_ids, (list, tuple)) and all(isinstance(item, str) for item in previous_ids):
            task_args = (list(previous_ids),)
            if len(previous.args) > 3 and isinstance(previous.args[3], bool):
                task_args += (previous.args[3],)
    elif task_kind == "catalog-discovery" and len(previous.args) > 2 and isinstance(previous.args[2], str):
        task_args = (previous.args[2],)
    unique_key = ""
    if task_kind == "catalog-discovery" and task_args and isinstance(task_args[0], str):
        unique_key = hashlib.sha256(task_args[0].casefold().encode("utf-8")).hexdigest()[:32]
    if unique_key or task_args:
        job, already_active = enqueue_background_task(
            str(definition["task_path"]), task_kind, int(definition["timeout"]),
            unique_key=unique_key, task_args=task_args
        )
    else:
        job, already_active = enqueue_background_task(
            str(definition["task_path"]), task_kind, int(definition["timeout"])
        )
    job.meta["retry_of"] = previous.id
    job.save_meta()
    return job, already_active


def _status_value(status: object) -> str:
    return str(getattr(status, "value", status))


def _iso(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat(timespec="seconds")
    return str(value)


def _safe_error(value: object) -> str | None:
    if not value:
        return None
    # RQ stores a full traceback: expose only the exception summary to admins.
    lines = [line.strip() for line in str(value).splitlines() if line.strip()]
    message = lines[-1] if lines else str(value).strip()
    message = re.sub(r"https?://[^\s'\"]+", lambda match: _redact_url(match.group(0)), message)
    message = re.sub(r"(?i)(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)[^\s,;]+", r"\1\2[masqué]", message)
    message = re.sub(r"(?i)(postgres(?:ql)?://[^:/\s]+:)[^@/\s]+@", r"\1[masqué]@", message)
    return message[:600] or None


def _redact_url(value: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "[paramètres masqués]" if parts.query else "", ""))
    except ValueError:
        return "[URL masquée]"


def _result_indicates_problem(result: object) -> bool:
    if not isinstance(result, dict):
        return False
    if str(result.get("status") or "").lower() in {"partial", "error", "failed", "uncertain"}:
        return True
    for key in ("failed_quotes", "failed_invoices", "errors"):
        if isinstance(result.get(key), list) and result[key]:
            return True
    try:
        if int(result.get("blocked_invoice_count", 0) or 0) > 0:
            return True
    except (TypeError, ValueError):
        return True
    return False


def _result_summary(result: object) -> dict[str, object] | None:
    if not isinstance(result, dict):
        return None
    summary: dict[str, object] = {}
    for key in ("status", "catalog_count", "candidate_count", "rate_limited_count", "retry_after_seconds", "updated_quote_count", "updated_invoice_count",
                "blocked_invoice_count", "quote_pdf_version", "invoice_pdf_version",
                "imported", "duplicates", "renumbered_lots", "skipped_unavailable", "filename",
                "accepted", "total", "remaining", "uncertain"):
        value = result.get(key)
        if isinstance(value, (str, int, float, bool)):
            summary[key] = value
    if result.get("error"):
        summary["error"] = _safe_error(result["error"])
    for key in ("failed_quotes", "failed_invoices", "errors"):
        value = result.get(key)
        if isinstance(value, list) and value:
            summary[key] = [_safe_error(item.get("error") if isinstance(item, dict) else item) for item in value[:5]]
            summary[f"{key}_count"] = len(value)
    for key in ("electricity_error", "currency_error"):
        if result.get(key):
            summary[key] = _safe_error(result[key])
    return summary or None


def _safe_result(value: object, key: str = "") -> object:
    """Redact exception text from task results before returning it over the API."""
    if isinstance(value, dict):
        return {str(child_key): _safe_result(child, str(child_key)) for child_key, child in value.items()}
    if isinstance(value, list):
        return [_safe_result(child, key) for child in value]
    normalized_key = key.lower()
    if isinstance(value, str) and (
        normalized_key in {"error", "errors", "last_error", "electricity_error", "currency_error"}
        or normalized_key.endswith("_error")
    ):
        return _safe_error(value)
    return value


def _serialize_job(job: Job, *, refresh: bool, include_result: bool) -> dict[str, object]:
    status = _status_value(job.get_status(refresh=refresh))
    result = job.result if status == "finished" else None
    error_source = getattr(job, "exc_info", None) if status == "failed" else None
    partial = status == "finished" and _result_indicates_problem(result)
    task_kind = str(job.meta.get("task_kind") or "")
    definition = BACKGROUND_TASKS.get(task_kind)
    retryable = bool(task_kind in {"catalog-refresh", "catalog-discovery", "document-migration"} and definition and job.func_name == definition["task_path"] and
                     (status in {"failed", "stopped", "canceled"} or partial))
    payload: dict[str, object] = {
        "job_id": job.id,
        "status": status,
        "task_kind": job.meta.get("task_kind", ""),
        "task_label": job.meta.get("task_label", job.func_name or "Tâche en arrière-plan"),
        "retry_of": job.meta.get("retry_of"),
        "progress": job.meta.get("progress"),
        "enqueued_at": _iso(getattr(job, "enqueued_at", None)) or job.meta.get("queued_at"),
        "started_at": _iso(getattr(job, "started_at", None)),
        "ended_at": _iso(getattr(job, "ended_at", None)),
        "retryable": retryable,
        "partial": partial,
        "error": _safe_error(error_source),
        "summary": _result_summary(result),
    }
    if include_result:
        payload["result"] = _safe_result(result)
    return payload

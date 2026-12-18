"""RQ-callable wrappers for long-running application work."""

from __future__ import annotations

from .jobs import prune_resolved_job_history, release_active_job


def refresh_sources_task(job_id: str, active_key: str, source_ids: list[str] | None = None,
                        refresh_shared: bool | None = None) -> dict[str, object]:
    from .main import refresh_sources

    try:
        result = refresh_sources(source_ids, refresh_shared)
        prune_resolved_job_history("catalog-refresh", job_id, result)
        return result
    finally:
        release_active_job(active_key, job_id)


def discover_catalogs_task(job_id: str, active_key: str, query: str) -> dict[str, object]:
    from .main import read_state
    from .sources import discover_catalog_sources

    try:
        configured = read_state(include_documents=False).get("catalog_sources", [])
        return discover_catalog_sources(query, configured if isinstance(configured, list) else [])
    except Exception as exc:
        return {"status": "partial", "query": query, "candidates": [], "candidate_count": 0,
                "rate_limited_count": 0, "rate_limited": False, "errors": [str(exc)[:500]]}
    finally:
        release_active_job(active_key, job_id)


def migrate_documents_task(job_id: str, active_key: str) -> dict[str, object]:
    from .main import migrate_existing_documents

    try:
        result = migrate_existing_documents()
        has_issues = bool(
            result.get("failed_quotes")
            or result.get("failed_invoices")
            or result.get("blocked_invoice_count")
            or result.get("unreadable_count")
        )
        result["status"] = "partial" if has_issues else "finished"
        prune_resolved_job_history("document-migration", job_id, result)
        return result
    finally:
        release_active_job(active_key, job_id)


def send_document_email_task(job_id: str, active_key: str, outbox_id: str) -> dict[str, object]:
    from .main import process_document_email

    try:
        return process_document_email(outbox_id)
    finally:
        release_active_job(active_key, job_id)


def import_stock_task(job_id: str, active_key: str, import_id: str, filename: str,
                      default_weight_g: float, price_currency: str, actor: str) -> dict[str, object]:
    from .main import process_stock_import

    try:
        return process_stock_import(import_id, filename, default_weight_g, price_currency, actor, job_id)
    finally:
        release_active_job(active_key, job_id)


def export_stock_task(job_id: str, active_key: str, export_id: str, export_format: str) -> dict[str, object]:
    from .main import process_stock_export

    try:
        return process_stock_export(export_id, export_format, job_id)
    finally:
        release_active_job(active_key, job_id)


def print_stock_labels_task(job_id: str, active_key: str, filament_ids: list[str], label_format: str) -> dict[str, object]:
    from .main import process_stock_label_print

    try:
        return process_stock_label_print(filament_ids, label_format, job_id)
    finally:
        release_active_job(active_key, job_id)

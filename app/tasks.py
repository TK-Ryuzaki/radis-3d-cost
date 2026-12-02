"""RQ-callable wrappers for long-running application work."""

from __future__ import annotations

from .jobs import prune_resolved_job_history, release_active_job


def refresh_sources_task(job_id: str, active_key: str) -> dict[str, object]:
    from .main import refresh_sources

    try:
        result = refresh_sources()
        prune_resolved_job_history("catalog-refresh", job_id, result)
        return result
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

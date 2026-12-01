from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from app import jobs

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-background-job-tests-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app.main import required_roles


class BackgroundJobTests(unittest.TestCase):
    def test_enqueue_rejects_task_paths_outside_the_fixed_allowlist(self) -> None:
        with self.assertRaises(ValueError):
            jobs.enqueue_background_task("os.system", "catalog-refresh", 60)

    def test_error_summary_redacts_passwords_and_url_query_strings(self) -> None:
        message = jobs._safe_error(
            "RuntimeError: password=verysecret at https://store.example/products?token=private"
        )
        self.assertIsNotNone(message)
        self.assertNotIn("verysecret", message or "")
        self.assertNotIn("private", message or "")
        self.assertIn("[masqué]", message or "")
        safe_result = jobs._safe_result({"errors": ["token=private"], "customer_name": "Private Customer"})
        self.assertNotIn("private", safe_result["errors"][0])
        self.assertEqual(safe_result["customer_name"], "Private Customer")

    def test_partial_refresh_result_is_marked_retryable(self) -> None:
        class FakeJob:
            id = "a" * 32
            func_name = jobs.BACKGROUND_TASKS["catalog-refresh"]["task_path"]
            meta = {"task_kind": "catalog-refresh", "task_label": "Refresh"}
            result = {"status": "partial", "catalog_count": 14, "errors": ["Source unavailable"]}
            exc_info = None
            enqueued_at = started_at = ended_at = None

            def get_status(self, refresh: bool = False) -> str:
                return "finished"

        data = jobs._serialize_job(FakeJob(), refresh=False, include_result=False)
        self.assertTrue(data["partial"])
        self.assertTrue(data["retryable"])
        self.assertEqual(data["summary"]["catalog_count"], 14)
        self.assertEqual(data["summary"]["errors"][0], "Source unavailable")

    def test_partially_completed_task_can_be_requeued_with_known_path(self) -> None:
        class FakeJob:
            id = "b" * 32
            func_name = jobs.BACKGROUND_TASKS["document-migration"]["task_path"]
            meta = {"task_kind": "document-migration"}
            result = {"status": "partial", "blocked_invoice_count": 1}
            saved_meta = False

            def get_status(self, refresh: bool = False) -> str:
                return "finished"

            def save_meta(self) -> None:
                self.saved_meta = True

        previous = FakeJob()
        queued = FakeJob()
        queued.id = "c" * 32
        queued.meta = {}
        with patch.object(jobs, "redis_connection", return_value=Mock()), \
             patch.object(jobs.Job, "fetch", return_value=previous), \
             patch.object(jobs, "enqueue_background_task", return_value=(queued, False)) as enqueue:
            result, already_active = jobs.retry_background_job(previous.id)
        enqueue.assert_called_once_with(
            jobs.BACKGROUND_TASKS["document-migration"]["task_path"],
            "document-migration",
            jobs.BACKGROUND_TASKS["document-migration"]["timeout"],
        )
        self.assertIs(result, queued)
        self.assertFalse(already_active)
        self.assertEqual(queued.meta["retry_of"], previous.id)
        self.assertTrue(queued.saved_meta)

    def test_successful_task_cannot_be_retried(self) -> None:
        class FakeJob:
            id = "d" * 32
            func_name = jobs.BACKGROUND_TASKS["catalog-refresh"]["task_path"]
            meta = {"task_kind": "catalog-refresh"}
            result = {"status": "finished", "catalog_count": 14, "errors": []}

            def get_status(self, refresh: bool = False) -> str:
                return "finished"

        with patch.object(jobs, "redis_connection", return_value=Mock()), \
             patch.object(jobs.Job, "fetch", return_value=FakeJob()), \
             patch.object(jobs, "enqueue_background_task") as enqueue:
            with self.assertRaises(ValueError):
                jobs.retry_background_job("d" * 32)
        enqueue.assert_not_called()

    def test_system_diagnostics_and_job_history_are_admin_only(self) -> None:
        self.assertEqual(required_roles("/api/system/health-check"), {"admin"})
        self.assertEqual(required_roles("/api/jobs"), {"admin"})
        self.assertEqual(required_roles("/api/jobs/" + "a" * 32 + "/retry"), {"admin"})


if __name__ == "__main__":
    unittest.main()

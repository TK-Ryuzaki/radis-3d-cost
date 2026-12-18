from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import jobs

_test_data_dir = tempfile.TemporaryDirectory(prefix="radis-stock-print-recovery-")
with patch.dict(os.environ, {"DATA_DIR": _test_data_dir.name}):
    from app import main


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        self.history: dict[str, float] = {}

    def get(self, key: str) -> bytes | None:
        return self.values.get(key)

    def set(self, key: str, value: object, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.values:
            return False
        self.values[key] = value if isinstance(value, bytes) else str(value).encode("utf-8")
        return True

    def delete(self, key: str) -> int:
        return int(self.values.pop(key, None) is not None)

    def eval(self, _script: str, _numkeys: int, key: str, token: str) -> int:
        if self.get(key) == token.encode("utf-8"):
            return self.delete(key)
        return 0

    def zadd(self, key: str, values: dict[str, float]) -> None:
        self.history.update(values)

    def zremrangebyrank(self, *_args: object) -> None:
        return None

    def expire(self, *_args: object) -> bool:
        return True


class FakeJob:
    def __init__(self, job_id: str, func_name: str, args: tuple[object, ...]) -> None:
        self.id = job_id
        self.func_name = func_name
        self.args = args
        self.meta: dict[str, object] = {}
        self.result = None
        self.exc_info = None
        self.enqueued_at = self.started_at = self.ended_at = None
        self.status = "queued"

    def get_status(self, refresh: bool = False) -> str:
        return self.status

    def save_meta(self) -> None:
        return None


class FakeQueue:
    def __init__(self, jobs_by_id: dict[str, FakeJob]) -> None:
        self.jobs_by_id = jobs_by_id
        self.enqueued: list[FakeJob] = []

    def enqueue(self, task_path: str, *, job_id: str, args: tuple[object, ...], **_kwargs: object) -> FakeJob:
        job = FakeJob(job_id, task_path, args)
        self.jobs_by_id[job_id] = job
        self.enqueued.append(job)
        return job


class FakeConnection:
    def __init__(self, ids: list[str]) -> None:
        self.ids = ids

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, _params: object = None) -> "FakeConnection":
        if query.startswith("SELECT id FROM radis_stock_filaments"):
            self.rows = [(item_id,) for item_id in self.ids]
        else:
            self.rows = [
                (item_id, "RADIS", "PLA", "Noir", "SKU-" + str(index), 750.0,
                 "Étagère A", "TEST-" + str(index))
                for index, item_id in enumerate(self.ids, start=1)
            ]
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class StockLabelPrintRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.redis = FakeRedis()
        self.jobs_by_id: dict[str, FakeJob] = {}
        self.queue = FakeQueue(self.jobs_by_id)
        self.ids = ["a" * 32, "b" * 32]
        self.payload = {"ids": self.ids, "format": "description", "request_id": "c" * 32}
        self.request = SimpleNamespace(state=SimpleNamespace(user={"username": "stock-operator"}))
        self.settings = {"stock_description_printer_enabled": True, "stock_description_printer_ip": "192.168.1.25"}

    def _patched_services(self):
        return (
            patch.object(jobs, "redis_connection", return_value=self.redis),
            patch.object(jobs, "background_queue", return_value=self.queue),
            patch.object(jobs.Job, "fetch", side_effect=self._fetch_job),
            patch.object(main, "read_state", return_value={"app_settings": self.settings}),
            patch.object(main, "connect_database", side_effect=lambda: FakeConnection(self.ids)),
        )

    def _fetch_job(self, job_id: str, connection: object = None) -> FakeJob:
        try:
            return self.jobs_by_id[job_id]
        except KeyError as exc:
            raise jobs.NoSuchJobError(job_id) from exc

    def test_lost_queue_response_reuses_original_job_and_sends_each_label_once(self) -> None:
        patches = self._patched_services()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            # The first response is intentionally discarded, as if the browser
            # lost its session or network connection after Redis accepted it.
            original_response = main.queue_stock_label_print(self.payload, self.request)
            original_job_id = original_response["job_id"]
            del original_response

            transmitted: list[object] = []
            with patch.object(main, "direct_filament_label_image", side_effect=lambda row, *_args: (row[0], "17x54")), \
                 patch.object(main, "send_direct_label_to_printer", side_effect=lambda image, *_args: transmitted.append(image)), \
                 patch.object(main, "update_job_progress"):
                result = main.process_stock_label_print(self.ids, "description", original_job_id)

            self.assertEqual(result["status"], "finished")
            self.assertEqual(result["accepted"], 2)
            self.assertEqual(transmitted, self.ids)

            original_job = self.jobs_by_id[original_job_id]
            original_job.status = "finished"
            original_job.result = result
            jobs.release_active_job(str(original_job.args[1]), original_job_id)

            # Retrying after the task already finished must still return its
            # durable idempotency record, even though its active-job key was
            # released by the worker.
            resumed_response = main.queue_stock_label_print(self.payload, self.request)
            self.assertEqual(resumed_response["job_id"], original_job_id)
            self.assertTrue(resumed_response["reused"])
            self.assertEqual(len(self.queue.enqueued), 1)
            self.assertEqual(transmitted, self.ids)

    def test_same_request_id_cannot_be_reused_for_a_different_batch(self) -> None:
        patches = self._patched_services()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            first = main.queue_stock_label_print(self.payload, self.request)
            changed = {**self.payload, "ids": [self.ids[1], "d" * 32]}
            with self.assertRaises(main.HTTPException) as raised:
                main.queue_stock_label_print(changed, self.request)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertEqual(len(self.queue.enqueued), 1)


if __name__ == "__main__":
    unittest.main()

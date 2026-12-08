from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from document_processor.table_models import ExtractedTable
from knowledge_base.models import ChunkingConfig
from knowledge_base.storage import SQLiteStore
from structured_processing.bailian import StructureServiceError
from structured_processing.models import PageTable, PageTablesPayload
from structured_processing.service import TableStructureService


class VisionFixture:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.timeouts = []

    def extract_page_tables(self, image_data_url, *, model, timeout_seconds):
        assert image_data_url.startswith("data:image/jpeg;base64,")
        self.timeouts.append(timeout_seconds)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7}


def page_table(value):
    return PageTablesPayload(
        outcome="tables",
        tables=[PageTable(title="Sample", headers=["Metric", "Input"], rows=[[value, "reference"]])],
    )


class StructureCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.data_dir = Path(self.directory.name)
        self.store = SQLiteStore(self.data_dir / "metadata.db")

    def _create_document(self, extension, *, page_count=None):
        path = self.data_dir / f"source{extension}"
        if extension == ".tiff":
            with Image.new("RGB", (40, 40), "white") as first, Image.new("RGB", (40, 40), "red") as second:
                first.save(path, save_all=True, append_images=[second])
        self.store.create_document(
            "doc", "digest", "fingerprint", path.name, extension, 100, str(path),
            ChunkingConfig(), "test-embedder",
        )
        self.store.complete_parse("doc", extracted_text="", ocr_used=False, page_count=page_count)

    def _service(self, client, **options):
        def enqueue(job_id, document_id, template_id, table_ids, model):
            self.store.enqueue_task("structure", job_id, document_id, max_attempts=1)

        return TableStructureService(self.store, None, client, enqueue=enqueue, **options)

    def _run_submission(self, service, job_id):
        task = self.store.claim_next_task()
        self.assertIsNotNone(task)
        self.assertEqual(task["entity_id"], job_id)
        job = self.store.get_structure_job(job_id)
        service.run_persisted(job_id, "doc", job["template_id"], job["table_ids"], job["model"])
        self.store.complete_task(task["id"])
        return self.store.get_structure_job(job_id)

    def test_native_generic_keeps_dynamic_columns_without_cloud(self):
        self._create_document(".xlsx")
        [table_id] = self.store.replace_document_tables("doc", (ExtractedTable(
            name="Expenses",
            rows=(("City", "Cost", "Cost"), ("London", "5", "8"), ("Paris", "7")),
            locator={"sheet": "Expenses"},
        ),))
        service = self._service(VisionFixture([]))
        self.assertFalse(service.requires_cloud("doc", None, [table_id]))
        submission = service.submit("doc", None, [table_id], "qwen3.7-plus")
        job = self._run_submission(service, submission["job_id"])
        self.assertEqual((job["status"], job["record_count"], job["completed_steps"]), ("completed", 2, 1))
        records = self.store.get_all_structured_records(job["id"])
        self.assertEqual(records[0]["labels"], {"column_1": "City", "column_2": "Cost", "column_3": "Cost"})
        self.assertEqual(list(records[1]["data"].values()), ["Paris", "7", None])
        self.assertEqual(records[0]["locator"]["sheet"], "Expenses")
        self.assertEqual(job["total_tokens"], 0)

    def test_manual_resume_uses_checkpoints_and_preserves_usage(self):
        self._create_document(".tiff", page_count=2)
        client = VisionFixture([
            page_table("Reference"),
            StructureServiceError("BAILIAN_INVALID_RESPONSE", "Invalid reply", usage={
                "prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5,
            }, request_id="req-test"),
            page_table("Response"),
        ])
        service = self._service(client)
        self.assertTrue(service.requires_cloud("doc", None, [], page_numbers=[1, 2]))
        job_id = service.submit("doc", None, [], "qwen3.7-plus", page_numbers=[2, 1, 2])["job_id"]
        task = self.store.claim_next_task()
        with self.assertRaises(StructureServiceError):
            service.run_persisted(job_id, "doc", None, [], "qwen3.7-plus")
        failed = self.store.get_structure_job(job_id)
        self.assertEqual(failed["page_numbers"], [1, 2])
        self.assertEqual((failed["status"], failed["completed_steps"], failed["failed_page"]), ("failed", 1, 2))
        self.assertEqual((failed["total_tokens"], failed["last_request_id"]), (12, "req-test"))
        with self.assertRaises(ValueError):
            service.resume(job_id)
        original_id = self.store.get_all_structured_records(job_id)[0]["id"]
        self.store.fail_or_retry_task(task["id"], "Invalid reply", retryable=False)
        self.store = SQLiteStore(self.store.path)
        service = self._service(client)
        service.resume(job_id)
        with self.assertRaises(ValueError):
            service.resume(job_id)
        resumed = self._run_submission(service, job_id)
        self.assertEqual((resumed["status"], resumed["completed_steps"], resumed["total_tokens"]), ("completed", 2, 19))
        self.assertEqual(len(client.timeouts), 3)
        records = self.store.get_all_structured_records(job_id)
        self.assertEqual(records[0]["id"], original_id)
        self.assertEqual([item["locator"]["page"] for item in records], [1, 2])

    def test_job_deadline_prevents_sending_second_page(self):
        self._create_document(".tiff", page_count=2)
        client = VisionFixture([page_table("Reference")])
        service = self._service(client, job_timeout_seconds=4, page_timeout_seconds=10)
        job_id = service.submit("doc", None, [], "qwen3.7-plus", page_numbers=[1, 2])["job_id"]
        with patch("structured_processing.service.monotonic", side_effect=[0, 0, 0, 0, 5]):
            with self.assertRaisesRegex(StructureServiceError, "总时限"):
                self._run_submission(service, job_id)
        job = self.store.get_structure_job(job_id)
        self.assertEqual((job["error_code"], job["completed_steps"], job["failed_page"]), ("STRUCTURE_TIMEOUT", 1, 2))
        self.assertEqual(client.timeouts, [4])

    def test_no_table_is_success_while_unreadable_is_distinct_failure(self):
        self._create_document(".tiff", page_count=2)
        service = self._service(VisionFixture([
            PageTablesPayload(outcome="no_table", tables=[]),
            PageTablesPayload(outcome="unreadable", tables=[]),
        ]))
        first_id = service.submit("doc", None, [], "qwen3.7-plus", page_numbers=[1])["job_id"]
        no_table = self._run_submission(service, first_id)
        self.assertEqual((no_table["status"], no_table["record_count"]), ("completed", 0))
        second_id = service.submit("doc", None, [], "qwen3.7-plus", page_numbers=[2])["job_id"]
        with self.assertRaises(StructureServiceError):
            self._run_submission(service, second_id)
        unreadable = self.store.get_structure_job(second_id)
        self.assertEqual((unreadable["status"], unreadable["error_code"]), ("failed", "STRUCTURE_PAGE_UNREADABLE"))
        self.assertEqual(unreadable["total_tokens"], 7)
        self.assertFalse(unreadable["resumable"])

    def test_render_timeout_records_failed_page_before_cloud_call(self):
        self._create_document(".tiff", page_count=2)
        client = VisionFixture([])
        service = self._service(client)
        job_id = service.submit("doc", None, [], "qwen3.7-plus", page_numbers=[2])["job_id"]
        with patch("structured_processing.service.subprocess.run", side_effect=TimeoutExpired("render", 1)):
            with self.assertRaisesRegex(StructureServiceError, "渲染超过时限"):
                self._run_submission(service, job_id)
        job = self.store.get_structure_job(job_id)
        self.assertEqual((job["error_code"], job["failed_page"]), ("STRUCTURE_IMAGE_TIMEOUT", 2))
        self.assertEqual(client.timeouts, [])


if __name__ == "__main__":
    unittest.main()

from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from uuid import uuid4

from knowledge_base.models import ChunkingConfig
from knowledge_base.service import KnowledgeBaseService
from tests.test_knowledge_base import FakeEmbedder, FakeVectorStore


class InterruptibleVectorStore(FakeVectorStore):
    rejected_document = None

    def upsert(self, collection, chunks, vectors, metadata, filename):
        if chunks[0].document_id == self.rejected_document:
            super().upsert(collection, chunks[:1], vectors[:1], metadata, filename)
            raise RuntimeError("simulated interrupted upsert")
        super().upsert(collection, chunks, vectors, metadata, filename)


class TableIndexTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.vector_store = InterruptibleVectorStore()
        self.service = KnowledgeBaseService(
            Path(self.directory.name), embedder=FakeEmbedder(), vector_store=self.vector_store,
        )
        self.addCleanup(self.directory.cleanup)
        self.addCleanup(self.service.close)

    def wait(self, job_id, *, terminal=("completed", "failed")):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            job = self.service.store.get_job(job_id)
            if job and job["status"] in terminal:
                return job
            sleep(0.025)
        self.fail(f"job took too long: {job}")

    def source_with_body(self):
        source = self.service.submit_parse(
            "项目验收后十日内付款。".encode(), "mixed.txt", {},
        )
        self.assertEqual(self.wait(source["job_id"])["status"], "completed")
        return source["document_id"]

    def finish_structure(self, document_id, records):
        # Replay the validated records locally. This test exercises publication, not the provider.
        store = self.service.store
        template = store.create_structure_template("表格索引实测", "", [
            {"field_key": "scenario", "display_name": "使用场景", "value_type": "text"},
        ])
        job_id = str(uuid4())
        store.create_structure_job(job_id, document_id, template["id"], "test-vision", [])
        store.set_structure_job_running(job_id)
        store.plan_structure_steps(job_id, 1)
        store.checkpoint_structure_step(job_id, "page:1", 1, "tables", records, {}, 0)
        store.finish_structure_job(job_id)
        return job_id

    @staticmethod
    def row(position, scenario, inputs):
        return {
            "source_row": position,
            "data": {"scenario": scenario, "inputs": inputs},
            "labels": {"scenario": "使用场景", "inputs": "需要的输入"},
            "locator": {"page": 1, "table": 1, "row": position},
        }

    def test_snapshot_indexes_each_row_and_keeps_body(self):
        source_id = self.source_with_body()
        job_id = self.finish_structure(source_id, [
            self.row(1, "有参考答案时", "user_input + retrieved_contexts + reference"),
            self.row(2, "无参考答案时", "user_input + retrieved_contexts + response"),
        ])
        published = self.service.submit_table_index(job_id)
        self.assertEqual(self.wait(published["job_id"])["status"], "completed")
        repeated = self.service.submit_table_index(job_id)
        self.assertEqual(repeated["job_id"], published["job_id"])
        self.assertTrue(repeated["deduplicated"])
        for query, expected, row in [("有参考答案", "+ reference", 1), ("无参考答案", "+ response", 2)]:
            hit, = self.service.search(query, top_k=1)
            self.assertIn(expected, hit["text"])
            self.assertEqual(hit["locator"]["row"], row)
            self.assertEqual(hit["locator"]["page"], 1)
        rows = self.service.store.get_chunks(published["document_id"])
        self.assertEqual(len(rows), 3)
        self.assertTrue(any("十日内付款" in row["text"] for row in rows))

    def test_partial_upsert_cannot_hide_published_index(self):
        source_id = self.source_with_body()
        self.service.preview_chunks(source_id, ChunkingConfig())
        original = self.service.submit_index(source_id)
        self.assertEqual(self.wait(original["job_id"])["status"], "completed")
        structure_id = self.finish_structure(source_id, [self.row(1, "有参考答案", "reference")])

        # Stop only the local worker so the partial-write failure is deterministic.
        self.service.runner.shutdown()
        publication = self.service.submit_table_index(structure_id)
        self.vector_store.rejected_document = publication["document_id"]
        task = self.service.store.claim_next_task(("table_index",))
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.service._run_table_index(task)
        self.assertTrue(self.service.store.get_document(source_id)["is_family_active"])
        self.assertEqual(self.service.search("付款", top_k=1)[0]["document_id"], source_id)
        self.assertEqual(self.service.search("reference", document_ids=[publication["document_id"]]), [])

        self.vector_store.rejected_document = None
        self.service._run_table_index(task)
        self.assertTrue(self.service.store.get_document(publication["document_id"])["is_family_active"])
        new_points = [p for p in self.vector_store.points.values()
                      if p["payload"]["document_id"] == publication["document_id"]]
        self.assertEqual(len(new_points), 2)
        self.service.store.activate_document_version(source_id)
        self.assertEqual(self.service.search("付款", top_k=1)[0]["document_id"], source_id)

    def test_indexes_more_than_preview_limit(self):
        source_id = self.source_with_body()
        job_id = self.finish_structure(source_id, [
            self.row(number, f"记录{number}", f"col{number}") for number in range(1, 207)
        ])
        publication = self.service.submit_table_index(job_id)
        self.assertEqual(self.wait(publication["job_id"])["status"], "completed")
        document_id = publication["document_id"]
        self.assertEqual(self.service.store.get_document(document_id)["chunk_count"], 207)
        self.assertEqual(len([p for p in self.vector_store.points.values()
                              if p["payload"]["document_id"] == document_id]), 207)

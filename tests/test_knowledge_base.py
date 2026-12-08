from __future__ import annotations

import math
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from knowledge_base.chunking import create_chunks, structural_units
from knowledge_base.models import ChunkMethod, ChunkingConfig
from knowledge_base.service import KnowledgeBaseService
from knowledge_base.storage import SQLiteStore
from web_app.app import app


class FakeEmbedder:
    model_name = "test/embedding"
    dimension = 4

    def encode_tokens(self, text: str) -> list[int]:
        return [ord(character) for character in text]

    def decode_tokens(self, tokens) -> str:
        return "".join(chr(token) for token in tokens)

    def encode_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            raw = [
                float(sum(ord(char) for char in text) % 101 + 1),
                float(len(text) % 97 + 1),
                float(text.count("合同") + 1),
                float(text.count("付款") + 1),
            ]
            norm = math.sqrt(sum(value * value for value in raw))
            vectors.append([value / norm for value in raw])
        return vectors

    def encode_query(self, query: str) -> list[float]:
        return self.encode_documents([query])[0]


class FakeVectorStore:
    def __init__(self) -> None:
        self.points = {}

    @staticmethod
    def collection_name(model_name: str, dimension: int) -> str:
        return "test_collection"

    def ensure_collection(self, collection: str, dimension: int) -> None:
        self.collection = collection
        self.dimension = dimension

    def upsert(self, collection, chunks, vectors, metadata, filename) -> None:
        for chunk, vector in zip(chunks, vectors):
            self.points[chunk.id] = {
                "vector": vector,
                "payload": {
                    "document_id": chunk.document_id,
                    "metadata": dict(metadata),
                    "filename": filename,
                },
            }

    def update_metadata(self, collection, document_id, metadata) -> None:
        for point in self.points.values():
            if point["payload"]["document_id"] == document_id:
                point["payload"]["metadata"] = dict(metadata)

    def search(self, collection, vector, top_k, score_threshold, document_ids, metadata_filters):
        hits = []
        for chunk_id, point in self.points.items():
            payload = point["payload"]
            if document_ids and payload["document_id"] not in document_ids:
                continue
            if metadata_filters and any(payload["metadata"].get(key) != value for key, value in metadata_filters.items()):
                continue
            score = sum(a * b for a, b in zip(vector, point["vector"]))
            if score_threshold is None or score >= score_threshold:
                hits.append({"id": chunk_id, "score": score, "payload": payload})
        return sorted(hits, key=lambda item: item["score"], reverse=True)[:top_k]


class ChunkingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.embedder = FakeEmbedder()
        self.text = (
            "--- 第 1 页 ---\n第一章 合同说明。付款应在验收后十五日内完成。" * 4
            + "\n\n--- 第 2 页 ---（OCR）\n第二章 交付要求。扫描件文字也需要建立索引。" * 4
        )

    def test_structural_units_keep_page_and_ocr_location(self) -> None:
        units = structural_units(self.text)
        self.assertEqual(units[0].locator["page"], 1)
        self.assertEqual(units[1].locator["page"], 2)
        self.assertTrue(units[1].locator["ocr"])

    def test_all_chunking_methods_are_bounded_and_stable(self) -> None:
        for method in ChunkMethod:
            config = ChunkingConfig(method=method, chunk_size=80, overlap=10)
            first = create_chunks("document-1", self.text, config, self.embedder)
            second = create_chunks("document-1", self.text, config, self.embedder)
            self.assertTrue(first, method)
            self.assertEqual([item.id for item in first], [item.id for item in second])
            self.assertTrue(all(item.token_count <= 80 for item in first), method)

    def test_table_chunking_repeats_header_and_keeps_row_locations(self) -> None:
        text = "--- 工作表：订单 ---\n编号\t客户\t金额\n1\t甲公司\t100\n2\t乙公司\t200\n3\t丙公司\t300"
        chunks = create_chunks(
            "table-document", text,
            ChunkingConfig(method=ChunkMethod.TABLE, chunk_size=80, overlap=0),
            self.embedder,
        )
        self.assertTrue(chunks)
        self.assertTrue(all(item.text.startswith("编号\t客户\t金额") for item in chunks))
        self.assertTrue(all("row_start" in item.locator for item in chunks))


class KnowledgeBaseServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.vector_store = FakeVectorStore()
        self.service = KnowledgeBaseService(
            Path(self.temp_dir.name),
            embedder=FakeEmbedder(),
            vector_store=self.vector_store,
        )

    def tearDown(self) -> None:
        self.service.executor.shutdown(wait=True)
        self.temp_dir.cleanup()

    def wait_for_job(self, job_id: str) -> dict:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            job = self.service.store.get_job(job_id)
            if job and job["status"] in {"completed", "failed"}:
                return job
            sleep(0.02)
        self.fail("后台索引任务超时")

    def test_metadata_template_defaults_index_search_and_deduplication(self) -> None:
        field = self.service.store.create_metadata_field(
            "department", "所属部门", "text", '"法务部"', False
        )
        self.assertEqual(field["default_value"], "法务部")
        config = ChunkingConfig(method=ChunkMethod.SMART, chunk_size=80, overlap=10)
        data = "合同付款条件。验收后十五日内完成付款。".encode()

        submitted = self.service.submit(data, "合同.txt", config, {})
        job = self.wait_for_job(submitted["job_id"])
        self.assertEqual(job["status"], "completed", job)
        document = self.service.store.get_document(submitted["document_id"])
        self.assertEqual(document["metadata"]["department"], "法务部")
        self.assertEqual(self.service.default_chunking().method, ChunkMethod.SMART)

        hits = self.service.search(
            "付款条件", document_ids=[submitted["document_id"]],
            metadata_filters={"department": "法务部"},
        )
        self.assertTrue(hits)
        self.assertIn("付款", hits[0]["text"])

        duplicate = self.service.submit(data, "合同.txt", config, {"department": "业务部"})
        self.assertTrue(duplicate["deduplicated"])
        self.assertEqual(duplicate["document_id"], submitted["document_id"])
        self.assertEqual(
            self.service.store.get_document(submitted["document_id"])["metadata"]["department"],
            "业务部",
        )

    def test_invalid_signature_is_quarantined_without_retry(self) -> None:
        submitted = self.service.submit_parse(b"not-a-pdf", "forged.pdf", {})
        job = self.wait_for_job(submitted["job_id"])
        document = self.service.store.get_document(submitted["document_id"])
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)
        self.assertFalse(job["recoverable"])
        self.assertEqual(document["inspection_status"], "quarantined")
        self.assertEqual(Path(document["source_path"]).parent.name, "quarantine")

    def test_same_source_with_different_pipeline_keeps_related_versions(self) -> None:
        data = "同一原件需要比较不同切分策略。".encode()
        first = self.service.submit(
            data, "versioned.txt",
            ChunkingConfig(method=ChunkMethod.SMART, chunk_size=80, overlap=10), {},
        )
        second = self.service.submit(
            data, "versioned.txt",
            ChunkingConfig(method=ChunkMethod.FIXED, chunk_size=80, overlap=5), {},
        )
        self.assertEqual(self.wait_for_job(first["job_id"])["status"], "completed")
        self.assertEqual(self.wait_for_job(second["job_id"])["status"], "completed")
        self.assertNotEqual(first["document_id"], second["document_id"])
        first_doc = self.service.store.get_document(first["document_id"])
        second_doc = self.service.store.get_document(second["document_id"])
        self.assertEqual(first_doc["document_family_id"], second_doc["document_family_id"])
        self.assertFalse(first_doc["is_family_active"])
        self.assertTrue(second_doc["is_family_active"])
        lineage = self.service.store.get_document_lineage(first["document_id"])
        self.assertEqual(len(lineage["related_documents"]), 2)
        default_hits = self.service.search("原件")
        self.assertTrue(default_hits)
        self.assertTrue(all(item["document_id"] == second["document_id"] for item in default_hits))
        self.service.store.activate_document_version(first["document_id"])
        rolled_back_hits = self.service.search("原件")
        self.assertTrue(rolled_back_hits)
        self.assertTrue(all(item["document_id"] == first["document_id"] for item in rolled_back_hits))

    def test_artifact_hash_matches_persisted_bytes(self) -> None:
        submitted = self.service.submit_parse("第一行\n第二行".encode(), "hash.txt", {})
        self.assertEqual(self.wait_for_job(submitted["job_id"])["status"], "completed")
        lineage = self.service.store.get_document_lineage(submitted["document_id"])
        artifact = next(
            item for item in lineage["artifacts"]
            if item["artifact_kind"] == "extracted_text"
        )
        persisted = Path(artifact["storage_path"]).read_bytes()
        self.assertEqual(artifact["content_sha256"], sha256(persisted).hexdigest())

    def test_sqlite_task_is_recovered_after_restart(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.db"
            store = SQLiteStore(path)
            store.create_document(
                "recover-doc", "recover-digest", "recover-fingerprint", "recover.txt", ".txt",
                4, str(Path(directory) / "recover.txt"), ChunkingConfig(), "test/embedding",
            )
            store.create_job("recover-job", "recover-doc")
            store.enqueue_task("parse", "recover-job", "recover-doc", {"filename": "recover.txt"})
            first = store.claim_next_task()
            self.assertEqual(first["status"], "running")

            restarted = SQLiteStore(path)
            recovered = restarted.claim_next_task()
            self.assertEqual(recovered["entity_id"], "recover-job")
            self.assertEqual(recovered["attempt_count"], 2)

    def test_cloud_task_is_not_replayed_after_ambiguous_restart(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.db"
            store = SQLiteStore(path)
            store.create_document(
                "cloud-doc", "cloud-digest", "cloud-fingerprint", "cloud.txt", ".txt",
                4, str(Path(directory) / "cloud.txt"), ChunkingConfig(), "test/embedding",
            )
            store.complete_parse(
                "cloud-doc", extracted_text="OCR 内容", ocr_used=True, page_count=1,
            )
            store.create_ocr_review("cloud-review", "cloud-doc", "qwen-plus")
            store.set_ocr_review_running("cloud-review")
            store.enqueue_task(
                "ocr_review", "cloud-review", "cloud-doc", {"model": "qwen-plus"},
                max_attempts=1,
            )
            claimed = store.claim_next_task()
            self.assertEqual(claimed["status"], "running")

            restarted = SQLiteStore(path)
            self.assertIsNone(restarted.claim_next_task())
            task = restarted.get_task_for_entity("cloud-review")
            review = restarted.get_ocr_review("cloud-review")
            self.assertEqual(task["status"], "failed")
            self.assertEqual(review["error_code"], "SERVICE_RESTARTED_AMBIGUOUS")


class KnowledgeBaseApiFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.service = KnowledgeBaseService(
            Path(self.temp_dir.name), embedder=FakeEmbedder(), vector_store=FakeVectorStore()
        )
        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.service.close()
        self.temp_dir.cleanup()

    def test_metadata_index_progress_chunks_and_search_api(self) -> None:
        with mock.patch("web_app.api.knowledge_routes.service", self.service):
            field = self.client.post("/api/v1/metadata-fields", json={
                "field_key": "customer", "display_name": "客户", "value_type": "text",
                "default_value": "客户A", "required": True,
            })
            self.assertEqual(field.status_code, 201, field.text)

            indexed = self.client.post(
                "/api/v1/documents/index",
                files={"file": ("合同.txt", "合同约定十五日内付款。".encode(), "text/plain")},
                data={
                    "chunking": '{"method":"smart_structure","chunk_size":80,"overlap":10}',
                    "metadata": "{}",
                },
            )
            self.assertEqual(indexed.status_code, 202, indexed.text)
            payload = indexed.json()
            deadline = monotonic() + 5
            while monotonic() < deadline:
                job = self.client.get(f"/api/v1/jobs/{payload['job_id']}").json()
                if job["status"] in {"completed", "failed"}:
                    break
                sleep(0.02)
            self.assertEqual(job["status"], "completed", job)

            detail = self.client.get(f"/api/v1/documents/{payload['document_id']}")
            chunks = self.client.get(f"/api/v1/documents/{payload['document_id']}/chunks")
            search = self.client.post("/api/v1/search", json={
                "query": "付款时间", "document_ids": [payload["document_id"]],
                "metadata_filters": {"customer": "客户A"},
            })
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["metadata"]["customer"], "客户A")
            self.assertTrue(chunks.json()["items"])
            self.assertTrue(search.json()["hits"])

    def test_parse_preview_then_index_flow(self) -> None:
        with mock.patch("web_app.api.knowledge_routes.service", self.service):
            parsed = self.client.post(
                "/api/v1/documents",
                files={"file": ("说明.txt", "第一段。第二段。第三段。".encode(), "text/plain")},
                data={"metadata": "{}"},
            )
            self.assertEqual(parsed.status_code, 202, parsed.text)
            submitted = parsed.json()
            parse_job = self._wait_api_job(submitted["job_id"])
            self.assertEqual(parse_job["stage"], "PARSED")

            detail = self.client.get(f"/api/v1/documents/{submitted['document_id']}").json()
            self.assertEqual(detail["status"], "parsed")
            self.assertIn("第二段", detail["extracted_text"])

            recommendation = self.client.get(
                f"/api/v1/documents/{submitted['document_id']}/chunking-recommendation"
            )
            self.assertEqual(recommendation.status_code, 200, recommendation.text)
            self.assertTrue(recommendation.json()["editable"])

            preview = self.client.post(
                f"/api/v1/documents/{submitted['document_id']}/chunks/preview",
                json={"method": "smart_structure", "chunk_size": 80, "overlap": 10},
            )
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertTrue(preview.json()["items"])
            self.assertEqual(preview.json()["provider"], "local")

            indexed = self.client.post(f"/api/v1/documents/{submitted['document_id']}/indexes")
            self.assertEqual(indexed.status_code, 202, indexed.text)
            index_job = self._wait_api_job(indexed.json()["job_id"])
            self.assertEqual(index_job["status"], "completed", index_job)
            self.assertEqual(
                self.client.get(f"/api/v1/documents/{submitted['document_id']}").json()["status"],
                "completed",
            )
            lineage = self.client.get(f"/api/v1/documents/{submitted['document_id']}/lineage")
            self.assertEqual(lineage.status_code, 200, lineage.text)
            self.assertTrue(lineage.json()["document_versions"])
            self.assertTrue(lineage.json()["chunk_versions"])
            self.assertTrue(lineage.json()["index_versions"])

    def test_structured_table_api_pagination_and_cloud_confirmation(self) -> None:
        with mock.patch("web_app.api.knowledge_routes.service", self.service), \
             mock.patch("web_app.api.structured_routes.service", self.service):
            parsed = self.client.post(
                "/api/v1/documents",
                files={"file": ("sales.csv", "客户,金额\n甲公司,100\n乙公司,200".encode(), "text/csv")},
                data={"metadata": "{}"},
            )
            self.assertEqual(parsed.status_code, 202, parsed.text)
            submitted = parsed.json()
            self.assertEqual(self._wait_api_job(submitted["job_id"])["status"], "completed")

            recommendation = self.client.get(
                f"/api/v1/documents/{submitted['document_id']}/chunking-recommendation"
            ).json()
            self.assertEqual(recommendation["recommended"]["method"], "table_aware")

            tables = self.client.get(
                f"/api/v1/documents/{submitted['document_id']}/tables?page=1&page_size=1"
            )
            self.assertEqual(tables.status_code, 200, tables.text)
            self.assertEqual(tables.json()["total"], 1)
            table_id = tables.json()["items"][0]["id"]
            rows = self.client.get(f"/api/v1/tables/{table_id}/rows?page=2&page_size=2")
            self.assertEqual(rows.status_code, 200, rows.text)
            self.assertEqual(rows.json()["total_pages"], 2)

            template = self.client.post("/api/v1/structure-templates", json={
                "name": "API销售模板", "fields": [
                    {"field_key": "customer", "display_name": "客户", "value_type": "text"},
                    {"field_key": "amount", "display_name": "金额", "value_type": "amount"},
                ],
            })
            self.assertEqual(template.status_code, 201, template.text)
            blocked = self.client.post(
                f"/api/v1/documents/{submitted['document_id']}/structure-jobs",
                json={"template_id": template.json()["id"], "table_ids": [table_id],
                      "model": "qwen3.7-plus", "cloud_processing_confirmed": False},
            )
            self.assertEqual(blocked.status_code, 422)
            self.assertEqual(blocked.json()["error"]["code"], "CLOUD_CONFIRMATION_REQUIRED")

    def _wait_api_job(self, job_id: str) -> dict:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            job = self.client.get(f"/api/v1/jobs/{job_id}").json()
            if job["status"] in {"completed", "failed"}:
                return job
            sleep(0.02)
        self.fail("后台任务超时")


if __name__ == "__main__":
    unittest.main()

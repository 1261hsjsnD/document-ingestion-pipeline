from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from knowledge_base.embeddings import SentenceTransformerEmbedder
from knowledge_base.models import ChunkMethod, ChunkingConfig
from knowledge_base.service import KnowledgeBaseService


@unittest.skipUnless(
    os.environ.get("DOCUMENT_PROCESSOR_REAL_VECTOR_TEST") == "1",
    "仅在显式启用时加载真实嵌入模型",
)
class RealVectorIntegrationTests(unittest.TestCase):
    def test_real_bge_and_qdrant_pipeline(self) -> None:
        model_path = Path("data/models/bge-small-zh-v1.5").resolve()
        self.assertTrue(model_path.is_dir())
        with TemporaryDirectory() as directory:
            service = KnowledgeBaseService(
                Path(directory),
                embedder=SentenceTransformerEmbedder(model_path=str(model_path)),
            )
            try:
                submitted = service.submit_parse(
                    "合同约定，项目验收完成后十五个工作日内支付全部款项。".encode(),
                    "真实向量测试.txt",
                    {},
                )
                deadline = monotonic() + 120
                while monotonic() < deadline:
                    job = service.store.get_job(submitted["job_id"])
                    if job and job["status"] in {"completed", "failed"}:
                        break
                    sleep(0.1)
                self.assertEqual(job["status"], "completed", job)
                service.preview_chunks(
                    submitted["document_id"],
                    ChunkingConfig(method=ChunkMethod.SMART, chunk_size=180, overlap=30),
                )
                indexing = service.submit_index(submitted["document_id"])
                deadline = monotonic() + 120
                while monotonic() < deadline:
                    job = service.store.get_job(indexing["job_id"])
                    if job and job["status"] in {"completed", "failed"}:
                        break
                    sleep(0.1)
                self.assertEqual(job["status"], "completed", job)
                hits = service.search("什么时候付款？", document_ids=[submitted["document_id"]])
                self.assertTrue(hits)
                self.assertIn("十五个工作日", hits[0]["text"])
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()

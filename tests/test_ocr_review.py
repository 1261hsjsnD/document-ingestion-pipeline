from __future__ import annotations

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

import httpx
from fastapi.testclient import TestClient

from document_processor.models import ExtractionResult
from knowledge_base.models import ChunkingConfig
from knowledge_base.ocr_review import BailianOcrReviewer, ReviewServiceError
from knowledge_base.review_models import ReviewIssue, ReviewResult
from knowledge_base.service import KnowledgeBaseService
from web_app.app import app


class _Embedder:
    model_name = "test/embedding"
    dimension = 2

    def encode_tokens(self, text):
        return [ord(char) for char in text]

    def decode_tokens(self, tokens):
        return "".join(chr(token) for token in tokens)

    def encode_documents(self, texts):
        result = []
        for text in texts:
            raw = [float(len(text) + 1), 1.0]
            norm = math.sqrt(sum(value * value for value in raw))
            result.append([value / norm for value in raw])
        return result

    def encode_query(self, text):
        return self.encode_documents([text])[0]


class _VectorStore:
    @staticmethod
    def collection_name(model_name, dimension):
        return "test"

    def ensure_collection(self, *args):
        pass

    def upsert(self, *args):
        pass

    def search(self, *args):
        return []

    def update_metadata(self, *args):
        pass


class _OcrProcessor:
    supported_extensions = (".txt",)

    def process_stream_detailed(self, stream, filename):
        return ExtractionResult(
            text="--- 第 1 页 ---（OCR）\n合同金额为壹仟元。",
            ocr_used=True, ocr_pages=(1,), page_count=1,
        )


class _FakeReviewer:
    configured = True
    default_model = "qwen-plus"

    def review(self, text, *, model=None):
        excerpt = "壹仟元"
        start = text.index(excerpt)
        return ReviewResult(
            issues=[ReviewIssue(
                page=1, source_excerpt=excerpt, suggested_text="请核对是否为壹仟元",
                issue_type="金额", confidence="中", reason="金额需与原始扫描件核对",
                start_offset=start, end_offset=start + len(excerpt),
            )],
            usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            model=model or "qwen-plus",
        )


class OcrReviewerClientTests(unittest.TestCase):
    def test_only_reviews_ocr_pages_and_rejects_non_source_excerpt(self) -> None:
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            requests.append(body)
            content = json.dumps({"issues": [
                {"page": 2, "source_excerpt": "金额壹仟元", "suggested_text": "请核对金额", "issue_type": "金额", "confidence": "中", "reason": "金额信息需人工核对"},
                {"page": 2, "source_excerpt": "原文中不存在的字", "suggested_text": "", "issue_type": "其他", "confidence": "低", "reason": "测试"},
            ]}, ensure_ascii=False)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120},
            })

        reviewer = BailianOcrReviewer(api_key="test-key", transport=httpx.MockTransport(handler))
        result = reviewer.review(
            "--- 第 1 页 ---\n这是原生文字层。\n\n--- 第 2 页 ---（OCR）\n合同金额壹仟元。",
            model="qwen-plus",
        )
        self.assertEqual(len(requests), 1)
        self.assertNotIn("原生文字层", requests[0]["messages"][1]["content"])
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.rejected_count, 1)
        self.assertEqual(result.issues[0].source_excerpt, "金额壹仟元")
        self.assertEqual(result.usage["total_tokens"], 120)
        self.assertEqual(requests[0]["response_format"]["type"], "json_schema")

    def test_connection_failure_has_specific_safe_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("blocked", request=request)

        reviewer = BailianOcrReviewer(api_key="never-show-this", transport=httpx.MockTransport(handler))
        with self.assertRaises(ReviewServiceError) as caught:
            reviewer.review("--- 第 1 页 ---（OCR）\n测试文字", model="qwen-plus")
        self.assertEqual(caught.exception.code, "BAILIAN_NETWORK_ERROR")
        self.assertNotIn("never-show-this", caught.exception.safe_message)

    def test_permission_error_is_not_reported_as_generic_unavailable(self) -> None:
        reviewer = BailianOcrReviewer(
            api_key="test-key",
            transport=httpx.MockTransport(lambda request: httpx.Response(403, json={"message": "forbidden"})),
        )
        with self.assertRaises(ReviewServiceError) as caught:
            reviewer.review("--- 第 1 页 ---（OCR）\n测试文字", model="qwen-flash")
        self.assertEqual(caught.exception.code, "BAILIAN_PERMISSION_ERROR")


class OcrReviewServiceTests(unittest.TestCase):
    def test_review_job_persists_structured_issues(self) -> None:
        with TemporaryDirectory() as directory:
            service = KnowledgeBaseService(
                Path(directory), processor=_OcrProcessor(), embedder=_Embedder(),
                vector_store=_VectorStore(), reviewer=_FakeReviewer(),
            )
            try:
                submitted = service.submit_parse(b"scan", "scan.txt", {})
                self._wait_job(service, submitted["job_id"])
                review = service.submit_ocr_review(submitted["document_id"], "qwen-plus")
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    saved = service.store.get_ocr_review(review["review_id"])
                    if saved and saved["status"] in {"completed", "failed"}:
                        break
                    sleep(0.02)
                self.assertEqual(saved["status"], "completed", saved)
                self.assertEqual(saved["issue_count"], 1)
                issues = service.store.get_ocr_review_issues(review["review_id"])
                self.assertEqual(issues[0]["issue_type"], "金额")
            finally:
                service.close()

    @staticmethod
    def _wait_job(service, job_id):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            job = service.store.get_job(job_id)
            if job and job["status"] in {"completed", "failed"}:
                return job
            sleep(0.02)
        raise AssertionError("解析任务超时")

    def test_api_requires_cloud_confirmation(self) -> None:
        response = TestClient(app).post(
            "/api/v1/documents/not-used/ocr-reviews",
            json={"model": "qwen-plus", "cloud_processing_confirmed": False},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "CLOUD_CONFIRMATION_REQUIRED")


if __name__ == "__main__":
    unittest.main()

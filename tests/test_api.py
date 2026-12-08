from io import BytesIO
from unittest import mock
import unittest

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from web_app.app import app


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)

    def test_home_page_and_assets(self) -> None:
        page = self.client.get("/")
        script = self.client.get("/static/js/app.js")

        self.assertEqual(page.status_code, 200)
        self.assertIn("拖拽文件到这里", page.text)
        self.assertIn("AI 检查扫描结果", page.text)
        self.assertIn("表格结构化处理", page.text)
        self.assertIn("tablesPageInfo", page.text)
        self.assertIn("已处理文档", page.text)
        self.assertIn("documentsPageInfo", page.text)
        self.assertEqual(script.status_code, 200)
        self.assertIn("textContent = result.content", script.text)

    def test_formats(self) -> None:
        response = self.client.get("/api/v1/formats")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn(".pdf", payload["supported_extensions"])
        self.assertIn(".png", payload["ocr_extensions"])
        self.assertEqual(payload["max_upload_mb"], 50)

    def test_knowledge_base_configuration_endpoints(self) -> None:
        chunking = self.client.get("/api/v1/chunking/options")
        fields = self.client.get("/api/v1/metadata-fields")

        self.assertEqual(chunking.status_code, 200)
        self.assertEqual(len(chunking.json()["methods"]), 6)
        self.assertIn("llm_boundary", {item["value"] for item in chunking.json()["methods"]})
        self.assertEqual(fields.status_code, 200)
        templates = self.client.get("/api/v1/structure-templates?page=1&page_size=5")
        self.assertEqual(templates.status_code, 200)
        self.assertIn("total_pages", templates.json())

    def test_health(self) -> None:
        response = self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_parse_text_file(self) -> None:
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("hello.txt", "你好 API".encode(), "text/plain")},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["filename"], "hello.txt")
        self.assertEqual(payload["content"], "你好 API")
        self.assertFalse(payload["ocr"]["used"])

    def test_parse_scanned_image_through_api(self) -> None:
        image = Image.new("RGB", (800, 180), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 78)
        draw.text((20, 38), "API OCR 321", font=font, fill="black")
        stream = BytesIO()
        image.save(stream, format="PNG")
        image.close()

        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("scan.png", stream.getvalue(), "image/png")},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ocr"]["used"])
        self.assertEqual(payload["ocr"]["ocr_pages"], [1])
        self.assertIn("OCR", payload["content"])
        self.assertIn("321", payload["content"])

    def test_extracted_html_is_returned_as_plain_data(self) -> None:
        content = b"<script>alert('xss')</script>"
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("payload.txt", content, "text/plain")},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["content"], content.decode())

    def test_unsupported_format(self) -> None:
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("archive.zip", b"data", "application/zip")},
        )

        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json()["error"]["code"], "UNSUPPORTED_FORMAT")

    def test_cross_origin_write_is_rejected_in_no_login_mode(self) -> None:
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("test.txt", b"content", "text/plain")},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "UNTRUSTED_ORIGIN")

    def test_corrupt_document_does_not_leak_internal_error(self) -> None:
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("broken.pdf", b"not a pdf", "application/pdf")},
        )

        self.assertEqual(response.status_code, 422)
        payload = response.json()["error"]
        self.assertEqual(payload["code"], "EXTRACTION_FAILED")
        self.assertEqual(payload["message"], "文档无法解析或文件已损坏")

    def test_empty_file(self) -> None:
        response = self.client.post(
            "/api/v1/documents/parse",
            files={"file": ("empty.txt", b"", "text/plain")},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "EMPTY_FILE")

    def test_file_size_limit(self) -> None:
        with mock.patch("web_app.api.routes.MAX_UPLOAD_SIZE", 4):
            response = self.client.post(
                "/api/v1/documents/parse",
                files={"file": ("large.txt", b"12345", "text/plain")},
            )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"]["code"], "FILE_TOO_LARGE")


if __name__ == "__main__":
    unittest.main()

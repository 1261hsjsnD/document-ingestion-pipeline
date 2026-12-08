from io import BytesIO
import unittest

from document_processor import DocumentProcessor, UnsupportedFormatError
from document_processor import FileValidationError


class DocumentProcessorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.processor = DocumentProcessor()

    def test_plain_text_stream(self) -> None:
        result = self.processor.process_stream(BytesIO("你好，文档".encode()), "demo.txt")
        self.assertEqual(result, "你好，文档")

    def test_csv_stream(self) -> None:
        result = self.processor.process_stream(BytesIO(b"name,age\nAlice,18"), "demo.csv")
        self.assertEqual(result, "name\tage\nAlice\t18")

    def test_html_ignores_script(self) -> None:
        html = b"<h1>Title</h1><script>hidden()</script><p>Body</p>"
        result = self.processor.process_stream(BytesIO(html), "demo.html")
        self.assertEqual(result, "Title\nBody")

    def test_unsupported_extension(self) -> None:
        with self.assertRaises(UnsupportedFormatError):
            self.processor.process_stream(BytesIO(b"data"), "demo.zip")

    def test_rejects_extension_and_content_signature_mismatch(self) -> None:
        with self.assertRaises(FileValidationError):
            self.processor.process_stream(BytesIO(b"not-a-real-pdf"), "forged.pdf")


if __name__ == "__main__":
    unittest.main()


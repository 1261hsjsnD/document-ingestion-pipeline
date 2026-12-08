from io import BytesIO
from pathlib import Path
from unittest import mock
import unittest

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from document_processor import DocumentProcessor, OcrPageLimitError


FONT_PATH = Path(r"C:\Windows\Fonts\msyh.ttc")


def make_scan(text: str = "扫描 OCR 测试 123") -> Image.Image:
    image = Image.new("RGB", (1100, 220), "white")
    draw = ImageDraw.Draw(image)
    if FONT_PATH.is_file():
        font = ImageFont.truetype(str(FONT_PATH), 86)
    else:
        font = ImageFont.truetype("arial.ttf", 86)
    draw.text((25, 45), text, font=font, fill="black")
    return image


class OcrIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.processor = DocumentProcessor()

    def test_scanned_image_uses_real_ocr(self) -> None:
        image = make_scan()
        stream = BytesIO()
        image.save(stream, format="PNG")
        image.close()

        result = self.processor.process_stream_detailed(stream, "scan.png")

        self.assertTrue(result.ocr_used)
        self.assertEqual(len(result.ocr_details), 1)
        self.assertGreaterEqual(result.ocr_details[0].quality_score, 0)
        self.assertTrue(result.ocr_details[0].lines)
        self.assertEqual(result.ocr_pages, (1,))
        self.assertEqual(result.page_count, 1)
        self.assertIn("OCR", result.text)
        self.assertIn("123", result.text)

    def test_image_only_pdf_uses_ocr(self) -> None:
        image = make_scan("SCANNED PDF OCR 456")
        stream = BytesIO()
        image.save(stream, format="PDF", resolution=200)
        image.close()

        result = self.processor.process_stream_detailed(stream, "scan.pdf")

        self.assertTrue(result.ocr_used)
        self.assertEqual(result.ocr_pages, (1,))
        self.assertIn("OCR", result.text)
        self.assertIn("456", result.text)

    def test_hybrid_pdf_only_ocr_scanned_page(self) -> None:
        writer = PdfWriter()
        text_page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        text_page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject("/F1"): writer._add_object(font)}
                )
            }
        )
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 24 Tf 72 720 Td (DIRECT TEXT PAGE) Tj ET")
        text_page[NameObject("/Contents")] = writer._add_object(content)

        scan = make_scan("PAGE TWO OCR 789")
        scan_pdf = BytesIO()
        scan.save(scan_pdf, format="PDF", resolution=200)
        scan.close()
        scan_pdf.seek(0)
        writer.add_page(PdfReader(scan_pdf).pages[0])

        hybrid = BytesIO()
        writer.write(hybrid)
        result = self.processor.process_stream_detailed(hybrid, "hybrid.pdf")

        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.ocr_pages, (2,))
        self.assertIn("DIRECT TEXT PAGE", result.text)
        self.assertIn("789", result.text)

    def test_multi_page_image_limit(self) -> None:
        frames = [Image.new("1", (10, 10), 1) for _ in range(51)]
        stream = BytesIO()
        frames[0].save(
            stream,
            format="TIFF",
            save_all=True,
            append_images=frames[1:],
        )
        for frame in frames:
            frame.close()

        with self.assertRaises(OcrPageLimitError):
            self.processor.process_stream(stream, "too-many-pages.tiff")

    def test_image_pixel_limit(self) -> None:
        image = Image.new("RGB", (20, 20), "white")
        stream = BytesIO()
        image.save(stream, format="PNG")
        image.close()

        with mock.patch("document_processor.extractors.image.MAX_IMAGE_PIXELS", 100):
            with self.assertRaisesRegex(Exception, "像素超过"):
                self.processor.process_stream(stream, "large.png")


if __name__ == "__main__":
    unittest.main()


from io import BytesIO
import unittest

from document_processor import DocumentProcessor


class OfficeFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.processor = DocumentProcessor()

    def test_docx_stream(self) -> None:
        from docx import Document

        stream = BytesIO()
        document = Document()
        document.add_heading("示例标题")
        document.add_paragraph("Word 正文")
        document.save(stream)

        result = self.processor.process_stream(stream, "example.docx")
        self.assertIn("示例标题", result)
        self.assertIn("Word 正文", result)

    def test_xlsx_stream(self) -> None:
        from openpyxl import Workbook

        stream = BytesIO()
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "数据"
        worksheet.append(["姓名", "年龄"])
        worksheet.append(["小明", 18])
        workbook.save(stream)

        result = self.processor.process_stream(stream, "example.xlsx")
        self.assertIn("--- 工作表：数据 ---", result)
        self.assertIn("小明\t18", result)

    def test_pptx_stream(self) -> None:
        from pptx import Presentation

        stream = BytesIO()
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = "演示标题"
        slide.placeholders[1].text = "演示正文"
        presentation.save(stream)

        result = self.processor.process_stream(stream, "example.pptx")
        self.assertIn("演示标题", result)
        self.assertIn("演示正文", result)

    def test_pdf_stream(self) -> None:
        from pypdf import PdfWriter

        stream = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(stream)

        result = self.processor.process_stream(stream, "example.pdf")
        self.assertIn("--- 第 1 页 ---", result)

    def test_pdf_layout_table_is_recovered_locally(self) -> None:
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        stream = BytesIO()
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=200)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
        })
        content = DecodedStreamObject()
        content.set_data(
            b"1 w 20 180 m 280 180 l S 20 130 m 280 130 l S 20 80 m 280 80 l S "
            b"20 80 m 20 180 l S 150 80 m 150 180 l S 280 80 m 280 180 l S "
            b"BT /F1 12 Tf 35 155 Td (Customer) Tj 135 0 Td (Amount) Tj ET "
            b"BT /F1 12 Tf 35 105 Td (Acme) Tj 135 0 Td (1200) Tj ET"
        )
        page[NameObject("/Contents")] = writer._add_object(content)
        writer.write(stream)
        stream.seek(0)

        result = self.processor.process_stream_detailed(stream, "table.pdf")
        self.assertTrue(result.tables)
        self.assertEqual(result.tables[0].source_kind, "pdf_layout")
        self.assertIn("Customer", result.tables[0].rows[0][0])


if __name__ == "__main__":
    unittest.main()

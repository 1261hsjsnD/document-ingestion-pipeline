"""PDF 文字层提取，并对无文字页面自动执行 OCR。"""

from io import BytesIO
from typing import BinaryIO

from ..exceptions import OcrPageLimitError
from ..models import ExtractionResult
from ..table_models import ExtractedTable
from ..ocr import MAX_OCR_PAGES, OCR_ENGINE_NAME, recognize_image
from ..ocr.pdf_renderer import PdfRenderer
from ..ocr.quality import page_quality, prepare_image
from ..ocr.settings import MIN_PDF_TEXT_CHARACTERS


def _visible_character_count(text: str) -> int:
    return sum(not character.isspace() for character in text)


def _requires_ocr(text: str) -> bool:
    visible = _visible_character_count(text)
    if visible < MIN_PDF_TEXT_CHARACTERS:
        return True
    suspicious = text.count("�") + sum(ord(char) < 32 and char not in "\n\r\t" for char in text)
    meaningful = sum(char.isalnum() or "\u4e00" <= char <= "\u9fff" for char in text)
    return suspicious / max(visible, 1) > 0.08 or meaningful / max(visible, 1) < 0.2


def _extract_layout_tables(pdf_data: bytes) -> tuple[ExtractedTable, ...]:
    """优先使用 PDF 文字坐标和表格线恢复原生表格；依赖不可用时安全跳过。"""
    try:
        import pdfplumber
    except ImportError:
        return ()
    tables: list[ExtractedTable] = []
    try:
        with pdfplumber.open(BytesIO(pdf_data)) as document:
            for page_number, page in enumerate(document.pages, start=1):
                for table_number, raw in enumerate(page.extract_tables() or (), start=1):
                    rows = []
                    for row in raw or ():
                        values = tuple((cell or "").strip().replace("\n", " ") for cell in (row or ()))
                        if any(values):
                            rows.append(values)
                    if len(rows) >= 2 and max((len(row) for row in rows), default=0) >= 2:
                        tables.append(ExtractedTable(
                            name=f"第 {page_number} 页 · 表格 {table_number}",
                            rows=tuple(rows),
                            locator={"page": page_number, "table": table_number, "strategy": "pdf_layout"},
                            source_kind="pdf_layout",
                        ))
    except Exception:
        return ()
    return tuple(tables)


def extract_text(stream: BinaryIO) -> ExtractionResult:
    from pypdf import PdfReader

    pdf_data = stream.read()
    reader = PdfReader(BytesIO(pdf_data))
    page_texts: list[str] = []
    pages_requiring_ocr: list[int] = []

    for page_index, page in enumerate(reader.pages):
        text = (page.extract_text() or "").strip()
        page_texts.append(text)
        if _requires_ocr(text):
            pages_requiring_ocr.append(page_index)

    if len(pages_requiring_ocr) > MAX_OCR_PAGES:
        raise OcrPageLimitError(
            f"文档有 {len(pages_requiring_ocr)} 页需要 OCR，超过 {MAX_OCR_PAGES} 页限制"
        )

    ocr_details = []
    if pages_requiring_ocr:
        with PdfRenderer(pdf_data) as renderer:
            if renderer.page_count != len(page_texts):
                raise ValueError("PDF 文字解析器与渲染器返回的页数不一致")
            for page_index in pages_requiring_ocr:
                raw_image = renderer.render_page(page_index)
                try:
                    image, prepare_issues = prepare_image(raw_image)
                    try:
                        result = recognize_image(image)
                        page_texts[page_index] = result.text
                        ocr_details.append(page_quality(page_index + 1, image, result, prepare_issues))
                    finally:
                        image.close()
                finally:
                    raw_image.close()

    pages: list[str] = []
    ocr_page_numbers = {page_index + 1 for page_index in pages_requiring_ocr}
    for page_number, text in enumerate(page_texts, start=1):
        marker = "（OCR）" if page_number in ocr_page_numbers else ""
        pages.append(f"--- 第 {page_number} 页 ---{marker}\n{text}".rstrip())

    return ExtractionResult(
        text="\n\n".join(pages),
        ocr_used=bool(ocr_page_numbers),
        ocr_engine=OCR_ENGINE_NAME if ocr_page_numbers else None,
        ocr_pages=tuple(sorted(ocr_page_numbers)),
        page_count=len(page_texts),
        tables=_extract_layout_tables(pdf_data),
        ocr_details=tuple(ocr_details),
    )


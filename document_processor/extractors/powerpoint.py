"""PowerPoint（PPTX）文本提取。"""

from typing import BinaryIO

from ..models import ExtractionResult
from ..table_models import ExtractedTable


def extract_text(stream: BinaryIO) -> ExtractionResult:
    from pptx import Presentation

    presentation = Presentation(stream)
    slides: list[str] = []
    extracted_tables: list[ExtractedTable] = []
    for slide_number, slide in enumerate(presentation.slides, start=1):
        texts: list[str] = []
        table_number = 0
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = shape.text.strip()
                if text:
                    texts.append(text)
            if getattr(shape, "has_table", False):
                table_number += 1
                table_rows: list[str] = []
                raw_rows: list[tuple[str, ...]] = []
                for row in shape.table.rows:
                    values = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                    table_rows.append("\t".join(values))
                    raw_rows.append(tuple(values))
                if table_rows:
                    texts.append(f"--- 表格 {table_number} ---\n" + "\n".join(table_rows))
                    extracted_tables.append(ExtractedTable(
                        name=f"第 {slide_number} 页 · 表格 {table_number}",
                        rows=tuple(raw_rows),
                        locator={"slide": slide_number, "table": table_number},
                    ))
        body = "\n".join(texts)
        slides.append(f"--- 第 {slide_number} 页幻灯片 ---\n{body}".rstrip())
    return ExtractionResult(text="\n\n".join(slides), tables=tuple(extracted_tables))


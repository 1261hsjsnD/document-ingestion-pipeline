"""Word（DOCX）文本提取。"""

from typing import BinaryIO

from ..models import ExtractionResult
from ..table_models import ExtractedTable


def extract_text(stream: BinaryIO) -> ExtractionResult:
    from docx import Document

    document = Document(stream)
    blocks: list[str] = []
    extracted_tables: list[ExtractedTable] = []

    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            blocks.append(text)

    for table_number, table in enumerate(document.tables, start=1):
        rows: list[str] = []
        for row in table.rows:
            values = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            rows.append("\t".join(values))
        if rows:
            blocks.append(f"--- 表格 {table_number} ---\n" + "\n".join(rows))
            extracted_tables.append(ExtractedTable(
                name=f"表格 {table_number}",
                rows=tuple(tuple(value for value in row.split("\t")) for row in rows),
                locator={"table": table_number},
            ))

    return ExtractionResult(text="\n\n".join(blocks), tables=tuple(extracted_tables))


"""Excel（XLSX/XLSM/XLS）文本提取。"""

from typing import BinaryIO

from ..models import ExtractionResult
from ..table_models import ExtractedTable


def _cell_text(value: object) -> str:
    return "" if value is None else str(value).replace("\n", " ")


def extract_text(stream: BinaryIO) -> ExtractionResult:
    """自动识别新版 ZIP 工作簿或旧版 XLS 二进制工作簿。"""
    header = stream.read(8)
    stream.seek(0)
    if header.startswith(b"PK"):
        return _extract_openxml(stream)
    return _extract_xls(stream)


def _extract_openxml(stream: BinaryIO) -> ExtractionResult:
    from openpyxl import load_workbook

    workbook = load_workbook(stream, read_only=True, data_only=False)
    sheets: list[str] = []
    tables: list[ExtractedTable] = []
    try:
        for worksheet in workbook.worksheets:
            rows: list[str] = []
            table_rows: list[tuple[str, ...]] = []
            for row in worksheet.iter_rows(values_only=True):
                values = [_cell_text(value) for value in row]
                while values and not values[-1]:
                    values.pop()
                if values:
                    rows.append("\t".join(values))
                    table_rows.append(tuple(values))
            body = "\n".join(rows)
            sheets.append(f"--- 工作表：{worksheet.title} ---\n{body}".rstrip())
            if table_rows:
                tables.append(ExtractedTable(
                    name=worksheet.title,
                    rows=tuple(table_rows),
                    locator={"sheet": worksheet.title},
                ))
    finally:
        workbook.close()
    return ExtractionResult(text="\n\n".join(sheets), tables=tuple(tables))


def _extract_xls(stream: BinaryIO) -> ExtractionResult:
    import xlrd

    workbook = xlrd.open_workbook(file_contents=stream.read())
    sheets: list[str] = []
    tables: list[ExtractedTable] = []
    for worksheet in workbook.sheets():
        rows: list[str] = []
        table_rows: list[tuple[str, ...]] = []
        for row_index in range(worksheet.nrows):
            values = [
                _cell_text(worksheet.cell_value(row_index, column_index))
                for column_index in range(worksheet.ncols)
            ]
            while values and not values[-1]:
                values.pop()
            if values:
                rows.append("\t".join(values))
                table_rows.append(tuple(values))
        body = "\n".join(rows)
        sheets.append(f"--- 工作表：{worksheet.name} ---\n{body}".rstrip())
        if table_rows:
            tables.append(ExtractedTable(
                name=worksheet.name,
                rows=tuple(table_rows),
                locator={"sheet": worksheet.name},
            ))
    return ExtractionResult(text="\n\n".join(sheets), tables=tuple(tables))


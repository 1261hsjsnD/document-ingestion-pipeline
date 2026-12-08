"""CSV 文本提取。"""

import csv
from io import StringIO
from typing import BinaryIO

from .text import extract_text as decode_text
from ..models import ExtractionResult
from ..table_models import ExtractedTable


def extract_text(stream: BinaryIO) -> ExtractionResult:
    text = decode_text(stream)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    rows = [tuple(value.strip() for value in row) for row in csv.reader(StringIO(text), dialect)]
    rows = [row for row in rows if any(row)]
    rendered = "\n".join("\t".join(row) for row in rows)
    tables = (ExtractedTable(name="CSV", rows=tuple(rows), locator={"table": 1}),) if rows else ()
    return ExtractionResult(text=rendered, tables=tables)


"""扩展名到提取器的注册表。"""

from __future__ import annotations

from collections.abc import Callable
from typing import BinaryIO

from ..models import ExtractionResult
from .csv import extract_text as extract_csv
from .excel import extract_text as extract_excel
from .html import extract_text as extract_html
from .image import extract_text as extract_image
from .pdf import extract_text as extract_pdf
from .powerpoint import extract_text as extract_powerpoint
from .text import extract_text as extract_plain_text
from .word import extract_text as extract_word

Extractor = Callable[[BinaryIO], str | ExtractionResult]

EXTRACTORS: dict[str, Extractor] = {
    ".pdf": extract_pdf,
    ".docx": extract_word,
    ".xlsx": extract_excel,
    ".xlsm": extract_excel,
    ".xls": extract_excel,
    ".pptx": extract_powerpoint,
    ".csv": extract_csv,
    ".html": extract_html,
    ".htm": extract_html,
}

for extension in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"):
    EXTRACTORS[extension] = extract_image

for extension in (
    ".txt",
    ".md",
    ".markdown",
    ".rst",
    ".log",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".ini",
    ".cfg",
):
    EXTRACTORS[extension] = extract_plain_text


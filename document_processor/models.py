"""文档提取结果模型。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .table_models import ExtractedTable


@dataclass(frozen=True, slots=True)
class OcrLine:
    """一行 OCR 文字及其在原图中的四点坐标。"""

    text: str
    confidence: float | None = None
    box: tuple[tuple[float, float], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "confidence": self.confidence,
            "box": [list(point) for point in self.box],
        }


@dataclass(frozen=True, slots=True)
class OcrPageDetail:
    """OCR 页级质量证据。"""

    page: int
    character_count: int
    line_count: int
    average_confidence: float | None
    quality_score: float
    issues: tuple[str, ...] = ()
    lines: tuple[OcrLine, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "character_count": self.character_count,
            "line_count": self.line_count,
            "average_confidence": self.average_confidence,
            "quality_score": self.quality_score,
            "issues": list(self.issues),
            "lines": [line.to_dict() for line in self.lines],
        }


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    """一次文档提取的文字及可选 OCR 元数据。"""

    text: str
    ocr_used: bool = False
    ocr_engine: str | None = None
    ocr_pages: tuple[int, ...] = ()
    page_count: int | None = None
    tables: tuple[ExtractedTable, ...] = ()
    ocr_details: tuple[OcrPageDetail, ...] = ()
    format_info: dict[str, Any] | None = None


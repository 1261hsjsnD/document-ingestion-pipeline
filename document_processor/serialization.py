"""隔离解析子进程与主进程之间的安全结果序列化。"""

from __future__ import annotations

from typing import Any

from .models import ExtractionResult, OcrLine, OcrPageDetail
from .table_models import ExtractedTable


def extraction_to_dict(result: ExtractionResult) -> dict[str, Any]:
    return {
        "text": result.text,
        "ocr_used": result.ocr_used,
        "ocr_engine": result.ocr_engine,
        "ocr_pages": list(result.ocr_pages),
        "page_count": result.page_count,
        "tables": [{
            "name": table.name,
            "rows": [list(row) for row in table.rows],
            "locator": table.locator,
            "source_kind": table.source_kind,
            "header_rows": table.header_rows,
        } for table in result.tables],
        "ocr_details": [detail.to_dict() for detail in result.ocr_details],
        "format_info": result.format_info,
    }


def extraction_from_dict(data: dict[str, Any]) -> ExtractionResult:
    details = []
    for item in data.get("ocr_details", []):
        lines = tuple(OcrLine(
            text=line.get("text", ""),
            confidence=line.get("confidence"),
            box=tuple(tuple(float(value) for value in point[:2]) for point in line.get("box", [])),
        ) for line in item.get("lines", []))
        details.append(OcrPageDetail(
            page=int(item["page"]),
            character_count=int(item.get("character_count", 0)),
            line_count=int(item.get("line_count", 0)),
            average_confidence=item.get("average_confidence"),
            quality_score=float(item.get("quality_score", 0)),
            issues=tuple(str(value) for value in item.get("issues", [])),
            lines=lines,
        ))
    tables = tuple(ExtractedTable(
        name=item["name"],
        rows=tuple(tuple(str(value) for value in row) for row in item.get("rows", [])),
        locator=dict(item.get("locator") or {}),
        source_kind=item.get("source_kind", "native"),
        header_rows=int(item.get("header_rows", 1)),
    ) for item in data.get("tables", []))
    return ExtractionResult(
        text=str(data.get("text", "")),
        ocr_used=bool(data.get("ocr_used")),
        ocr_engine=data.get("ocr_engine"),
        ocr_pages=tuple(int(value) for value in data.get("ocr_pages", [])),
        page_count=data.get("page_count"),
        tables=tables,
        ocr_details=tuple(details),
        format_info=data.get("format_info"),
    )


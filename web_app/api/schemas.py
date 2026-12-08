"""API 响应结构。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class OcrPageQuality(BaseModel):
    page: int
    character_count: int
    line_count: int
    average_confidence: float | None = None
    quality_score: float
    issues: list[str] = Field(default_factory=list)


class OcrInfo(BaseModel):
    used: bool
    engine: str | None = None
    ocr_pages: list[int] = Field(default_factory=list)
    total_pages: int | None = None
    quality: list[OcrPageQuality] = Field(default_factory=list)


class ParseResponse(BaseModel):
    filename: str
    extension: str
    content: str
    character_count: int
    elapsed_ms: int
    ocr: OcrInfo


class FormatsResponse(BaseModel):
    supported_extensions: list[str]
    ocr_extensions: list[str]
    max_upload_bytes: int
    max_upload_mb: int
    max_ocr_pages: int


class HealthResponse(BaseModel):
    status: str
    ocr_engine: str
    ocr_initialized: bool
    durable_tasks: bool = True
    process_isolation: bool = True
    malware_scanner_enabled: bool = False
    malware_scanner_available: bool = False


"""文档解析 API。"""

from __future__ import annotations

import logging
from pathlib import Path
from threading import BoundedSemaphore
from time import perf_counter
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, File, UploadFile
from starlette.concurrency import run_in_threadpool

from document_processor import (
    DocumentProcessor,
    ExtractionError,
    OcrError,
    OcrPageLimitError,
    UnsupportedFormatError,
)
from document_processor.isolation import parse_file_isolated
from document_processor.ocr import (
    MAX_OCR_PAGES,
    OCR_ENGINE_NAME,
    is_ocr_initialized,
)
from document_processor.malware import scanner_status

from ..config import MAX_CONCURRENT_PARSERS, MAX_UPLOAD_SIZE
from .errors import ApiError
from .schemas import FormatsResponse, HealthResponse, OcrInfo, ParseResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")
processor = DocumentProcessor(max_download_size=MAX_UPLOAD_SIZE)
parse_slots = BoundedSemaphore(MAX_CONCURRENT_PARSERS)
OCR_EXTENSIONS = [".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".pdf"]


def _safe_filename(filename: str | None) -> str:
    if not filename or "\x00" in filename:
        raise ApiError(400, "INVALID_FILENAME", "文件名无效")
    normalized = filename.replace("\\", "/").split("/")[-1].strip()
    if not normalized or normalized in {".", ".."}:
        raise ApiError(400, "INVALID_FILENAME", "文件名无效")
    return normalized


def _stream_size(upload: UploadFile) -> int:
    if upload.size is not None:
        return upload.size
    stream = upload.file
    position = stream.tell()
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(position)
    return size


def _parse_upload(upload: UploadFile) -> ParseResponse:
    filename = _safe_filename(upload.filename)
    if Path(filename).suffix.lower() not in processor.supported_extensions:
        raise ApiError(415, "UNSUPPORTED_FORMAT", "暂不支持该文件格式")
    size = _stream_size(upload)
    if size <= 0:
        raise ApiError(400, "EMPTY_FILE", "不能解析空文件")
    if size > MAX_UPLOAD_SIZE:
        raise ApiError(413, "FILE_TOO_LARGE", "文件超过 50 MB 限制")

    started = perf_counter()
    try:
        upload.file.seek(0)
        with parse_slots:
            with TemporaryDirectory(prefix="direct-document-parse-") as directory:
                source_path = Path(directory) / filename
                source_path.write_bytes(upload.file.read())
                result = parse_file_isolated(source_path, filename)
    except UnsupportedFormatError as exc:
        raise ApiError(415, "UNSUPPORTED_FORMAT", str(exc)) from exc
    except OcrPageLimitError as exc:
        raise ApiError(422, "OCR_PAGE_LIMIT_EXCEEDED", str(exc)) from exc
    except OcrError as exc:
        logger.warning("OCR 处理失败：%s", exc)
        raise ApiError(422, "OCR_FAILED", "OCR 识别失败，请确认文件未损坏") from exc
    except ExtractionError as exc:
        logger.warning("文档提取失败：%s", exc)
        raise ApiError(422, "EXTRACTION_FAILED", "文档无法解析或文件已损坏") from exc

    elapsed_ms = round((perf_counter() - started) * 1000)
    return ParseResponse(
        filename=filename,
        extension=Path(filename).suffix.lower(),
        content=result.text,
        character_count=len(result.text),
        elapsed_ms=elapsed_ms,
        ocr=OcrInfo(
            used=result.ocr_used,
            engine=result.ocr_engine,
            ocr_pages=list(result.ocr_pages),
            total_pages=result.page_count,
            quality=[{
                "page": item.page,
                "character_count": item.character_count,
                "line_count": item.line_count,
                "average_confidence": item.average_confidence,
                "quality_score": item.quality_score,
                "issues": list(item.issues),
            } for item in result.ocr_details],
        ),
    )


@router.get("/formats", response_model=FormatsResponse)
def formats() -> FormatsResponse:
    return FormatsResponse(
        supported_extensions=list(processor.supported_extensions),
        ocr_extensions=OCR_EXTENSIONS,
        max_upload_bytes=MAX_UPLOAD_SIZE,
        max_upload_mb=MAX_UPLOAD_SIZE // 1024 // 1024,
        max_ocr_pages=MAX_OCR_PAGES,
    )


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    malware = scanner_status()
    return HealthResponse(
        status="ok",
        ocr_engine=OCR_ENGINE_NAME,
        ocr_initialized=is_ocr_initialized(),
        durable_tasks=True,
        process_isolation=True,
        malware_scanner_enabled=bool(malware["enabled"]),
        malware_scanner_available=bool(malware["available"]),
    )


@router.post("/documents/parse", response_model=ParseResponse)
async def parse_document(
    file: Annotated[UploadFile, File(description="需要解析的文档")],
) -> ParseResponse:
    try:
        return await run_in_threadpool(_parse_upload, file)
    finally:
        await file.close()


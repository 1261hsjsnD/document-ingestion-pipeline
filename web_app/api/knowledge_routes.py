"""知识库索引、切分设置、元数据和语义搜索 API。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Form, Query, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from knowledge_base import ChunkMethod, ChunkingConfig, KnowledgeBaseService

from ..config import DATA_DIR, MAX_UPLOAD_SIZE
from .errors import ApiError
from .routes import _safe_filename


router = APIRouter(prefix="/api/v1")
service = KnowledgeBaseService(DATA_DIR)
VALUE_TYPES = {"text", "number", "date", "boolean", "tags"}


class ChunkingInput(BaseModel):
    method: ChunkMethod = ChunkMethod.SMART
    chunk_size: int = Field(default=380, ge=80, le=480)
    overlap: int = Field(default=60, ge=0, le=120)
    semantic_threshold: float = Field(default=0.45, ge=0, le=1)

    def to_config(self) -> ChunkingConfig:
        try:
            return ChunkingConfig(
                method=self.method,
                chunk_size=self.chunk_size,
                overlap=self.overlap,
                semantic_threshold=self.semantic_threshold,
            )
        except ValueError as exc:
            raise ApiError(422, "INVALID_CHUNKING", str(exc)) from exc


class MetadataFieldCreate(BaseModel):
    field_key: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=80)
    value_type: Literal["text", "number", "date", "boolean", "tags"] = "text"
    default_value: Any | None = None
    required: bool = False

    @field_validator("field_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[\w\-]+", value, flags=re.UNICODE):
            raise ValueError("字段标识只能包含文字、字母、数字、下划线或连字符")
        return value


class MetadataFieldUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    default_value: Any | None = None
    required: bool | None = None
    active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0)


class MetadataUpdate(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=10, ge=1, le=50)
    score_threshold: float | None = Field(default=None, ge=0, le=1)
    document_ids: list[str] | None = None
    metadata_filters: dict[str, Any] | None = None


class ChunkPreviewRequest(ChunkingInput):
    cloud_processing_confirmed: bool = False


class OcrReviewRequest(BaseModel):
    model: Literal["qwen-plus", "qwen-flash"] = "qwen-plus"
    cloud_processing_confirmed: bool = False


def _json_object(raw: str, name: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ApiError(400, "INVALID_JSON", f"{name} 不是有效 JSON") from exc
    if not isinstance(value, dict):
        raise ApiError(400, "INVALID_JSON", f"{name} 必须是 JSON 对象")
    return value


@router.get("/chunking/options")
def chunking_options() -> dict[str, Any]:
    default = service.default_chunking()
    return {
        "methods": [
            {"value": "smart_structure", "label": "智能结构切分"},
            {"value": "fixed_token", "label": "固定 Token 切分"},
            {"value": "document_unit", "label": "按页面/文档单元切分"},
            {"value": "semantic", "label": "语义切分（实验）"},
            {"value": "table_aware", "label": "表格行切分"},
            {"value": "llm_boundary", "label": "百炼大模型边界切分"},
        ],
        "default": {
            "method": default.method.value,
            "chunk_size": default.chunk_size,
            "overlap": default.overlap,
            "semantic_threshold": default.semantic_threshold,
        },
    }


@router.get("/metadata-fields")
def list_metadata_fields() -> dict[str, Any]:
    return {"items": service.store.list_metadata_fields()}


@router.get("/llm/status")
def llm_status() -> dict[str, Any]:
    """只返回是否已配置，绝不返回 API Key。"""
    result = service.bailian.public_status()
    result.update({
        "review_configured": service.reviewer.configured,
        "review_default_model": service.reviewer.default_model,
        "review_models": ["qwen-plus", "qwen-flash"],
        "structure_configured": service.structured.client.configured,
        "structure_default_model": service.structured.client.default_model,
        "structure_models": ["qwen3.7-plus", "qwen3.8-flash", "qwen-plus", "qwen-flash"],
    })
    return result


@router.post("/metadata-fields", status_code=status.HTTP_201_CREATED)
def create_metadata_field(payload: MetadataFieldCreate) -> dict[str, Any]:
    if payload.default_value is not None:
        try:
            service.store.validate_metadata_value(payload.value_type, payload.default_value, payload.display_name)
        except ValueError as exc:
            raise ApiError(422, "INVALID_DEFAULT_VALUE", str(exc)) from exc
    default_value = None if payload.default_value is None else json.dumps(payload.default_value, ensure_ascii=False)
    # SQLite 中字段默认值按 JSON 保存，读出时由前端按类型展示。
    try:
        item = service.store.create_metadata_field(
            payload.field_key, payload.display_name.strip(), payload.value_type,
            default_value, payload.required,
        )
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, "FIELD_EXISTS", "字段标识已经存在") from exc
    return item


@router.patch("/metadata-fields/{field_id}")
def update_metadata_field(field_id: str, payload: MetadataFieldUpdate) -> dict[str, Any]:
    values = payload.model_dump(exclude_unset=True)
    if "default_value" in values and values["default_value"] is not None:
        values["default_value"] = json.dumps(values["default_value"], ensure_ascii=False)
    item = service.store.update_metadata_field(field_id, values)
    if item is None:
        raise ApiError(404, "FIELD_NOT_FOUND", "元数据字段不存在")
    return item


@router.post("/documents/index", status_code=status.HTTP_202_ACCEPTED)
async def index_document(
    file: Annotated[UploadFile, File(description="需要解析并建立向量索引的文档")],
    chunking: Annotated[str, Form()] = "{}",
    metadata: Annotated[str, Form()] = "{}",
) -> JSONResponse:
    filename = _safe_filename(file.filename)
    if Path(filename).suffix.lower() not in service.processor.supported_extensions:
        raise ApiError(415, "UNSUPPORTED_FORMAT", "暂不支持该文件格式")
    try:
        data = await file.read(MAX_UPLOAD_SIZE + 1)
    finally:
        await file.close()
    if not data:
        raise ApiError(400, "EMPTY_FILE", "不能解析空文件")
    if len(data) > MAX_UPLOAD_SIZE:
        raise ApiError(413, "FILE_TOO_LARGE", "文件超过 50 MB 限制")
    try:
        chunking_input = ChunkingInput.model_validate(_json_object(chunking, "chunking"))
    except ValueError as exc:
        raise ApiError(422, "INVALID_CHUNKING", str(exc)) from exc
    metadata_values = _json_object(metadata, "metadata")
    try:
        result = service.submit(data, filename, chunking_input.to_config(), metadata_values)
    except ValueError as exc:
        raise ApiError(422, "INVALID_METADATA", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.post("/documents", status_code=status.HTTP_202_ACCEPTED)
async def parse_document_for_pipeline(
    file: Annotated[UploadFile, File(description="需要先解析预览的文档")],
    metadata: Annotated[str, Form()] = "{}",
) -> JSONResponse:
    filename = _safe_filename(file.filename)
    if Path(filename).suffix.lower() not in service.processor.supported_extensions:
        raise ApiError(415, "UNSUPPORTED_FORMAT", "暂不支持该文件格式")
    try:
        data = await file.read(MAX_UPLOAD_SIZE + 1)
    finally:
        await file.close()
    if not data:
        raise ApiError(400, "EMPTY_FILE", "不能解析空文件")
    if len(data) > MAX_UPLOAD_SIZE:
        raise ApiError(413, "FILE_TOO_LARGE", "文件超过 50 MB 限制")
    metadata_values = _json_object(metadata, "metadata")
    try:
        result = service.submit_parse(data, filename, metadata_values)
    except ValueError as exc:
        raise ApiError(422, "INVALID_METADATA", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.post("/documents/{document_id}/chunks/preview")
def preview_document_chunks(document_id: str, payload: ChunkPreviewRequest) -> dict[str, Any]:
    use_llm = payload.method is ChunkMethod.LLM
    if use_llm and not payload.cloud_processing_confirmed:
        raise ApiError(422, "CLOUD_CONFIRMATION_REQUIRED", "使用百炼前请确认同意将正文发送到阿里云")
    if use_llm and not service.bailian.configured:
        raise ApiError(503, "BAILIAN_NOT_CONFIGURED", "未检测到百炼 API Key")
    try:
        return service.preview_chunks(document_id, payload.to_config(), use_llm=use_llm)
    except ValueError as exc:
        raise ApiError(422, "CHUNK_PREVIEW_FAILED", str(exc)) from exc


@router.post("/documents/{document_id}/indexes", status_code=status.HTTP_202_ACCEPTED)
def index_previewed_document(document_id: str) -> JSONResponse:
    try:
        result = service.submit_index(document_id)
    except ValueError as exc:
        raise ApiError(422, "INDEX_NOT_READY", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.post("/documents/{document_id}/ocr-reviews", status_code=status.HTTP_202_ACCEPTED)
def create_ocr_review(document_id: str, payload: OcrReviewRequest) -> JSONResponse:
    if not payload.cloud_processing_confirmed:
        raise ApiError(422, "CLOUD_CONFIRMATION_REQUIRED", "检查前请确认同意将 OCR 文字发送到阿里云百炼")
    try:
        result = service.submit_ocr_review(document_id, payload.model)
    except ValueError as exc:
        raise ApiError(422, "OCR_REVIEW_NOT_READY", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.get("/ocr-reviews/{review_id}")
def get_ocr_review(review_id: str) -> dict[str, Any]:
    review = service.store.get_ocr_review(review_id)
    if review is None:
        raise ApiError(404, "OCR_REVIEW_NOT_FOUND", "OCR 检查任务不存在")
    review["issues"] = service.store.get_ocr_review_issues(review_id) if review["status"] == "completed" else []
    return review


@router.get("/documents/{document_id}/ocr-reviews")
def list_ocr_reviews(document_id: str) -> dict[str, Any]:
    if service.store.get_document(document_id) is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return {"items": service.store.list_document_ocr_reviews(document_id)}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = service.store.get_job(job_id)
    if job is None:
        raise ApiError(404, "JOB_NOT_FOUND", "任务不存在")
    return job


@router.get("/documents")
def list_documents(
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    return service.store.paginate_documents(page, page_size)


@router.get("/documents/{document_id}")
def get_document(document_id: str) -> dict[str, Any]:
    document = service.store.get_document(document_id)
    if document is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return document


@router.get("/documents/{document_id}/chunks")
def get_document_chunks(document_id: str) -> dict[str, Any]:
    if service.store.get_document(document_id) is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return {"items": service.store.get_chunks(document_id)}


@router.get("/documents/{document_id}/chunking-recommendation")
def get_chunking_recommendation(document_id: str) -> dict[str, Any]:
    try:
        return service.recommend_chunking(document_id)
    except ValueError as exc:
        raise ApiError(422, "CHUNKING_RECOMMENDATION_NOT_READY", str(exc)) from exc


@router.get("/documents/{document_id}/lineage")
def get_document_lineage(document_id: str) -> dict[str, Any]:
    lineage = service.store.get_document_lineage(document_id)
    if lineage is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return lineage


@router.post("/documents/{document_id}/activate")
def activate_document_version(document_id: str) -> dict[str, Any]:
    try:
        document = service.store.activate_document_version(document_id)
    except ValueError as exc:
        raise ApiError(422, "DOCUMENT_VERSION_NOT_PUBLISHABLE", str(exc)) from exc
    return {
        "document_id": document_id,
        "document_family_id": document["document_family_id"],
        "is_family_active": bool(document["is_family_active"]),
    }


@router.get("/documents/{document_id}/ocr-pages/{page}")
def get_ocr_page_evidence(document_id: str, page: int) -> dict[str, Any]:
    if page < 1:
        raise ApiError(422, "INVALID_PAGE", "页码必须从 1 开始")
    evidence = service.store.get_ocr_page_evidence(document_id, page)
    if evidence is None:
        raise ApiError(404, "OCR_PAGE_NOT_FOUND", "该页面没有 OCR 质量证据")
    return evidence


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_job(job_id: str) -> JSONResponse:
    try:
        result = service.retry_job(job_id)
    except ValueError as exc:
        raise ApiError(422, "JOB_NOT_RETRYABLE", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.patch("/documents/{document_id}/metadata")
def update_document_metadata(document_id: str, payload: MetadataUpdate) -> dict[str, Any]:
    document = service.store.get_document(document_id)
    if document is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    merged = dict(document["metadata"])
    merged.update(payload.values)
    try:
        metadata = service.store.save_metadata(document_id, merged)
    except ValueError as exc:
        raise ApiError(422, "INVALID_METADATA", str(exc)) from exc
    if document.get("vector_collection"):
        service.vector_store.update_metadata(document["vector_collection"], document_id, metadata)
    return {"document_id": document_id, "metadata": metadata, "updated_at": service.store.get_document(document_id)["updated_at"]}


@router.post("/search")
def search(payload: SearchRequest) -> dict[str, Any]:
    try:
        hits = service.search(
            payload.query.strip(), payload.top_k, payload.score_threshold,
            payload.document_ids, payload.metadata_filters,
        )
    except Exception as exc:
        raise ApiError(503, "SEARCH_UNAVAILABLE", f"搜索暂不可用：{exc}") from exc
    return {"query": payload.query, "hits": hits}

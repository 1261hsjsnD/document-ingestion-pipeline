"""表格结构化、字段模板、分页结果和导出 API。"""

from __future__ import annotations

from io import BytesIO
import re
import sqlite3
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from structured_processing.bailian import STRUCTURE_MODELS, StructureServiceError
from structured_processing.export import records_csv, records_json, records_xlsx
from structured_processing.models import StructureField
from structured_processing.validation import validate_record

from .errors import ApiError
from .knowledge_routes import service


router = APIRouter(prefix="/api/v1")


class StructureTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    fields: list[StructureField] = Field(min_length=1, max_length=30)

    @field_validator("fields")
    @classmethod
    def unique_keys(cls, value: list[StructureField]) -> list[StructureField]:
        keys = [item.field_key for item in value]
        if len(keys) != len(set(keys)):
            raise ValueError("字段标识不能重复")
        return value


class SchemaSuggestionRequest(BaseModel):
    table_id: str
    model: Literal["qwen3.7-plus", "qwen3.8-flash", "qwen-plus", "qwen-flash"] = "qwen3.7-plus"
    cloud_processing_confirmed: bool = False


class StructureJobCreate(BaseModel):
    template_id: str | None = None
    table_ids: list[str] = Field(default_factory=list, max_length=100)
    page_numbers: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list, max_length=100)
    model: str | None = Field(default=None, min_length=1, max_length=80)
    cloud_processing_confirmed: bool = False


class StructureResumeRequest(BaseModel):
    cloud_processing_confirmed: bool = False


class StructuredRecordUpdate(BaseModel):
    data: dict[str, Any]
    review_status: Literal["pending", "approved", "corrected", "rejected"] = "corrected"


def _pagination(page: int, page_size: int) -> tuple[int, int]:
    return max(1, page), min(max(1, page_size), 200)


def _require_structure_consent(confirmed: bool) -> None:
    if not confirmed:
        raise ApiError(422, "CLOUD_CONFIRMATION_REQUIRED", "请确认同意将选定的内容发送到阿里云百炼")
    if not service.structured.client.configured:
        raise ApiError(503, "BAILIAN_NOT_CONFIGURED", "未检测到百炼 API Key")


@router.get("/documents/{document_id}/tables")
def list_document_tables(
    document_id: str, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
) -> dict[str, Any]:
    if service.store.get_document(document_id) is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return service.store.list_document_tables(document_id, *_pagination(page, page_size))


@router.get("/tables/{table_id}/rows")
def list_table_rows(
    table_id: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    result = service.store.get_table_rows(table_id, *_pagination(page, page_size))
    if result is None:
        raise ApiError(404, "TABLE_NOT_FOUND", "表格不存在")
    return result


@router.get("/structure-templates")
def list_structure_templates(
    page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
) -> dict[str, Any]:
    return service.store.list_structure_templates(*_pagination(page, page_size))


@router.post("/structure-templates", status_code=status.HTTP_201_CREATED)
def create_structure_template(payload: StructureTemplateCreate) -> dict[str, Any]:
    try:
        return service.store.create_structure_template(
            payload.name.strip(), payload.description.strip(),
            [field.model_dump() for field in payload.fields],
        )
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, "TEMPLATE_EXISTS", "模板名称或字段标识已经存在") from exc


@router.post("/documents/{document_id}/schema-suggestions")
def suggest_schema(document_id: str, payload: SchemaSuggestionRequest) -> dict[str, Any]:
    if not payload.cloud_processing_confirmed:
        raise ApiError(422, "CLOUD_CONFIRMATION_REQUIRED", "请确认同意将表格样例发送到阿里云百炼")
    if not service.structured.client.configured:
        raise ApiError(503, "BAILIAN_NOT_CONFIGURED", "未检测到百炼 API Key")
    try:
        return service.structured.suggest_schema(document_id, payload.table_id, payload.model)
    except StructureServiceError as exc:
        raise ApiError(502, exc.code, exc.safe_message) from exc
    except ValueError as exc:
        raise ApiError(422, "SCHEMA_SUGGESTION_FAILED", str(exc)) from exc


@router.post("/documents/{document_id}/structure-jobs", status_code=status.HTTP_202_ACCEPTED)
def create_structure_job(document_id: str, payload: StructureJobCreate) -> JSONResponse:
    if not payload.table_ids and not payload.page_numbers:
        raise ApiError(422, "STRUCTURE_SELECTION_REQUIRED", "请至少选择一张表格或一页原图")
    if payload.template_id is not None and payload.page_numbers:
        raise ApiError(422, "STRUCTURE_PAGE_REQUIRES_AUTO", "按页识别原图时请选择自动识别列")
    table_ids = list(dict.fromkeys(payload.table_ids))
    page_numbers = list(dict.fromkeys(payload.page_numbers))
    model = payload.model or service.structured.client.default_model
    try:
        requires_cloud = service.structured.requires_cloud(
            document_id, payload.template_id, table_ids, page_numbers=page_numbers,
        )
        if requires_cloud:
            if model not in STRUCTURE_MODELS:
                raise ApiError(422, "UNSUPPORTED_STRUCTURE_MODEL", "不支持的结构化模型")
            _require_structure_consent(payload.cloud_processing_confirmed)
        result = service.structured.submit(
            document_id, payload.template_id, table_ids, model, page_numbers=page_numbers,
        )
    except ValueError as exc:
        raise ApiError(422, "STRUCTURE_NOT_READY", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.get("/structure-jobs/{job_id}")
def get_structure_job(job_id: str) -> dict[str, Any]:
    job = service.store.get_structure_job(job_id)
    if job is None:
        raise ApiError(404, "STRUCTURE_JOB_NOT_FOUND", "结构化任务不存在")
    return job


@router.get("/documents/{document_id}/structure-jobs/latest")
def get_latest_structure_job(document_id: str) -> dict[str, Any]:
    if service.store.get_document(document_id) is None:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
    return {"job": service.store.get_latest_structure_job(document_id)}


@router.post("/structure-jobs/{job_id}/resume", status_code=status.HTTP_202_ACCEPTED)
def resume_structure_job(job_id: str, payload: StructureResumeRequest) -> JSONResponse:
    job = get_structure_job(job_id)
    if not job["resumable"]:
        raise ApiError(409, "STRUCTURE_JOB_NOT_RESUMABLE", "任务当前无法继续")
    if job.get("cloud_required", True):
        _require_structure_consent(payload.cloud_processing_confirmed)
    try:
        result = service.structured.resume(job_id)
    except ValueError as exc:
        raise ApiError(409, "STRUCTURE_JOB_NOT_RESUMABLE", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.post("/structure-jobs/{job_id}/publish", status_code=status.HTTP_202_ACCEPTED)
def publish_structure_index(job_id: str) -> JSONResponse:
    get_structure_job(job_id)
    try:
        result = service.submit_table_index(job_id)
    except ValueError as exc:
        raise ApiError(422, "STRUCTURE_INDEX_NOT_READY", str(exc)) from exc
    return JSONResponse(result, status_code=status.HTTP_202_ACCEPTED)


@router.get("/structure-jobs/{job_id}/records")
def list_structured_records(
    job_id: str, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    if service.store.get_structure_job(job_id) is None:
        raise ApiError(404, "STRUCTURE_JOB_NOT_FOUND", "结构化任务不存在")
    return service.store.list_structured_records(job_id, *_pagination(page, page_size))


@router.patch("/structured-records/{record_id}")
def update_structured_record(record_id: str, payload: StructuredRecordUpdate) -> dict[str, Any]:
    existing = service.store.get_structured_record(record_id)
    if existing is None:
        raise ApiError(404, "STRUCTURED_RECORD_NOT_FOUND", "结构化记录不存在")
    job = service.store.get_structure_job(existing["job_id"])
    if job and job.get("mode") == "generic":
        fields = [
            {"field_key": key, "display_name": existing.get("labels", {}).get(key, key), "value_type": "text"}
            for key in existing["data"]
        ]
        if any(value is not None and not isinstance(value, str) for value in payload.data.values()):
            raise ApiError(422, "INVALID_STRUCTURED_RECORD", "自动识别的单元格值须为文字或空值")
    else:
        template = service.store.get_structure_template(job["template_id"]) if job and job["template_id"] else None
        if template is None:
            raise ApiError(404, "TEMPLATE_NOT_FOUND", "字段模板不存在")
        fields = template["fields"]
    normalized, _, issues = validate_record(payload.data, {}, fields, "")
    if issues:
        raise ApiError(422, "INVALID_STRUCTURED_RECORD", "；".join(issues))
    result = service.store.update_structured_record(record_id, normalized, payload.review_status)
    return result


def _generic_export_columns(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    columns: dict[tuple[str, str], str] = {}
    values = []
    for record in records:
        labels = record.get("labels") or {}
        data = {}
        for key, value in record["data"].items():
            column = (key, labels.get(key, key))
            export_key = columns.setdefault(column, f"field_{len(columns)}")
            data[export_key] = value
        values.append({"data": data})
    fields = [{"field_key": key, "display_name": label} for (_, label), key in columns.items()]
    return values, fields


@router.get("/structure-jobs/{job_id}/export")
def export_structured_records(
    job_id: str, format: Literal["json", "csv", "xlsx"] = "xlsx",
) -> StreamingResponse:
    job = service.store.get_structure_job(job_id)
    if job is None or job["status"] != "completed":
        raise ApiError(422, "STRUCTURE_JOB_NOT_COMPLETE", "结构化任务尚未完成")
    records = service.store.get_all_structured_records(job_id)
    if job.get("mode") == "generic":
        name = "表格结构化结果"
        if format == "json":
            records = [
                {"data": {
                    "locator": item.get("locator", {}),
                    "labels": item.get("labels", {}),
                    "data": item["data"],
                }}
                for item in records
            ]
            fields = []
        else:
            records, fields = _generic_export_columns(records)
    else:
        template = service.store.get_structure_template(job["template_id"]) if job["template_id"] else None
        if template is None:
            raise ApiError(404, "TEMPLATE_NOT_FOUND", "字段模板不存在")
        name, fields = template["name"], template["fields"]
    exporters = {
        "json": (records_json, "application/json", "json"),
        "csv": (lambda value: records_csv(value, fields), "text/csv", "csv"),
        "xlsx": (lambda value: records_xlsx(value, fields), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    }
    exporter, media_type, suffix = exporters[format]
    content = exporter(records)
    safe_name = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", name).strip("_") or "structured"
    filename = quote(f"{safe_name}.{suffix}")
    return StreamingResponse(
        BytesIO(content), media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )

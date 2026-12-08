"""表格结构化任务编排。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import base64
import inspect
from io import BytesIO
from math import isfinite
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any, Callable
from uuid import uuid4

from PIL import Image, ImageOps

from document_processor.ocr.pdf_renderer import PdfRenderer

from .bailian import BailianTableStructurer, StructureServiceError, estimate_structure_cost
from .validation import validate_record


_LOCAL_TABLE_KINDS = {"native", "pdf_layout"}
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


@dataclass(frozen=True, slots=True)
class StructureStep:
    key: str
    page: int | None
    table: dict[str, Any] | None = None
    header: list[list[str]] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)


def _configured_timeout(name: str, value: float | None, default: float) -> float:
    selected = float(os.environ.get(name, default)) if value is None else float(value)
    if not isfinite(selected) or selected <= 0:
        raise ValueError(f"{name} 必须为正数")
    return selected


class TableStructureService:
    BATCH_ROWS = 40

    def __init__(
        self, store: Any, executor: ThreadPoolExecutor | None,
        client: BailianTableStructurer | None = None,
        enqueue: Callable[[str, str, str | None, list[str], str], None] | None = None,
        *, job_timeout_seconds: float | None = None, page_timeout_seconds: float | None = None,
    ) -> None:
        self.store = store
        self.executor = executor
        self.client = client or BailianTableStructurer()
        self.enqueue = enqueue
        self.job_timeout_seconds = _configured_timeout(
            "BAILIAN_STRUCTURE_JOB_TIMEOUT_SECONDS", job_timeout_seconds, 300.0,
        )
        self.page_timeout_seconds = _configured_timeout(
            "BAILIAN_STRUCTURE_PAGE_TIMEOUT_SECONDS", page_timeout_seconds, 60.0,
        )

    def suggest_schema(self, document_id: str, table_id: str, model: str) -> dict[str, Any]:
        table = self.store.get_extracted_table(table_id)
        if not table or table["document_id"] != document_id:
            raise ValueError("表格不存在或不属于当前文档")
        rows = self.store.get_table_rows(table_id, 1, 12)
        payload, usage = self.client.suggest_fields({
            "name": table["name"], "rows": [item["values"] for item in rows["items"]],
        }, model=model)
        return {
            "template_name": payload.template_name,
            "fields": [field.model_dump() for field in payload.fields],
            "model": model, "usage": usage,
            "estimated_cost_cny": estimate_structure_cost(model, usage),
        }

    def _selection(
        self, document_id: str, template_id: str | None, table_ids: list[str],
        page_numbers: list[int] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[int]]:
        document = self.store.get_document(document_id)
        if not document or document["status"] not in {"parsed", "previewed", "completed"}:
            raise ValueError("文档尚未完成解析")
        if template_id is not None and not self.store.get_structure_template(template_id):
            raise ValueError("字段模板不存在")
        pages = sorted(set(page_numbers or []))
        if pages and template_id is not None:
            raise ValueError("页码选择仅用于直接提取表格")
        image_source = document["extension"].lower() in _IMAGE_EXTENSIONS | {".pdf"}
        if pages and not image_source:
            raise ValueError("仅图片和 PDF 支持按页提取")
        if any(page < 1 or page > (document.get("page_count") or 1) for page in pages):
            raise ValueError("所选页码超出文档范围")
        if not table_ids and not pages:
            raise ValueError("请至少选择一个表格或页面")
        tables = []
        for table_id in dict.fromkeys(table_ids):
            table = self.store.get_extracted_table(table_id)
            if not table or table["document_id"] != document_id:
                raise ValueError("所选表格不存在或不属于当前文档")
            if template_id is None and table["source_kind"] not in _LOCAL_TABLE_KINDS:
                if table["source_kind"] != "ocr_text" or not image_source:
                    raise ValueError("所选内容没有可直接读取的表格或页面图像")
                page = int(table["locator"].get("page") or int(table["table_index"]) + 1)
                if not 1 <= page <= (document.get("page_count") or 1):
                    raise ValueError("所选扫描表格的页码超出文档范围")
                pages.append(page)
            tables.append(table)
        return document, tables, sorted(set(pages))

    def requires_cloud(
        self, document_id: str, template_id: str | None, table_ids: list[str],
        *, page_numbers: list[int] | None = None,
    ) -> bool:
        _, _, pages = self._selection(document_id, template_id, table_ids, page_numbers)
        return template_id is not None or bool(pages)

    def submit(
        self, document_id: str, template_id: str | None, table_ids: list[str], model: str,
        *, page_numbers: list[int] | None = None,
    ) -> dict[str, Any]:
        _, tables, pages = self._selection(document_id, template_id, table_ids, page_numbers)
        if self.enqueue is None and self.executor is None:
            raise RuntimeError("结构化任务执行器未配置")
        table_ids = [table["id"] for table in tables]
        job_id = str(uuid4())
        self.store.create_structure_job(
            job_id, document_id, template_id, model, table_ids,
            page_numbers=pages, cloud_required=template_id is not None or bool(pages),
        )
        if self.enqueue is not None:
            self.enqueue(job_id, document_id, template_id, table_ids, model)
        elif self.executor is not None:
            self.executor.submit(self._run, job_id)
        return {"job_id": job_id, "document_id": document_id, "status": "queued", "model": model}

    def resume(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_structure_job(job_id)
        if not job or not self.store.requeue_structure_job(job_id, require_task=self.enqueue is not None):
            raise ValueError("任务当前无法继续，请检查其失败原因和处理状态")
        if self.enqueue is None and self.executor is not None:
            self.executor.submit(self._run, job_id)
        return {"job_id": job_id, "document_id": job["document_id"], "status": "queued", "model": job["model"]}

    def run_persisted(
        self, job_id: str, document_id: str, template_id: str | None,
        table_ids: list[str], model: str,
    ) -> None:
        self._run(job_id, raise_errors=True)

    @staticmethod
    def _jpeg_data_url(document: dict[str, Any], source_row: int) -> str | None:
        path = Path(document["source_path"])
        if not path.is_file():
            return None
        extension = document["extension"].lower()
        image: Image.Image | None = None
        try:
            if extension == ".pdf":
                with PdfRenderer(path.read_bytes()) as renderer:
                    if not 1 <= source_row <= renderer.page_count:
                        return None
                    image = renderer.render_page(source_row - 1)
            elif extension in _IMAGE_EXTENSIONS:
                with Image.open(path) as source:
                    frame_count = int(getattr(source, "n_frames", 1))
                    if not 1 <= source_row <= frame_count:
                        return None
                    source.seek(source_row - 1)
                    image = ImageOps.exif_transpose(source).convert("RGB")
            else:
                return None
            image.thumbnail((2200, 2200))
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=88, optimize=True)
            encoded = base64.b64encode(output.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{encoded}"
        finally:
            if image is not None:
                image.close()

    def _plan(self, job: dict[str, Any]) -> list[StructureStep]:
        steps: list[StructureStep] = []
        generic = job["mode"] == "generic"
        for table_id in job["table_ids"]:
            table = self.store.get_extracted_table(table_id)
            if table is None or table["document_id"] != job["document_id"]:
                raise StructureServiceError("STRUCTURE_SOURCE_MISSING", "原表格已变更，请重新提交任务")
            if generic and table["source_kind"] not in _LOCAL_TABLE_KINDS:
                continue
            all_rows = self.store.get_all_table_rows(table_id)
            header_count = min(max(int(table["header_rows"]), 0), len(all_rows))
            header = [item["values"] for item in all_rows[:header_count]]
            data = all_rows[header_count:]
            batch_size = 1 if table["source_kind"] == "ocr_text" else self.BATCH_ROWS
            for start in range(0, max(len(data), 1), batch_size):
                batch = data[start:start + batch_size]
                page = table["locator"].get("page")
                if page is None and table["source_kind"] == "ocr_text" and batch:
                    page = batch[0]["row_index"] + 1
                steps.append(StructureStep(f"table:{table_id}:{start}", page, table, header, batch))
        steps.extend(StructureStep(f"page:{page}", page) for page in job["page_numbers"])
        return steps

    def _remaining(self, deadline: float, *, step: bool = False) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            if step:
                raise StructureServiceError("STRUCTURE_STEP_TIMEOUT", "当前页或批次已达到处理时限")
            raise StructureServiceError("STRUCTURE_TIMEOUT", "结构化任务已达到总时限")
        return remaining

    @staticmethod
    def _locator(table: dict[str, Any], source_row: int, table_row: int, page: int | None) -> dict[str, Any]:
        locator = {
            **table["locator"], "table_name": table["name"], "table_row": table_row,
            "table": table["locator"].get("table") or table["table_index"] + 1,
            "row_start": source_row, "row_end": source_row,
        }
        if page is not None:
            locator["page"] = page
        return locator

    @staticmethod
    def _column_labels(headers: list[str]) -> dict[str, str]:
        return {
            f"column_{index}": text.strip() or f"第 {index} 列"
            for index, text in enumerate(headers, start=1)
        }

    def _read_native(self, step: StructureStep) -> list[dict[str, Any]]:
        table = step.table
        assert table is not None
        width = table["column_count"]
        labels = self._column_labels([
            " / ".join(row[column] for row in step.header if column < len(row) and row[column].strip())
            for column in range(width)
        ])
        records = []
        for item in step.rows:
            source_row = item["row_index"] + 1
            values = item["values"]
            records.append({
                "source_table_id": table["id"], "source_row": source_row, "labels": labels,
                "locator": self._locator(table, source_row, source_row, step.page),
                "data": {key: values[index] if index < len(values) else None for index, key in enumerate(labels)},
                "confidence": "高",
            })
        return records

    def _image(self, document: dict[str, Any], page: int | None, deadline: float) -> str:
        if page is None:
            raise StructureServiceError("STRUCTURE_SOURCE_MISSING", "无法读取选定页面的原始图像")
        # Isolate image decoding so a native renderer cannot hold the table worker.
        try:
            with TemporaryDirectory(prefix="table-page-") as directory:
                output = Path(directory) / "page.txt"
                command = [
                    sys.executable, "-m", "structured_processing.render_page",
                    str(Path(document["source_path"]).resolve()), document["extension"],
                    str(page), str(output),
                ]
                rendering_env = {key: value for key, value in os.environ.items()
                                 if key.casefold() not in {"dashscope_api_key", "codex"}}
                rendered = subprocess.run(
                    command, cwd=Path(__file__).resolve().parent.parent, env=rendering_env,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=self._remaining(deadline, step=True),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
                )
                if rendered.returncode == 0 and output.is_file():
                    return output.read_text(encoding="ascii")
        except subprocess.TimeoutExpired as exc:
            raise StructureServiceError("STRUCTURE_IMAGE_TIMEOUT", "页面图像渲染超过时限") from exc
        except OSError as exc:
            raise StructureServiceError("STRUCTURE_IMAGE_ERROR", "无法读取选定页面的原始图像") from exc
        raise StructureServiceError("STRUCTURE_SOURCE_MISSING", "无法读取选定页面的原始图像")

    def _read_page(
        self, step: StructureStep, document: dict[str, Any], model: str, deadline: float,
    ) -> tuple[str, list[dict[str, Any]], dict[str, int]]:
        image = self._image(document, step.page, deadline)
        payload, usage = self.client.extract_page_tables(
            image, model=model, timeout_seconds=self._remaining(deadline, step=True),
        )
        if payload.outcome == "unreadable":
            raise StructureServiceError("STRUCTURE_PAGE_UNREADABLE", "原图无法辨认，请更换清晰的文件", usage=usage)
        records = []
        for table_number, table in enumerate(payload.tables, start=1):
            labels = self._column_labels(table.headers)
            for row_number, cells in enumerate(table.rows, start=1):
                records.append({
                    "source_row": row_number, "labels": labels,
                    "data": dict(zip(labels.keys(), cells, strict=True)),
                    "locator": {
                        "page": step.page, "table": table_number, "table_row": row_number,
                        "table_name": table.title or f"表格 {table_number}",
                        "row_start": row_number, "row_end": row_number,
                    },
                    "confidence": "中",
                })
        return payload.outcome, records, usage

    def _read_template(
        self, step: StructureStep, document: dict[str, Any], fields: list[dict[str, Any]],
        model: str, deadline: float,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        table = step.table
        assert table is not None
        if not step.rows:
            return [], {}
        request_rows = [
            {"source_row": item["row_index"] + 1, "cells": item["values"]} for item in step.rows
        ]
        allow_multiple = table["source_kind"] not in _LOCAL_TABLE_KINDS
        image = self._image(document, step.page, deadline) if table["source_kind"] == "ocr_text" else None
        timeout = self._remaining(deadline, step=True)
        structure = self.client.structure_rows
        options = {"timeout_seconds": timeout} if "timeout_seconds" in inspect.signature(structure).parameters else {}
        payload, usage = structure(
            table["name"], step.header, request_rows, fields, model=model,
            allow_multiple_per_source=allow_multiple, image_data_url=image, **options,
        )
        source_by_row = {item["source_row"]: "\t".join(item["cells"]) for item in request_rows}
        labels = {field["field_key"]: field["display_name"] for field in fields}
        seen_rows: set[int] = set()
        records = []
        for item in payload.records:
            source_row = item.source_row
            if source_row is None or source_row not in source_by_row or (not allow_multiple and source_row in seen_rows):
                continue
            seen_rows.add(source_row)
            data, evidence, issues = validate_record(item.data, item.evidence, fields, source_by_row[source_row])
            table_row = len(records) + 1 if image is not None else source_row
            records.append({
                "source_table_id": table["id"], "source_row": source_row, "labels": labels,
                "locator": self._locator(table, table_row, table_row, step.page),
                "data": data, "evidence": evidence, "confidence": item.confidence, "validation": issues,
            })
        if not allow_multiple:
            for source_row in sorted(set(source_by_row) - seen_rows):
                records.append({
                    "source_table_id": table["id"], "source_row": source_row, "labels": labels,
                    "locator": self._locator(table, source_row, source_row, step.page),
                    "data": dict.fromkeys(labels), "confidence": "低",
                    "validation": ["大模型未返回该原始行，请人工处理"],
                })
        records.sort(key=lambda record: record["source_row"])
        return records, usage

    def _run(self, job_id: str, raise_errors: bool = False) -> None:
        if not self.store.set_structure_job_running(job_id):
            return
        deadline = monotonic() + self.job_timeout_seconds
        model = ""
        try:
            job = self.store.get_structure_job(job_id)
            model = job["model"]
            document = self.store.get_document(job["document_id"])
            template_id = job["template_id"]
            template = self.store.get_structure_template(template_id) if template_id is not None else None
            if document is None or (job["mode"] == "template" and template is None):
                raise StructureServiceError("STRUCTURE_SOURCE_MISSING", "原文档或字段模板已变更，请重新提交任务")
            steps = self._plan(job)
            completed = self.store.get_structure_checkpoints(job_id)
            if completed - {step.key for step in steps}:
                raise StructureServiceError("STRUCTURE_PLAN_CHANGED", "待处理内容已变更，请重新提交任务")
            self.store.plan_structure_steps(job_id, len(steps))
            for step in steps:
                if step.key in completed:
                    continue
                self.store.set_current_structure_step(job_id, step.key, step.page)
                step_started = monotonic()
                if step_started >= deadline:
                    raise StructureServiceError("STRUCTURE_TIMEOUT", "结构化任务已达到总时限")
                step_deadline = min(deadline, step_started + self.page_timeout_seconds)
                if template is not None:
                    records, usage = self._read_template(step, document, template["fields"], model, step_deadline)
                    outcome = "tables"
                elif step.table is not None:
                    records, usage, outcome = self._read_native(step), {}, "tables"
                else:
                    outcome, records, usage = self._read_page(step, document, model, step_deadline)
                self.store.checkpoint_structure_step(
                    job_id, step.key, step.page, outcome, records, usage,
                    estimate_structure_cost(model, usage),
                )
            self._remaining(deadline)
            self.store.finish_structure_job(job_id)
        except StructureServiceError as exc:
            self.store.fail_structure_job(
                job_id, exc.code, exc.safe_message, usage=exc.usage,
                estimated_cost_cny=estimate_structure_cost(model, exc.usage), request_id=exc.request_id,
            )
            if raise_errors:
                raise
        except Exception as exc:
            error = StructureServiceError("STRUCTURE_INTERNAL_ERROR", "处理表格时发生内部错误")
            self.store.fail_structure_job(job_id, error.code, error.safe_message)
            if raise_errors:
                raise error from exc

"""文档索引后台任务与语义搜索服务。"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from dataclasses import replace
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from document_processor import DocumentProcessor
from document_processor.exceptions import FileValidationError
from document_processor.isolation import parse_file_isolated
from document_processor.malware import scan_file
from document_processor.table_models import ExtractedTable
from structured_processing import BailianTableStructurer, TableStructureService

from .bailian import BailianBoundaryChunker
from .chunking import create_chunks
from .embeddings import SentenceTransformerEmbedder
from .models import Chunk, ChunkMethod, ChunkingConfig
from .ocr_review import BailianOcrReviewer, REVIEW_MODELS, ReviewServiceError, estimate_review_cost
from .storage import SQLiteStore
from .table_index import TABLE_INDEX_CONFIG, build_table_chunks, row_query_match
from .task_runner import DurableTaskRunner
from .vector_store import QdrantVectorStore


class KnowledgeBaseService:
    PIPELINE_VERSION = "4"

    def __init__(
        self, data_dir: Path, *, processor: DocumentProcessor | None = None,
        embedder: Any | None = None, vector_store: Any | None = None,
        bailian: BailianBoundaryChunker | None = None,
        reviewer: BailianOcrReviewer | None = None,
        structure_client: BailianTableStructurer | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.upload_dir = data_dir / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.store = SQLiteStore(data_dir / "metadata.db")
        self.processor = processor or DocumentProcessor()
        self.use_process_isolation = (
            processor is None and embedder is None and vector_store is None
        )
        local_model = data_dir / "models" / "bge-small-zh-v1.5"
        self.embedder = embedder or SentenceTransformerEmbedder(
            model_path=str(local_model) if local_model.is_dir() else None
        )
        self.vector_store = vector_store or QdrantVectorStore(data_dir / "qdrant")
        self.bailian = bailian or BailianBoundaryChunker()
        self.reviewer = reviewer or BailianOcrReviewer()
        self.structured = TableStructureService(
            self.store, None, structure_client, enqueue=self._enqueue_structure_task,
        )
        self.runner = DurableTaskRunner(
            self.store,
            {
                "parse": self._handle_parse_task,
                "index": self._handle_index_task,
                "table_index": self._run_table_index,
                "full_index": self._handle_full_index_task,
                "ocr_review": self._handle_ocr_review_task,
            },
            self._handle_task_failure,
        )
        self.structure_runner = DurableTaskRunner(
            self.store, {"structure": self._handle_structure_task},
            self._handle_task_failure, name="durable-table-worker",
        )
        # 保留旧属性，避免现有调用方和测试需要迁移。
        self.executor = self

    def shutdown(self, wait: bool = True) -> None:
        self.structure_runner.shutdown(wait=False)
        self.runner.shutdown(wait=wait)
        self.structure_runner.shutdown(wait=wait)

    def close(self) -> None:
        self.shutdown()
        close = getattr(self.vector_store, "close", None)
        if close:
            close()

    @staticmethod
    def _quality_payload(result: Any) -> list[dict[str, Any]]:
        return [item.to_dict() for item in getattr(result, "ocr_details", ())]

    def _parse_saved_document(self, document: dict[str, Any]) -> Any:
        source_path = Path(document["source_path"])
        malware_result = scan_file(source_path)
        if self.use_process_isolation:
            result = parse_file_isolated(source_path, document["filename"])
        else:
            with source_path.open("rb") as stream:
                result = self.processor.process_stream_detailed(stream, document["filename"])
        format_info = dict(result.format_info or {})
        format_info["malware_scan"] = malware_result
        return replace(result, format_info=format_info)

    def _enqueue(self, kind: str, entity_id: str, document_id: str, payload: dict[str, Any], *, max_attempts: int = 2) -> None:
        self.store.enqueue_task(kind, entity_id, document_id, payload, max_attempts=max_attempts)
        runner = getattr(self, "structure_runner" if kind == "structure" else "runner", None)
        if runner is not None:
            runner.notify()

    def _enqueue_structure_task(
        self, job_id: str, document_id: str, template_id: str | None,
        table_ids: list[str], model: str,
    ) -> None:
        self._enqueue(
            "structure", job_id, document_id,
            {"template_id": template_id, "table_ids": table_ids, "model": model},
            max_attempts=1,
        )

    def default_chunking(self) -> ChunkingConfig:
        settings = self.store.get_settings()
        try:
            return ChunkingConfig(
                method=ChunkMethod(settings.get("chunk_method", ChunkMethod.SMART.value)),
                chunk_size=int(settings.get("chunk_size", 380)),
                overlap=int(settings.get("chunk_overlap", 60)),
                semantic_threshold=float(settings.get("semantic_threshold", 0.45)),
            )
        except (ValueError, TypeError):
            return ChunkingConfig()

    def recommend_chunking(self, document_id: str) -> dict[str, Any]:
        """根据解析后的结构给出可覆盖的本地切分建议，不自动调用大模型。"""
        document = self.store.get_document(document_id)
        if not document or document["status"] not in {"parsed", "previewed", "completed"}:
            raise ValueError("文档尚未完成解析")
        extension = str(document.get("extension") or "").lower()
        text = document.get("extracted_text") or ""
        table_page = self.store.list_document_tables(document_id, 1, 100)
        tables = table_page.get("items", [])
        native_tables = [table for table in tables if table.get("source_kind") in {"native", "pdf_layout"}]
        method = ChunkMethod.SMART
        reason = "检测到普通段落结构，推荐按标题、段落和完整句子切分。"
        chunk_size = 380
        overlap = 60
        if extension in {".xlsx", ".xlsm", ".xls", ".csv"} or (
            native_tables and sum(int(table.get("row_count", 0)) for table in native_tables) >= 3
        ):
            method = ChunkMethod.TABLE
            reason = "检测到原生或本地恢复的表格，推荐保留表头并按完整数据行切分。"
            chunk_size, overlap = 320, 0
        elif extension == ".pptx":
            method = ChunkMethod.UNIT
            reason = "检测到演示文稿，推荐保持每张幻灯片的内容边界。"
            chunk_size, overlap = 420, 0
        elif (document.get("page_count") or 0) > 1 and text.count("--- 第 ") >= 2:
            method = ChunkMethod.UNIT
            reason = "检测到多页文档，推荐优先保持页面边界。"
            chunk_size, overlap = 420, 30
        elif re.search(r"(?m)^(?:第[一二三四五六七八九十百0-9]+[章节条]|#{1,6}\s+|[一二三四五六七八九十]+、)", text):
            method = ChunkMethod.SMART
            reason = "检测到章节或标题编号，推荐按层级结构切分。"
        elif len(text) > 12000:
            method = ChunkMethod.FIXED
            reason = "文档较长且缺少稳定标题结构，推荐使用可预测的 Token 窗口。"
            chunk_size, overlap = 420, 80
        quality = document.get("ocr_quality") or []
        low_quality_pages = [item.get("page") for item in quality if float(item.get("quality_score", 1)) < 0.65]
        return {
            "document_id": document_id,
            "recommended": {
                "method": method.value,
                "chunk_size": chunk_size,
                "overlap": overlap,
                "semantic_threshold": 0.45,
            },
            "reason": reason,
            "editable": True,
            "cloud_required": False,
            "low_quality_ocr_pages": low_quality_pages,
            "alternatives": [item.value for item in ChunkMethod if item is not method],
        }

    @staticmethod
    def _tables_for_storage(result: Any) -> tuple[ExtractedTable, ...]:
        tables = list(result.tables)
        if result.ocr_used:
            page_pattern = re.compile(
                r"^--- 第 (\d+) 页 ---(（OCR）)?[ \t]*(?:\r?\n|$)",
                flags=re.MULTILINE,
            )
            markers = list(page_pattern.finditer(result.text))
            bodies_by_page = {
                int(marker.group(1)): result.text[marker.end():
                    markers[index + 1].start() if index + 1 < len(markers) else len(result.text)
                ].strip()
                for index, marker in enumerate(markers) if marker.group(2)
            }
            pages = set(getattr(result, "ocr_pages", ())) | set(bodies_by_page)
            for page in sorted(pages):
                tables.append(ExtractedTable(
                    name=f"第 {page} 页 · 待识别表格",
                    rows=((bodies_by_page.get(page, ""),),), source_kind="ocr_text",
                    locator={"ocr": True, "page": page}, header_rows=0,
                ))
        if tables:
            return tuple(tables)
        bodies: list[tuple[str, ...]] = []
        current: list[str] = []
        for line in result.text.splitlines():
            if line.startswith("--- 第 ") and current:
                body = "\n".join(current).strip()
                if body:
                    bodies.append((body,))
                current = []
            elif not line.startswith("--- 第 "):
                current.append(line)
        body = "\n".join(current).strip()
        if body:
            bodies.append((body,))
        if not bodies and result.text.strip():
            bodies = [(result.text.strip(),)]
        if not bodies:
            return ()
        return (ExtractedTable(
            name="OCR 识别内容" if result.ocr_used else "解析文本",
            rows=tuple(bodies), source_kind="ocr_text" if result.ocr_used else "text",
            locator={"ocr": bool(result.ocr_used)}, header_rows=0,
        ),)

    def remember_chunking(self, config: ChunkingConfig) -> None:
        self.store.set_settings({
            "chunk_method": config.method.value,
            "chunk_size": str(config.chunk_size),
            "chunk_overlap": str(config.overlap),
            "semantic_threshold": str(config.semantic_threshold),
        })

    def submit_parse(
        self, data: bytes, filename: str, metadata: dict[str, Any],
    ) -> dict[str, Any]:
        """仅解析/OCR，让用户在切分前先确认原文。"""
        digest = sha256(data).hexdigest()
        fingerprint = sha256(f"parse:{self.PIPELINE_VERSION}".encode()).hexdigest()
        existing = self.store.find_document(digest, fingerprint)
        if existing:
            self.store.save_metadata(existing["id"], metadata)
            if existing["status"] in {"parsed", "previewed", "completed"} and existing.get("extracted_text") is not None:
                job_id = str(uuid4())
                self.store.create_job(job_id, existing["id"], completed=True)
                return {"document_id": existing["id"], "job_id": job_id, "deduplicated": True}
            if existing["status"] in {"queued", "running"}:
                job = self.store.latest_job(existing["id"])
                if job:
                    return {"document_id": existing["id"], "job_id": job["id"], "deduplicated": True}
            document_id = existing["id"]
            source_path = Path(existing["source_path"])
            source_path.write_bytes(data)
            self.store.reset_document(document_id, str(source_path))
        else:
            document_id = str(uuid4())
            extension = Path(filename).suffix.lower()
            source_path = self.upload_dir / f"{document_id}{extension}"
            source_path.write_bytes(data)
            self.store.create_document(
                document_id, digest, fingerprint, filename, extension, len(data),
                str(source_path), self.default_chunking(), self.embedder.model_name,
            )
            self.store.save_metadata(document_id, metadata)
        job_id = str(uuid4())
        self.store.create_job(job_id, document_id)
        self._enqueue("parse", job_id, document_id, {"filename": filename})
        return {"document_id": document_id, "job_id": job_id, "deduplicated": bool(existing)}

    def _run_parse(self, task: dict[str, Any]) -> None:
        job_id = task["entity_id"]
        document_id = task["document_id"]
        document = self.store.get_document(document_id)
        if document is None:
            raise ValueError("待解析文档不存在")
        self.store.set_document_running(document_id)
        self.store.update_job(job_id, status="running", stage="PREFLIGHT", progress=5)
        self.store.update_processing_step(task["id"], "file_preflight", status="running", progress=5)
        self.store.update_processing_step(task["id"], "document_parse", status="running", progress=15)
        result = self._parse_saved_document(document)
        self.store.update_processing_step(task["id"], "file_preflight", status="completed", progress=100)
        self.store.update_processing_step(task["id"], "document_parse", status="completed", progress=100)
        self.store.heartbeat_task(task["id"])
        self.store.update_job(job_id, status="running", stage="PARSING", progress=55)
        self.store.update_processing_step(
            task["id"], "ocr", status="completed" if result.ocr_used else "skipped", progress=100,
        )
        self.store.update_processing_step(task["id"], "table_extraction", status="running", progress=75)
        self.store.replace_document_tables(document_id, self._tables_for_storage(result))
        quality = self._quality_payload(result)
        self.store.complete_parse(
            document_id, extracted_text=result.text, ocr_used=result.ocr_used,
            page_count=result.page_count, format_info=result.format_info,
            ocr_engine=result.ocr_engine, ocr_quality=quality,
        )
        self.store.update_processing_step(task["id"], "table_extraction", status="completed", progress=100)
        self.store.update_job(job_id, status="completed", stage="PARSED", progress=100)

    def preview_chunks(
        self, document_id: str, config: ChunkingConfig, *, use_llm: bool = False,
    ) -> dict[str, Any]:
        document = self.store.get_document(document_id)
        if not document or document["status"] not in {"parsed", "previewed", "completed"}:
            raise ValueError("文档尚未完成解析")
        text = document.get("extracted_text") or ""
        if not text.strip():
            raise ValueError("文档中没有可切分的文字")
        self.remember_chunking(config)
        provider = "local"
        model = None
        usage: dict[str, int] = {}
        fallback = None
        if use_llm:
            provider = "bailian"
            model = self.bailian.model
            try:
                result = self.bailian.create_chunks(document_id, text, config, self.embedder)
                chunks = result.chunks
                usage = result.usage
                model = result.model
            except Exception as exc:
                fallback = str(exc)[:240]
                local_config = ChunkingConfig(
                    method=ChunkMethod.SMART, chunk_size=config.chunk_size,
                    overlap=config.overlap, semantic_threshold=config.semantic_threshold,
                )
                chunks = create_chunks(document_id, text, local_config, self.embedder)
        else:
            chunks = create_chunks(document_id, text, config, self.embedder)
        if not chunks:
            raise ValueError("文档中没有可用的切片")
        self.store.replace_chunks(document_id, chunks)
        self.store.save_chunk_preview(
            document_id, config, provider=provider, model=model, fallback=fallback,
            usage=usage, chunk_count=len(chunks),
        )
        estimate = round((usage.get("prompt_tokens", 0) * 0.15 + usage.get("completion_tokens", 0) * 1.5) / 1_000_000, 8)
        return {
            "document_id": document_id, "items": self.store.get_chunks(document_id),
            "provider": provider, "model": model, "fallback": fallback,
            "usage": usage, "estimated_cost_cny": estimate,
        }

    def submit_index(self, document_id: str) -> dict[str, Any]:
        document = self.store.get_document(document_id)
        if not document or document["status"] not in {"previewed", "completed"}:
            raise ValueError("请先生成并确认切片预览")
        if not self.store.get_chunks(document_id):
            raise ValueError("没有可向量化的切片")
        job_id = str(uuid4())
        self.store.create_job(job_id, document_id)
        self._enqueue("index", job_id, document_id, {})
        return {"document_id": document_id, "job_id": job_id}

    def submit_table_index(self, structure_job_id: str) -> dict[str, Any]:
        job = self.store.get_structure_job(structure_job_id)
        if not job or job["status"] != "completed":
            raise ValueError("请先完成表格结构化")
        source_id = job["document_id"]
        tables: dict[str, dict[str, Any]] = {}
        counts: dict[str | None, int] = defaultdict(int)
        rows = []
        for record in self.store.get_all_structured_records(structure_job_id):
            review_status = record.get("review_status")
            if review_status == "rejected":
                continue
            if record.get("validation") and review_status not in {"approved", "corrected"}:
                raise ValueError("请先复核标记有校验问题的记录")
            data = record["data"]
            if not any(value is not None and str(value).strip() for value in data.values()):
                raise ValueError("存在无内容的表格记录，请复核或排除后重试")
            table_id = record.get("source_table_id")
            counts[table_id] += 1
            if table_id and table_id not in tables:
                tables[table_id] = self.store.get_extracted_table(table_id) or {}
            table = tables.get(table_id, {})
            locator = {**table.get("locator", {}), **(record.get("locator") or {})}
            locator.setdefault("table", table.get("table_index", 0) + 1)
            locator.setdefault("table_name", table.get("name") or f"表格 {locator['table']}")
            source_row = None if table.get("source_kind") == "ocr_text" else record.get("source_row")
            locator.setdefault("row", locator.get("table_row") or source_row or counts[table_id])
            locator["source_document_id"] = source_id
            rows.append({"data": data, "labels": record.get("labels") or {}, "locator": locator})
        if not rows:
            raise ValueError("没有通过校验的表格记录可用于入库")
        fingerprint_input = json.dumps(
            [source_id, self.embedder.model_name, rows], ensure_ascii=False, separators=(",", ":"),
        )
        fingerprint = "table-index-v1-" + sha256(fingerprint_input.encode("utf-8")).hexdigest()
        result = self.store.queue_table_index(
            source_id, structure_job_id, fingerprint, rows, TABLE_INDEX_CONFIG, self.embedder.model_name,
        )
        self.runner.notify()
        return result

    def _run_table_index(self, task: dict[str, Any]) -> None:
        job_id, document_id = task["entity_id"], task["document_id"]
        job = self.store.get_job(job_id)
        if job is None:
            raise ValueError("待发布任务不存在")
        if job["status"] == "completed":
            return
        document = self.store.get_document(document_id)
        if document is None:
            raise ValueError("待发布文档版本不存在")
        self.store.set_document_indexing(document_id)
        self.store.update_job(job_id, status="running", stage="CHUNKING", progress=10)
        self.store.update_processing_step(task["id"], "chunking", status="running", progress=10)
        payload = task["payload"]
        rows = payload["rows"]
        source_text = document.get("extracted_text") or ""
        chunks = build_table_chunks(document_id, source_text, rows, self.embedder)
        self.store.replace_chunks(document_id, chunks)
        self.store.record_chunk_version(
            document_id, TABLE_INDEX_CONFIG, provider="local", model=None,
            chunk_count=len(chunks), status="completed",
        )
        self.store.save_document_artifact(
            document["current_version_id"], "structured_rows", "table_structure",
            {"source_document_id": payload["source_id"], "structure_job_id": payload["source_job_id"]},
            content=json.dumps(rows, ensure_ascii=False),
        )
        self.store.update_processing_step(task["id"], "chunking", status="completed", progress=100)
        self.store.update_job(job_id, status="running", stage="EMBEDDING", progress=25)
        self.store.update_processing_step(task["id"], "row_index", status="running", progress=25)
        dimension = self.embedder.dimension
        collection = self.vector_store.collection_name(self.embedder.model_name, dimension)
        self.vector_store.ensure_collection(collection, dimension)
        for start in range(0, len(chunks), 128):
            batch = chunks[start:start + 128]
            vectors = self.embedder.encode_documents([chunk.embedding_text for chunk in batch])
            if len(vectors) != len(batch):
                raise RuntimeError("嵌入模型返回的向量数量与切片数量不一致")
            self.store.update_job(
                job_id, status="running", stage="INDEXING",
                progress=30 + 60 * (start + len(batch)) // len(chunks),
            )
            self.vector_store.upsert(collection, batch, vectors, document["metadata"], document["filename"])
            self.store.heartbeat_task(task["id"])
        self.store.update_processing_step(task["id"], "row_index", status="completed", progress=100)
        self.store.publish_index_version(
            document_id, collection=collection, embedding_model=self.embedder.model_name,
            chunk_count=len(chunks), job_id=job_id,
        )

    def _run_index(self, task: dict[str, Any]) -> None:
        job_id = task["entity_id"]
        document_id = task["document_id"]
        document = self.store.get_document(document_id)
        if document is None:
            raise ValueError("待索引文档不存在")
        rows = self.store.get_chunks(document_id)
        chunks = [Chunk(
            id=row["id"], document_id=document_id, index=row["chunk_index"],
            text=row["text"], embedding_text=row["embedding_text"],
            token_count=row["token_count"], locator=row["locator"],
            content_hash=row["content_hash"],
        ) for row in rows]
        self.store.set_document_indexing(document_id)
        self.store.update_job(job_id, status="running", stage="EMBEDDING", progress=25)
        self.store.update_processing_step(task["id"], "embedding", status="running", progress=25)
        vectors = self.embedder.encode_documents([chunk.embedding_text for chunk in chunks])
        self.store.update_processing_step(task["id"], "embedding", status="completed", progress=100)
        self.store.heartbeat_task(task["id"])
        dimension = self.embedder.dimension
        collection = self.vector_store.collection_name(self.embedder.model_name, dimension)
        self.vector_store.ensure_collection(collection, dimension)
        delete_document = getattr(self.vector_store, "delete_document", None)
        if delete_document:
            delete_document(collection, document_id)
        self.store.update_job(job_id, status="running", stage="INDEXING", progress=80)
        self.store.update_processing_step(task["id"], "vector_index", status="running", progress=80)
        metadata = self.store.get_document_metadata(document_id)
        self.vector_store.upsert(collection, chunks, vectors, metadata, document["filename"])
        self.store.complete_index(document_id, collection=collection, chunk_count=len(chunks))
        self.store.mark_index_published(
            document_id, collection=collection, embedding_model=self.embedder.model_name,
        )
        self.store.update_processing_step(task["id"], "vector_index", status="completed", progress=100)
        self.store.update_job(job_id, status="completed", stage="COMPLETED", progress=100)

    def _handle_parse_task(self, task: dict[str, Any]) -> None:
        self._run_parse(task)

    def _handle_index_task(self, task: dict[str, Any]) -> None:
        self._run_index(task)

    def _handle_full_index_task(self, task: dict[str, Any]) -> None:
        self._run(task)

    def _handle_ocr_review_task(self, task: dict[str, Any]) -> None:
        self._run_ocr_review(task)

    def _handle_structure_task(self, task: dict[str, Any]) -> None:
        payload = task["payload"]
        self.store.update_processing_step(task["id"], "table_structure", status="running", progress=10)
        self.structured.run_persisted(
            task["entity_id"], task["document_id"], payload["template_id"],
            list(payload["table_ids"]), payload["model"],
        )
        self.store.update_processing_step(task["id"], "table_structure", status="completed", progress=100)

    def _handle_task_failure(
        self, task: dict[str, Any], exc: Exception, retry: bool,
    ) -> None:
        kind = task["task_kind"]
        entity_id = task["entity_id"]
        document_id = task.get("document_id")
        safe_message = getattr(exc, "safe_message", None) or str(exc)[:500]
        error_code = getattr(exc, "code", None) or type(exc).__name__
        if kind in {"parse", "index", "full_index", "table_index"}:
            if kind in {"parse", "full_index"} and isinstance(exc, FileValidationError) and document_id:
                document = self.store.get_document(document_id)
                if document:
                    source = Path(document["source_path"]).resolve()
                    quarantine_dir = (self.data_dir / "quarantine").resolve()
                    quarantine_dir.mkdir(parents=True, exist_ok=True)
                    uploads_dir = self.upload_dir.resolve()
                    if source.is_file() and source.parent == uploads_dir:
                        target = quarantine_dir / source.name
                        source.replace(target)
                        self.store.quarantine_document(document_id, str(target))
            if retry:
                if kind in {"parse", "full_index"} and document_id:
                    document = self.store.get_document(document_id)
                    if document:
                        self.store.reset_document(document_id, document["source_path"])
                self.store.update_job(
                    entity_id, status="retry_wait", stage="RETRY_WAIT", progress=0,
                    error_code=error_code, error_message=safe_message,
                )
            else:
                if document_id:
                    self.store.fail_document(document_id, error_code)
                self.store.update_job(
                    entity_id, status="failed", stage="FAILED", progress=100,
                    error_code=error_code, error_message=safe_message,
                )
            self.store.update_processing_step(
                task["id"], "task_failure", status="failed", progress=100,
                error_code=error_code, error_message=safe_message,
            )
        elif kind == "ocr_review":
            self.store.fail_ocr_review(entity_id, error_code, safe_message)
        elif kind == "structure":
            self.store.fail_structure_job(entity_id, error_code, safe_message)

    def retry_job(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if job is None:
            raise ValueError("任务不存在")
        if job["status"] != "failed":
            raise ValueError("只有失败任务可以重试")
        if not self.store.retry_task_for_entity(job_id):
            raise ValueError("该任务没有可恢复的持久任务记录")
        document = self.store.get_document(job["document_id"])
        if document and document["status"] == "failed":
            self.store.reset_document(document["id"], document["source_path"])
        self.store.update_job(
            job_id, status="queued", stage="RETRYING", progress=0,
            error_code=None, error_message=None,
        )
        self.runner.notify()
        return {"job_id": job_id, "status": "queued"}

    def submit_ocr_review(self, document_id: str, model: str = "qwen-plus") -> dict[str, Any]:
        document = self.store.get_document(document_id)
        if not document:
            raise ValueError("文档不存在")
        if document["status"] not in {"parsed", "previewed", "completed"}:
            raise ValueError("文档尚未完成解析")
        if not document.get("ocr_used"):
            raise ValueError("该文档未使用 OCR，无需扫描结果检查")
        if not (document.get("extracted_text") or "").strip():
            raise ValueError("没有可检查的 OCR 文字")
        if model not in REVIEW_MODELS:
            raise ValueError("不支持的审校模型")
        if not self.reviewer.configured:
            raise ValueError("未配置百炼 API Key")
        review_id = str(uuid4())
        self.store.create_ocr_review(review_id, document_id, model)
        self._enqueue("ocr_review", review_id, document_id, {"model": model}, max_attempts=1)
        return {"review_id": review_id, "document_id": document_id, "status": "queued", "model": model}

    def _run_ocr_review(self, task: dict[str, Any]) -> None:
        review_id = task["entity_id"]
        document_id = task["document_id"]
        model = task["payload"]["model"]
        self.store.set_ocr_review_running(review_id)
        self.store.update_processing_step(task["id"], "ocr_semantic_review", status="running", progress=10)
        document = self.store.get_document(document_id)
        if document is None:
            raise ValueError("OCR 检查引用的文档不存在")
        result = self.reviewer.review(document["extracted_text"], model=model)
        self.store.complete_ocr_review(
            review_id, result.issues, result.usage,
            estimate_review_cost(result.model, result.usage), result.rejected_count,
        )
        self.store.update_processing_step(task["id"], "ocr_semantic_review", status="completed", progress=100)

    def submit(
        self, data: bytes, filename: str, config: ChunkingConfig,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        digest = sha256(data).hexdigest()
        fingerprint = sha256(json.dumps({
            "version": self.PIPELINE_VERSION,
            "method": config.method.value,
            "chunk_size": config.chunk_size,
            "overlap": config.overlap,
            "semantic_threshold": config.semantic_threshold,
            "model": self.embedder.model_name,
        }, sort_keys=True).encode()).hexdigest()
        existing = self.store.find_document(digest, fingerprint)
        self.remember_chunking(config)
        if existing:
            saved_metadata = self.store.save_metadata(existing["id"], metadata)
            if existing["status"] == "completed" and existing.get("vector_collection"):
                self.vector_store.update_metadata(existing["vector_collection"], existing["id"], saved_metadata)
                job_id = str(uuid4())
                self.store.create_job(job_id, existing["id"], completed=True)
                return {"document_id": existing["id"], "job_id": job_id, "deduplicated": True}
            if existing["status"] in {"queued", "running"}:
                job = self.store.latest_job(existing["id"])
                if job:
                    return {"document_id": existing["id"], "job_id": job["id"], "deduplicated": True}
            document_id = existing["id"]
            job_id = str(uuid4())
            source_path = Path(existing["source_path"])
            source_path.write_bytes(data)
            self.store.reset_document(document_id, str(source_path))
            self.store.create_job(job_id, document_id)
            self._enqueue("full_index", job_id, document_id, {
                "method": config.method.value, "chunk_size": config.chunk_size,
                "overlap": config.overlap, "semantic_threshold": config.semantic_threshold,
            })
            return {"document_id": document_id, "job_id": job_id, "deduplicated": True}

        document_id = str(uuid4())
        job_id = str(uuid4())
        extension = Path(filename).suffix.lower()
        source_path = self.upload_dir / f"{document_id}{extension}"
        source_path.write_bytes(data)
        self.store.create_document(
            document_id, digest, fingerprint, filename, extension, len(data),
            str(source_path), config, self.embedder.model_name,
        )
        self.store.save_metadata(document_id, metadata)
        self.store.create_job(job_id, document_id)
        self._enqueue("full_index", job_id, document_id, {
            "method": config.method.value, "chunk_size": config.chunk_size,
            "overlap": config.overlap, "semantic_threshold": config.semantic_threshold,
        })
        return {"document_id": document_id, "job_id": job_id, "deduplicated": False}

    def _run(self, task: dict[str, Any]) -> None:
        job_id = task["entity_id"]
        document_id = task["document_id"]
        payload = task["payload"]
        config = ChunkingConfig(
            method=ChunkMethod(payload["method"]), chunk_size=int(payload["chunk_size"]),
            overlap=int(payload["overlap"]),
            semantic_threshold=float(payload.get("semantic_threshold", 0.45)),
        )
        document = self.store.get_document(document_id)
        if document is None:
            raise ValueError("待处理文档不存在")
        self.store.set_document_running(document_id)
        self.store.update_job(job_id, status="running", stage="PREFLIGHT", progress=5)
        self.store.update_processing_step(task["id"], "file_preflight", status="running", progress=5)
        self.store.update_processing_step(task["id"], "document_parse", status="running", progress=15)
        result = self._parse_saved_document(document)
        self.store.update_processing_step(task["id"], "file_preflight", status="completed", progress=100)
        self.store.update_processing_step(task["id"], "document_parse", status="completed", progress=100)
        self.store.update_processing_step(
            task["id"], "ocr", status="completed" if result.ocr_used else "skipped", progress=100,
        )
        self.store.update_processing_step(task["id"], "table_extraction", status="running", progress=30)
        self.store.replace_document_tables(document_id, self._tables_for_storage(result))
        self.store.update_processing_step(task["id"], "table_extraction", status="completed", progress=100)

        self.store.update_job(job_id, status="running", stage="CHUNKING", progress=40)
        self.store.update_processing_step(task["id"], "chunking", status="running", progress=40)
        chunks = create_chunks(document_id, result.text, config, self.embedder)
        if not chunks:
            raise ValueError("文档中没有可用于向量化的文字")
        self.store.replace_chunks(document_id, chunks)
        self.store.record_chunk_version(
            document_id, config, provider="local", model=None,
            chunk_count=len(chunks), status="completed",
        )
        self.store.update_processing_step(task["id"], "chunking", status="completed", progress=100)
        self.store.heartbeat_task(task["id"])

        self.store.update_job(job_id, status="running", stage="EMBEDDING", progress=60)
        self.store.update_processing_step(task["id"], "embedding", status="running", progress=60)
        vectors = self.embedder.encode_documents([chunk.embedding_text for chunk in chunks])
        self.store.update_processing_step(task["id"], "embedding", status="completed", progress=100)
        dimension = self.embedder.dimension
        collection = self.vector_store.collection_name(self.embedder.model_name, dimension)
        self.vector_store.ensure_collection(collection, dimension)
        delete_document = getattr(self.vector_store, "delete_document", None)
        if delete_document:
            delete_document(collection, document_id)

        self.store.update_job(job_id, status="running", stage="INDEXING", progress=85)
        self.store.update_processing_step(task["id"], "vector_index", status="running", progress=85)
        metadata = self.store.get_document_metadata(document_id)
        self.vector_store.upsert(collection, chunks, vectors, metadata, document["filename"])
        quality = self._quality_payload(result)
        self.store.complete_document(
            document_id, extracted_text=result.text, ocr_used=result.ocr_used,
            page_count=result.page_count, chunk_count=len(chunks), collection=collection,
            format_info=result.format_info, ocr_engine=result.ocr_engine, ocr_quality=quality,
        )
        self.store.mark_index_published(
            document_id, collection=collection, embedding_model=self.embedder.model_name,
        )
        self.store.update_processing_step(task["id"], "vector_index", status="completed", progress=100)
        self.store.update_job(job_id, status="completed", stage="COMPLETED", progress=100)

    def search(
        self, query: str, top_k: int = 10, score_threshold: float | None = None,
        document_ids: list[str] | None = None,
        metadata_filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        effective_document_ids = list(document_ids or [])
        documents = [self.store.get_document(item) for item in effective_document_ids]
        collections = {item["vector_collection"] for item in documents if item and item.get("vector_collection")}
        if effective_document_ids and not collections:
            return []
        if not collections:
            active_documents = self.store.list_published_documents()
            collections = {item["vector_collection"] for item in active_documents}
            effective_document_ids = [item["id"] for item in active_documents]
        vector = self.embedder.encode_query(query)
        hits: list[dict[str, Any]] = []
        candidate_count = max(top_k, min(top_k * 4, 100))
        for collection in collections:
            hits.extend(self.vector_store.search(
                collection, vector, candidate_count, score_threshold, effective_document_ids, metadata_filters
            ))
        chunks = self.store.get_chunks_by_ids([item["id"] for item in hits])
        def rank(hit: dict[str, Any]) -> tuple[int, float]:
            chunk = chunks.get(hit["id"])
            return (row_query_match(query, chunk) if chunk else 0, hit["score"])

        hits.sort(key=rank, reverse=True)
        result = []
        for hit in hits:
            chunk = chunks.get(hit["id"])
            if chunk:
                result.append({
                    "chunk_id": chunk["id"], "document_id": chunk["document_id"],
                    "filename": chunk["filename"], "text": chunk["text"],
                    "locator": chunk["locator"], "score": hit["score"],
                    "metadata": hit["payload"].get("metadata", {}),
                })
                if len(result) == top_k:
                    break
        return result

"""SQLite 元数据、任务和切片存储。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Any, Iterator
from uuid import NAMESPACE_URL, uuid4, uuid5

from .models import Chunk, ChunkingConfig
from .review_models import ReviewIssue
from document_processor.table_models import ExtractedTable


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_lock = Lock()
        self._initialize()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._init_lock, self.connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS metadata_fields (
                    id TEXT PRIMARY KEY,
                    field_key TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    value_type TEXT NOT NULL,
                    default_value TEXT,
                    required INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    pipeline_fingerprint TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    source_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ocr_used INTEGER NOT NULL DEFAULT 0,
                    page_count INTEGER,
                    extracted_text TEXT,
                    chunk_method TEXT NOT NULL,
                    chunk_size INTEGER NOT NULL,
                    overlap INTEGER NOT NULL,
                    embedding_model TEXT NOT NULL,
                    vector_collection TEXT,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(sha256, pipeline_fingerprint)
                );
                CREATE TABLE IF NOT EXISTS document_metadata (
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    field_id TEXT NOT NULL REFERENCES metadata_fields(id),
                    value TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(document_id, field_id)
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    progress INTEGER NOT NULL,
                    error_code TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    embedding_text TEXT NOT NULL,
                    token_count INTEGER NOT NULL,
                    locator_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(document_id, chunk_index)
                );
                CREATE TABLE IF NOT EXISTS ocr_reviews (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    model TEXT NOT NULL,
                    issue_count INTEGER NOT NULL DEFAULT 0,
                    rejected_count INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_cny REAL NOT NULL DEFAULT 0,
                    error_code TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS ocr_review_issues (
                    id TEXT PRIMARY KEY,
                    review_id TEXT NOT NULL REFERENCES ocr_reviews(id) ON DELETE CASCADE,
                    issue_index INTEGER NOT NULL,
                    page INTEGER,
                    source_excerpt TEXT NOT NULL,
                    suggested_text TEXT NOT NULL,
                    issue_type TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    start_offset INTEGER NOT NULL,
                    end_offset INTEGER NOT NULL,
                    UNIQUE(review_id, issue_index)
                );
                CREATE TABLE IF NOT EXISTS extracted_tables (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    table_index INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    locator_json TEXT NOT NULL,
                    header_rows INTEGER NOT NULL DEFAULT 1,
                    row_count INTEGER NOT NULL,
                    column_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(document_id, table_index)
                );
                CREATE TABLE IF NOT EXISTS extracted_table_rows (
                    table_id TEXT NOT NULL REFERENCES extracted_tables(id) ON DELETE CASCADE,
                    row_index INTEGER NOT NULL,
                    values_json TEXT NOT NULL,
                    PRIMARY KEY(table_id, row_index)
                );
                CREATE TABLE IF NOT EXISTS structure_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS structure_template_fields (
                    id TEXT PRIMARY KEY,
                    template_id TEXT NOT NULL REFERENCES structure_templates(id) ON DELETE CASCADE,
                    field_key TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    value_type TEXT NOT NULL,
                    required INTEGER NOT NULL DEFAULT 0,
                    description TEXT NOT NULL DEFAULT '',
                    enum_json TEXT,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(template_id, field_key)
                );
                CREATE TABLE IF NOT EXISTS structure_jobs (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    template_id TEXT REFERENCES structure_templates(id) ON DELETE SET NULL,
                    status TEXT NOT NULL,
                    model TEXT NOT NULL,
                    table_ids_json TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_cny REAL NOT NULL DEFAULT 0,
                    record_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS structured_records (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES structure_jobs(id) ON DELETE CASCADE,
                    record_index INTEGER NOT NULL,
                    source_table_id TEXT REFERENCES extracted_tables(id) ON DELETE SET NULL,
                    source_row INTEGER,
                    data_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    validation_json TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(job_id, record_index)
                );
                CREATE TABLE IF NOT EXISTS structure_checkpoints (
                    job_id TEXT NOT NULL REFERENCES structure_jobs(id) ON DELETE CASCADE,
                    step_key TEXT NOT NULL,
                    page_number INTEGER,
                    outcome TEXT NOT NULL,
                    request_id TEXT,
                    completed_at TEXT NOT NULL,
                    PRIMARY KEY(job_id, step_key)
                );
                CREATE TABLE IF NOT EXISTS structured_record_edits (
                    id TEXT PRIMARY KEY,
                    record_id TEXT NOT NULL REFERENCES structured_records(id) ON DELETE CASCADE,
                    before_json TEXT NOT NULL,
                    after_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS document_versions (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    version_number INTEGER NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    pipeline_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    inspection_json TEXT,
                    parser_name TEXT,
                    parser_version TEXT,
                    ocr_engine TEXT,
                    ocr_quality_json TEXT,
                    human_reviewed INTEGER NOT NULL DEFAULT 0,
                    parent_version_id TEXT REFERENCES document_versions(id),
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    UNIQUE(document_id, version_number)
                );
                CREATE TABLE IF NOT EXISTS document_artifacts (
                    id TEXT PRIMARY KEY,
                    version_id TEXT NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
                    artifact_kind TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    storage_path TEXT,
                    content_sha256 TEXT,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(version_id, artifact_kind, stage)
                );
                CREATE TABLE IF NOT EXISTS chunk_versions (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    document_version_id TEXT REFERENCES document_versions(id) ON DELETE SET NULL,
                    version_number INTEGER NOT NULL,
                    method TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT,
                    prompt_version TEXT,
                    chunk_count INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    published_at TEXT,
                    UNIQUE(document_id, version_number)
                );
                CREATE TABLE IF NOT EXISTS index_versions (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    chunk_version_id TEXT REFERENCES chunk_versions(id) ON DELETE SET NULL,
                    version_number INTEGER NOT NULL,
                    embedding_model TEXT NOT NULL,
                    vector_collection TEXT NOT NULL,
                    status TEXT NOT NULL,
                    published INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    published_at TEXT,
                    UNIQUE(document_id, version_number)
                );
                CREATE TABLE IF NOT EXISTS task_queue (
                    id TEXT PRIMARY KEY,
                    task_kind TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 100,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 2,
                    retryable INTEGER NOT NULL DEFAULT 1,
                    heartbeat_at TEXT,
                    next_run_at TEXT NOT NULL,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    UNIQUE(task_kind, entity_id)
                );
                CREATE TABLE IF NOT EXISTS processing_steps (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL REFERENCES task_queue(id) ON DELETE CASCADE,
                    step_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT,
                    error_message TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(task_id, step_name)
                );
                CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(sha256, pipeline_fingerprint);
                CREATE INDEX IF NOT EXISTS idx_chunks_document ON chunks(document_id, chunk_index);
                CREATE INDEX IF NOT EXISTS idx_jobs_document ON jobs(document_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_ocr_reviews_document ON ocr_reviews(document_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_ocr_review_issues_review ON ocr_review_issues(review_id, issue_index);
                CREATE INDEX IF NOT EXISTS idx_extracted_tables_document ON extracted_tables(document_id, table_index);
                CREATE INDEX IF NOT EXISTS idx_extracted_rows_table ON extracted_table_rows(table_id, row_index);
                CREATE INDEX IF NOT EXISTS idx_structure_jobs_document ON structure_jobs(document_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_structured_records_job ON structured_records(job_id, record_index);
                CREATE INDEX IF NOT EXISTS idx_document_versions_document ON document_versions(document_id, version_number);
                CREATE INDEX IF NOT EXISTS idx_artifacts_version ON document_artifacts(version_id, artifact_kind);
                CREATE INDEX IF NOT EXISTS idx_chunk_versions_document ON chunk_versions(document_id, version_number);
                CREATE INDEX IF NOT EXISTS idx_index_versions_document ON index_versions(document_id, version_number);
                CREATE INDEX IF NOT EXISTS idx_task_queue_claim ON task_queue(status, next_run_at, priority, created_at);
                CREATE INDEX IF NOT EXISTS idx_processing_steps_task ON processing_steps(task_id, updated_at);
                """
            )
            # 兼容已有数据库：仅追加二阶段流程所需列，不重建表。
            document_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(documents)")
            }
            migrations = {
                "preview_provider": "TEXT",
                "preview_model": "TEXT",
                "preview_fallback": "TEXT",
                "preview_usage_json": "TEXT",
                "current_version_id": "TEXT",
                "current_chunk_version_id": "TEXT",
                "current_index_version_id": "TEXT",
                "detected_mime": "TEXT",
                "inspection_status": "TEXT",
                "ocr_quality_json": "TEXT",
                "document_family_id": "TEXT",
                "is_family_active": "INTEGER NOT NULL DEFAULT 0",
            }
            for column, definition in migrations.items():
                if column not in document_columns:
                    db.execute(f"ALTER TABLE documents ADD COLUMN {column} {definition}")
            task_columns = {row["name"] for row in db.execute("PRAGMA table_info(task_queue)")}
            if "retryable" not in task_columns:
                db.execute("ALTER TABLE task_queue ADD COLUMN retryable INTEGER NOT NULL DEFAULT 1")
            structure_job_columns = {row["name"] for row in db.execute("PRAGMA table_info(structure_jobs)")}
            for column, definition in {
                "mode": "TEXT NOT NULL DEFAULT 'template'",
                "page_numbers_json": "TEXT NOT NULL DEFAULT '[]'",
                "cloud_required": "INTEGER NOT NULL DEFAULT 1",
                "total_steps": "INTEGER NOT NULL DEFAULT 0",
                "completed_steps": "INTEGER NOT NULL DEFAULT 0",
                "current_page": "INTEGER",
                "current_step": "TEXT",
                "failed_page": "INTEGER",
                "failed_step": "TEXT",
                "last_request_id": "TEXT",
            }.items():
                if column not in structure_job_columns:
                    db.execute(f"ALTER TABLE structure_jobs ADD COLUMN {column} {definition}")
            structure_record_columns = {row["name"] for row in db.execute("PRAGMA table_info(structured_records)")}
            for column in ("locator_json", "labels_json"):
                if column not in structure_record_columns:
                    db.execute(f"ALTER TABLE structured_records ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
            # 相同原件、不同流水线配置属于同一版本族；历史处理记录保持独立。
            families: dict[str, str] = {}
            for row in db.execute("SELECT id,sha256,document_family_id FROM documents ORDER BY created_at,id"):
                family_id = families.setdefault(row["sha256"], row["document_family_id"] or row["id"])
                if row["document_family_id"] != family_id:
                    db.execute(
                        "UPDATE documents SET document_family_id=? WHERE id=?",
                        (family_id, row["id"]),
                    )
            for family_row in db.execute(
                "SELECT DISTINCT document_family_id FROM documents WHERE document_family_id IS NOT NULL"
            ).fetchall():
                family_id = family_row["document_family_id"]
                active_count = int(db.execute(
                    "SELECT COUNT(*) FROM documents WHERE document_family_id=? AND is_family_active=1",
                    (family_id,),
                ).fetchone()[0])
                if active_count == 0:
                    candidate = db.execute(
                        """SELECT id FROM documents WHERE document_family_id=?
                        ORDER BY CASE WHEN status='completed' AND vector_collection IS NOT NULL THEN 0 ELSE 1 END,
                        updated_at DESC LIMIT 1""",
                        (family_id,),
                    ).fetchone()
                    if candidate:
                        db.execute(
                            "UPDATE documents SET is_family_active=1 WHERE id=?",
                            (candidate["id"],),
                        )
            now = utc_now()
            db.execute(
                "INSERT OR IGNORE INTO schema_migrations(version,name,applied_at) VALUES(6,?,?)",
                ("structure_checkpoints_and_table_index", now),
            )
            db.execute(
                """UPDATE task_queue SET
                status=CASE WHEN retryable=1 AND attempt_count<max_attempts THEN 'queued' ELSE 'failed' END,
                heartbeat_at=NULL,next_run_at=?,
                last_error=CASE WHEN retryable=1 AND attempt_count<max_attempts
                    THEN 'SERVICE_RESTARTED: 服务重启后自动恢复'
                    ELSE 'SERVICE_RESTARTED_RETRY_EXHAUSTED: 服务重启且没有安全重试次数' END,
                finished_at=CASE WHEN retryable=1 AND attempt_count<max_attempts THEN NULL ELSE ? END
                WHERE status='running'""",
                (now, now),
            )
            db.execute(
                "UPDATE jobs SET status='queued',stage='RECOVERING',error_code=NULL,error_message=NULL," 
                "finished_at=NULL WHERE status IN ('running','retry_wait') AND id IN "
                "(SELECT entity_id FROM task_queue WHERE task_kind IN ('parse','index','full_index','table_index') "
                "AND status='queued')"
            )
            db.execute(
                """UPDATE jobs SET status='failed',stage='FAILED',progress=100,
                error_code='SERVICE_RESTARTED_RETRY_EXHAUSTED',
                error_message='服务重启时任务没有剩余的安全重试次数',finished_at=?
                WHERE status IN ('running','retry_wait') AND id IN
                (SELECT entity_id FROM task_queue WHERE task_kind IN ('parse','index','full_index','table_index')
                AND status='failed')""",
                (now,),
            )
            db.execute(
                "UPDATE ocr_reviews SET status='queued',error_code=NULL,error_message=NULL,finished_at=NULL "
                "WHERE status='running' AND id IN (SELECT entity_id FROM task_queue "
                "WHERE task_kind='ocr_review' AND status='queued')"
            )
            db.execute(
                """UPDATE ocr_reviews SET status='failed',error_code='SERVICE_RESTARTED_AMBIGUOUS',
                error_message='云端检查在服务重启时中断，为避免重复计费未自动重试',finished_at=?
                WHERE status='running' AND id IN (SELECT entity_id FROM task_queue
                WHERE task_kind='ocr_review' AND status='failed')""",
                (now,),
            )
            db.execute(
                "UPDATE structure_jobs SET status='queued',error_code=NULL,error_message=NULL,finished_at=NULL "
                "WHERE status='running' AND id IN (SELECT entity_id FROM task_queue "
                "WHERE task_kind='structure' AND status='queued')"
            )
            db.execute(
                """UPDATE structure_jobs SET status='failed',error_code='SERVICE_RESTARTED_AMBIGUOUS',
                error_message='结构化在服务重启时中断，请确认后从未完成的步骤继续',finished_at=?,
                failed_page=current_page,failed_step=current_step,current_page=NULL,current_step=NULL
                WHERE status='running' AND id IN (SELECT entity_id FROM task_queue
                WHERE task_kind='structure' AND status='failed')""",
                (now,),
            )
            db.execute(
                "INSERT OR IGNORE INTO schema_migrations(version,name,applied_at) VALUES(4,?,?)",
                ("durable_pipeline_and_version_lineage", now),
            )
            # 为升级前已经存在的文档补建只读的历史版本，不改动原文和索引。
            legacy_documents = db.execute(
                "SELECT * FROM documents WHERE current_version_id IS NULL"
            ).fetchall()
            for document in legacy_documents:
                version_id = str(uuid4())
                completed = document["status"] in {"parsed", "previewed", "completed"}
                version_status = "completed" if document["status"] == "completed" else (
                    "parsed" if completed else document["status"]
                )
                db.execute(
                    """INSERT INTO document_versions(
                    id,document_id,version_number,source_sha256,pipeline_version,status,
                    parser_name,parser_version,human_reviewed,created_at,completed_at
                    ) VALUES(?,?,?,?,?,?,?,?,0,?,?)""",
                    (version_id, document["id"], 1, document["sha256"], "legacy-v3",
                     version_status, "document_processor", "3", document["created_at"],
                     document["updated_at"] if completed else None),
                )
                db.execute(
                    "UPDATE documents SET current_version_id=? WHERE id=?",
                    (version_id, document["id"]),
                )
                if document["extracted_text"]:
                    db.execute(
                        """INSERT INTO document_artifacts(
                        id,version_id,artifact_kind,stage,content_sha256,metadata_json,created_at
                        ) VALUES(?,?, 'extracted_text','legacy_import',?,?,?)""",
                        (str(uuid4()), version_id,
                         sha256(document["extracted_text"].encode("utf-8")).hexdigest(),
                         json.dumps({"migrated": True}, ensure_ascii=False), document["updated_at"]),
                    )
                chunk_version_id = None
                if int(document["chunk_count"] or 0) > 0:
                    chunk_version_id = str(uuid4())
                    config_json = json.dumps({
                        "method": document["chunk_method"],
                        "chunk_size": document["chunk_size"],
                        "overlap": document["overlap"],
                        "semantic_threshold": 0.45,
                    }, ensure_ascii=False, sort_keys=True)
                    db.execute(
                        """INSERT INTO chunk_versions(
                        id,document_id,document_version_id,version_number,method,config_json,
                        provider,model,prompt_version,chunk_count,status,created_at,published_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (chunk_version_id, document["id"], version_id, 1,
                         document["chunk_method"], config_json,
                         document["preview_provider"] or "legacy",
                         document["preview_model"], None, document["chunk_count"],
                         "completed" if document["status"] == "completed" else "previewed",
                         document["updated_at"],
                         document["updated_at"] if document["status"] == "completed" else None),
                    )
                    db.execute(
                        "UPDATE documents SET current_chunk_version_id=? WHERE id=?",
                        (chunk_version_id, document["id"]),
                    )
                if document["vector_collection"]:
                    index_version_id = str(uuid4())
                    db.execute(
                        """INSERT INTO index_versions(
                        id,document_id,chunk_version_id,version_number,embedding_model,
                        vector_collection,status,published,created_at,published_at
                        ) VALUES(?,?,?,?,?,?,'published',1,?,?)""",
                        (index_version_id, document["id"], chunk_version_id, 1,
                         document["embedding_model"], document["vector_collection"],
                         document["updated_at"], document["updated_at"]),
                    )
                    db.execute(
                        "UPDATE documents SET current_index_version_id=? WHERE id=?",
                        (index_version_id, document["id"]),
                    )
            # 兼容已经补建文档版本、但尚未补建切分/索引谱系的早期 v4 数据库。
            missing_chunks = db.execute(
                """SELECT * FROM documents WHERE current_version_id IS NOT NULL
                AND current_chunk_version_id IS NULL AND chunk_count>0"""
            ).fetchall()
            for document in missing_chunks:
                chunk_version_id = str(uuid4())
                config_json = json.dumps({
                    "method": document["chunk_method"], "chunk_size": document["chunk_size"],
                    "overlap": document["overlap"], "semantic_threshold": 0.45,
                }, ensure_ascii=False, sort_keys=True)
                db.execute(
                    """INSERT INTO chunk_versions(
                    id,document_id,document_version_id,version_number,method,config_json,
                    provider,model,chunk_count,status,created_at,published_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (chunk_version_id, document["id"], document["current_version_id"], 1,
                     document["chunk_method"], config_json,
                     document["preview_provider"] or "legacy", document["preview_model"],
                     document["chunk_count"],
                     "completed" if document["status"] == "completed" else "previewed",
                     document["updated_at"],
                     document["updated_at"] if document["status"] == "completed" else None),
                )
                db.execute(
                    "UPDATE documents SET current_chunk_version_id=? WHERE id=?",
                    (chunk_version_id, document["id"]),
                )
            missing_indexes = db.execute(
                """SELECT * FROM documents WHERE current_index_version_id IS NULL
                AND vector_collection IS NOT NULL"""
            ).fetchall()
            for document in missing_indexes:
                index_version_id = str(uuid4())
                db.execute(
                    """INSERT INTO index_versions(
                    id,document_id,chunk_version_id,version_number,embedding_model,
                    vector_collection,status,published,created_at,published_at
                    ) VALUES(?,?,?,?,?,?,'published',1,?,?)""",
                    (index_version_id, document["id"], document["current_chunk_version_id"], 1,
                     document["embedding_model"], document["vector_collection"],
                     document["updated_at"], document["updated_at"]),
                )
                db.execute(
                    "UPDATE documents SET current_index_version_id=? WHERE id=?",
                    (index_version_id, document["id"]),
                )
            missing_artifact_files = db.execute(
                """SELECT a.id,a.version_id,a.artifact_kind,a.stage,d.extracted_text
                FROM document_artifacts a JOIN document_versions v ON v.id=a.version_id
                JOIN documents d ON d.id=v.document_id
                WHERE a.storage_path IS NULL AND a.artifact_kind='extracted_text'
                AND d.extracted_text IS NOT NULL"""
            ).fetchall()
            for artifact in missing_artifact_files:
                artifact_dir = self.path.parent / "artifacts" / artifact["version_id"]
                artifact_dir.mkdir(parents=True, exist_ok=True)
                target = artifact_dir / "legacy_import-extracted_text.txt"
                temporary = target.with_suffix(".tmp")
                payload = artifact["extracted_text"].encode("utf-8")
                temporary.write_bytes(payload)
                temporary.replace(target)
                db.execute(
                    "UPDATE document_artifacts SET storage_path=?,content_sha256=? WHERE id=?",
                    (str(target), sha256(payload).hexdigest(), artifact["id"]),
                )
            artifact_hash_migration = db.execute(
                "SELECT 1 FROM schema_migrations WHERE version=5"
            ).fetchone()
            if artifact_hash_migration is None:
                artifact_rows = db.execute(
                    "SELECT id,storage_path FROM document_artifacts WHERE storage_path IS NOT NULL"
                ).fetchall()
                for artifact in artifact_rows:
                    try:
                        persisted_bytes = Path(artifact["storage_path"]).read_bytes()
                    except OSError:
                        continue
                    db.execute(
                        "UPDATE document_artifacts SET content_sha256=? WHERE id=?",
                        (sha256(persisted_bytes).hexdigest(), artifact["id"]),
                    )
                db.execute(
                    "INSERT INTO schema_migrations(version,name,applied_at) VALUES(5,?,?)",
                    ("artifact_byte_hash_integrity", utc_now()),
                )

    def get_settings(self) -> dict[str, str]:
        with self.connection() as db:
            return {row["key"]: row["value"] for row in db.execute("SELECT key, value FROM settings")}

    def set_settings(self, values: dict[str, str]) -> None:
        now = utc_now()
        with self.connection() as db:
            db.executemany(
                "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                [(key, value, now) for key, value in values.items()],
            )

    def list_metadata_fields(self, active_only: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM metadata_fields"
        if active_only:
            query += " WHERE active=1"
        query += " ORDER BY sort_order, created_at"
        with self.connection() as db:
            return [self._field_dict(row) for row in db.execute(query)]

    @staticmethod
    def _field_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        if result.get("default_value") is not None:
            try:
                result["default_value"] = json.loads(result["default_value"])
            except (TypeError, json.JSONDecodeError):
                pass
        result["required"] = bool(result["required"])
        result["active"] = bool(result["active"])
        return result

    def create_metadata_field(
        self, field_key: str, display_name: str, value_type: str,
        default_value: str | None, required: bool,
    ) -> dict[str, Any]:
        now = utc_now()
        field_id = str(uuid4())
        with self.connection() as db:
            sort_order = db.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM metadata_fields").fetchone()[0]
            db.execute(
                "INSERT INTO metadata_fields VALUES(?,?,?,?,?,?,?,?,?,?)",
                (field_id, field_key, display_name, value_type, default_value, int(required), 1, sort_order, now, now),
            )
            return self._field_dict(db.execute("SELECT * FROM metadata_fields WHERE id=?", (field_id,)).fetchone())

    def update_metadata_field(self, field_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {"display_name", "default_value", "required", "active", "sort_order"}
        updates = {key: value for key, value in values.items() if key in allowed and value is not None}
        if not updates:
            return self.get_metadata_field(field_id)
        updates["updated_at"] = utc_now()
        assignments = ", ".join(f"{key}=?" for key in updates)
        with self.connection() as db:
            db.execute(f"UPDATE metadata_fields SET {assignments} WHERE id=?", (*updates.values(), field_id))
            row = db.execute("SELECT * FROM metadata_fields WHERE id=?", (field_id,)).fetchone()
            return self._field_dict(row) if row else None

    def get_metadata_field(self, field_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM metadata_fields WHERE id=?", (field_id,)).fetchone()
            return self._field_dict(row) if row else None

    def find_completed_document(self, digest: str, fingerprint: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM documents WHERE sha256=? AND pipeline_fingerprint=? AND status='completed'",
                (digest, fingerprint),
            ).fetchone()
            return dict(row) if row else None

    def find_document(self, digest: str, fingerprint: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM documents WHERE sha256=? AND pipeline_fingerprint=?",
                (digest, fingerprint),
            ).fetchone()
            return dict(row) if row else None

    def latest_job(self, document_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM jobs WHERE document_id=? ORDER BY created_at DESC LIMIT 1",
                (document_id,),
            ).fetchone()
            return dict(row) if row else None

    def reset_document(self, document_id: str, source_path: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE documents SET status='queued',source_path=?,error_code=NULL,updated_at=? WHERE id=?",
                (source_path, utc_now(), document_id),
            )

    def create_document(
        self, document_id: str, digest: str, fingerprint: str, filename: str,
        extension: str, size_bytes: int, source_path: str,
        config: ChunkingConfig, model_name: str,
    ) -> None:
        now = utc_now()
        with self.connection() as db:
            family = db.execute(
                "SELECT COALESCE(document_family_id,id) AS family_id FROM documents "
                "WHERE sha256=? ORDER BY created_at LIMIT 1",
                (digest,),
            ).fetchone()
            family_id = str(family["family_id"]) if family else document_id
            db.execute(
                """INSERT INTO documents(
                id,sha256,pipeline_fingerprint,filename,extension,size_bytes,source_path,status,
                chunk_method,chunk_size,overlap,embedding_model,created_at,updated_at,document_family_id
                ) VALUES(?,?,?,?,?,?,?,'queued',?,?,?,?,?,?,?)""",
                (document_id, digest, fingerprint, filename, extension, size_bytes, source_path,
                 config.method.value, config.chunk_size, config.overlap, model_name, now, now, family_id),
            )
        self.ensure_document_version(document_id, pipeline_version="4")

    def ensure_document_version(
        self, document_id: str, *, pipeline_version: str,
        inspection: dict[str, Any] | None = None,
    ) -> str:
        """为旧数据或新文档创建当前处理版本；重复调用保持幂等。"""
        with self.connection() as db:
            document = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if document is None:
                raise ValueError("文档不存在")
            current_id = document["current_version_id"]
            if current_id:
                if inspection is not None:
                    db.execute(
                        "UPDATE document_versions SET inspection_json=? WHERE id=?",
                        (json.dumps(inspection, ensure_ascii=False), current_id),
                    )
                return str(current_id)
            version_number = int(db.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM document_versions WHERE document_id=?",
                (document_id,),
            ).fetchone()[0])
            version_id = str(uuid4())
            now = utc_now()
            db.execute(
                """INSERT INTO document_versions(
                id,document_id,version_number,source_sha256,pipeline_version,status,
                inspection_json,created_at) VALUES(?,?,?,?,?,'uploaded',?,?)""",
                (version_id, document_id, version_number, document["sha256"], pipeline_version,
                 json.dumps(inspection, ensure_ascii=False) if inspection is not None else None, now),
            )
            db.execute(
                "UPDATE documents SET current_version_id=? WHERE id=?",
                (version_id, document_id),
            )
            return version_id

    def update_document_version(
        self, document_id: str, *, status: str,
        inspection: dict[str, Any] | None = None,
        ocr_engine: str | None = None,
        ocr_quality: list[dict[str, Any]] | None = None,
    ) -> str:
        version_id = self.ensure_document_version(document_id, pipeline_version="4", inspection=inspection)
        now = utc_now()
        quality_json = json.dumps(ocr_quality or [], ensure_ascii=False)
        with self.connection() as db:
            db.execute(
                """UPDATE document_versions SET status=?,inspection_json=COALESCE(?,inspection_json),
                parser_name='document_processor',parser_version='4',ocr_engine=?,ocr_quality_json=?,
                completed_at=? WHERE id=?""",
                (status, json.dumps(inspection, ensure_ascii=False) if inspection is not None else None,
                 ocr_engine, quality_json, now if status in {"parsed", "completed"} else None, version_id),
            )
            db.execute(
                """UPDATE documents SET detected_mime=COALESCE(?,detected_mime),
                inspection_status=COALESCE(?,inspection_status),ocr_quality_json=? WHERE id=?""",
                (inspection.get("detected_mime") if inspection else None,
                 inspection.get("status") if inspection else None, quality_json, document_id),
            )
        return version_id

    def save_document_artifact(
        self, version_id: str, artifact_kind: str, stage: str,
        metadata: dict[str, Any], *, storage_path: str | None = None,
        content: str | None = None,
    ) -> str:
        artifact_id = str(uuid4())
        payload = content.encode("utf-8") if content is not None else None
        digest = sha256(payload).hexdigest() if payload is not None else None
        if content is not None and storage_path is None:
            safe_kind = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in artifact_kind)
            safe_stage = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in stage)
            artifact_dir = self.path.parent / "artifacts" / version_id
            artifact_dir.mkdir(parents=True, exist_ok=True)
            target = artifact_dir / f"{safe_stage}-{safe_kind}.txt"
            temporary = target.with_suffix(".tmp")
            temporary.write_bytes(payload)
            temporary.replace(target)
            storage_path = str(target)
        with self.connection() as db:
            db.execute(
                """INSERT INTO document_artifacts(
                id,version_id,artifact_kind,stage,storage_path,content_sha256,metadata_json,created_at
                ) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(version_id,artifact_kind,stage) DO UPDATE SET
                storage_path=excluded.storage_path,content_sha256=excluded.content_sha256,
                metadata_json=excluded.metadata_json,created_at=excluded.created_at""",
                (artifact_id, version_id, artifact_kind, stage, storage_path, digest,
                 json.dumps(metadata, ensure_ascii=False), utc_now()),
            )
            row = db.execute(
                "SELECT id FROM document_artifacts WHERE version_id=? AND artifact_kind=? AND stage=?",
                (version_id, artifact_kind, stage),
            ).fetchone()
            return str(row["id"])

    def record_chunk_version(
        self, document_id: str, config: ChunkingConfig, *, provider: str,
        model: str | None, chunk_count: int, status: str = "previewed",
    ) -> str:
        now = utc_now()
        document_version_id: str | None = None
        with self.connection() as db:
            document = db.execute(
                "SELECT current_version_id FROM documents WHERE id=?", (document_id,)
            ).fetchone()
            version_number = int(db.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM chunk_versions WHERE document_id=?",
                (document_id,),
            ).fetchone()[0])
            version_id = str(uuid4())
            config_json = json.dumps({
                "method": config.method.value, "chunk_size": config.chunk_size,
                "overlap": config.overlap, "semantic_threshold": config.semantic_threshold,
            }, ensure_ascii=False, sort_keys=True)
            document_version_id = document["current_version_id"] if document else None
            db.execute(
                """INSERT INTO chunk_versions(
                id,document_id,document_version_id,version_number,method,config_json,provider,
                model,prompt_version,chunk_count,status,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (version_id, document_id, document_version_id,
                 version_number, config.method.value, config_json, provider, model,
                 "bailian-boundary-v1" if provider == "bailian" else None,
                 chunk_count, status, now),
            )
            db.execute(
                "UPDATE documents SET current_chunk_version_id=? WHERE id=?",
                (version_id, document_id),
            )
        if document_version_id:
            chunks = self.get_chunks(document_id, limit=1_000_000)
            self.save_document_artifact(
                document_version_id, f"chunks_{version_id}", "chunking",
                {"chunk_version_id": version_id, "chunk_count": chunk_count},
                content=json.dumps(chunks, ensure_ascii=False),
            )
        return version_id

    def publish_index_version(
        self, document_id: str, *, embedding_model: str, collection: str,
        chunk_count: int | None = None, job_id: str | None = None,
    ) -> str:
        now = utc_now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            document = db.execute(
                "SELECT current_chunk_version_id,document_family_id FROM documents WHERE id=?", (document_id,)
            ).fetchone()
            version_number = int(db.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM index_versions WHERE document_id=?",
                (document_id,),
            ).fetchone()[0])
            version_id = str(uuid4())
            family_id = document["document_family_id"] if document else document_id
            db.execute(
                """UPDATE index_versions SET published=0 WHERE document_id IN
                (SELECT id FROM documents WHERE document_family_id=?)""",
                (family_id,),
            )
            db.execute(
                "UPDATE documents SET is_family_active=0 WHERE document_family_id=?",
                (family_id,),
            )
            db.execute(
                """INSERT INTO index_versions(
                id,document_id,chunk_version_id,version_number,embedding_model,vector_collection,
                status,published,created_at,published_at) VALUES(?,?,?,?,?,?,'published',1,?,?)""",
                (version_id, document_id,
                 document["current_chunk_version_id"] if document else None,
                 version_number, embedding_model, collection, now, now),
            )
            db.execute(
                "UPDATE documents SET current_index_version_id=?,is_family_active=1 WHERE id=?",
                (version_id, document_id),
            )
            if chunk_count is not None:
                db.execute(
                    """UPDATE documents SET status='completed',vector_collection=?,chunk_count=?,
                    error_code=NULL,updated_at=? WHERE id=?""",
                    (collection, chunk_count, now, document_id),
                )
                db.execute(
                    """UPDATE document_versions SET status='completed',completed_at=?
                    WHERE id=(SELECT current_version_id FROM documents WHERE id=?)""",
                    (now, document_id),
                )
            if job_id is not None:
                db.execute(
                    """UPDATE jobs SET status='completed',stage='COMPLETED',progress=100,
                    error_code=NULL,error_message=NULL,finished_at=? WHERE id=?""",
                    (now, job_id),
                )
            return version_id

    def queue_table_index(
        self, source_id: str, structure_job_id: str, fingerprint: str,
        rows: list[dict[str, Any]], config: ChunkingConfig, model_name: str,
    ) -> dict[str, Any]:
        """Create the staging version, job and queue entry within one transaction."""
        now = utc_now()
        document_id, job_id, version_id = (str(uuid4()) for _ in range(3))
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute("SELECT * FROM documents WHERE id=?", (source_id,)).fetchone()
            if source is None:
                raise ValueError("结构化结果对应的原始文档不存在")
            existing = db.execute(
                """SELECT j.id,j.document_id FROM documents d JOIN jobs j ON j.document_id=d.id
                WHERE d.sha256=? AND d.pipeline_fingerprint=? ORDER BY j.created_at DESC LIMIT 1""",
                (source["sha256"], fingerprint),
            ).fetchone()
            if existing:
                return {"job_id": existing["id"], "document_id": existing["document_id"], "deduplicated": True}
            db.execute(
                """INSERT INTO documents(
                id,sha256,pipeline_fingerprint,filename,extension,size_bytes,source_path,status,
                ocr_used,page_count,extracted_text,chunk_method,chunk_size,overlap,embedding_model,
                created_at,updated_at,document_family_id,current_version_id,detected_mime,
                inspection_status,ocr_quality_json,is_family_active)
                SELECT ?,sha256,?,filename,extension,size_bytes,source_path,'queued',ocr_used,
                page_count,extracted_text,?,?,?, ?,?,?,document_family_id,NULL,detected_mime,
                inspection_status,ocr_quality_json,0 FROM documents WHERE id=?""",
                (document_id, fingerprint, config.method.value, config.chunk_size, config.overlap,
                 model_name, now, now, source_id),
            )
            db.execute(
                """INSERT INTO document_versions(
                id,document_id,version_number,source_sha256,pipeline_version,status,
                parser_name,parser_version,ocr_engine,ocr_quality_json,inspection_json,created_at)
                SELECT ?,?,1,sha256,'table-index-v1','uploaded',v.parser_name,v.parser_version,
                v.ocr_engine,v.ocr_quality_json,v.inspection_json,? FROM documents d
                LEFT JOIN document_versions v ON v.id=d.current_version_id WHERE d.id=?""",
                (version_id, document_id, now, source_id),
            )
            db.execute("UPDATE documents SET current_version_id=? WHERE id=?", (version_id, document_id))
            db.execute(
                """INSERT INTO document_metadata(document_id,field_id,value,created_at,updated_at)
                SELECT ?,field_id,value,?,? FROM document_metadata WHERE document_id=?""",
                (document_id, now, now, source_id),
            )
            db.execute(
                """INSERT INTO jobs(id,document_id,status,stage,progress,created_at)
                VALUES(?,?,'queued','QUEUED',0,?)""", (job_id, document_id, now),
            )
            db.execute(
                """INSERT INTO task_queue(id,task_kind,entity_id,document_id,payload_json,status,
                max_attempts,next_run_at,created_at) VALUES(?,'table_index',?,?,?,'queued',2,?,?)""",
                (str(uuid4()), job_id, document_id,
                 json.dumps({"source_job_id": structure_job_id, "source_id": source_id, "rows": rows},
                            ensure_ascii=False), now, now),
            )
        return {"job_id": job_id, "document_id": document_id, "deduplicated": False}

    def activate_document_version(self, document_id: str) -> dict[str, Any]:
        with self.connection() as db:
            document = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if document is None:
                raise ValueError("文档不存在")
            if document["status"] != "completed" or not document["vector_collection"]:
                raise ValueError("只有已经完成向量化的版本可以发布或回退")
            family_id = document["document_family_id"] or document_id
            db.execute(
                "UPDATE documents SET is_family_active=0 WHERE document_family_id=?",
                (family_id,),
            )
            db.execute(
                """UPDATE index_versions SET published=0 WHERE document_id IN
                (SELECT id FROM documents WHERE document_family_id=?)""",
                (family_id,),
            )
            db.execute(
                "UPDATE documents SET is_family_active=1,updated_at=? WHERE id=?",
                (utc_now(), document_id),
            )
            db.execute(
                """UPDATE index_versions SET published=1,published_at=? WHERE id=(
                SELECT id FROM index_versions WHERE document_id=? ORDER BY version_number DESC LIMIT 1)""",
                (utc_now(), document_id),
            )
        return self.get_document(document_id)

    def create_job(self, job_id: str, document_id: str, completed: bool = False) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?)",
                (job_id, document_id, "completed" if completed else "queued",
                 "COMPLETED" if completed else "UPLOADED", 100 if completed else 0,
                 None, None, now, now if completed else None, now if completed else None),
            )

    def enqueue_task(
        self, task_kind: str, entity_id: str, document_id: str | None,
        payload: dict[str, Any] | None = None, *, max_attempts: int = 2,
        priority: int = 100,
    ) -> str:
        task_id = str(uuid4())
        now = utc_now()
        with self.connection() as db:
            db.execute(
                """INSERT INTO task_queue(
                id,task_kind,entity_id,document_id,payload_json,status,priority,attempt_count,
                max_attempts,next_run_at,created_at) VALUES(?,?,?,?,?,'queued',?,0,?,?,?)
                ON CONFLICT(task_kind,entity_id) DO UPDATE SET payload_json=excluded.payload_json,
                status='queued',priority=excluded.priority,max_attempts=excluded.max_attempts,
                next_run_at=excluded.next_run_at,last_error=NULL,finished_at=NULL""",
                (task_id, task_kind, entity_id, document_id,
                 json.dumps(payload or {}, ensure_ascii=False), priority, max_attempts, now, now),
            )
            row = db.execute(
                "SELECT id FROM task_queue WHERE task_kind=? AND entity_id=?",
                (task_kind, entity_id),
            ).fetchone()
            return str(row["id"])

    def claim_next_task(self, kinds: tuple[str, ...] | None = None) -> dict[str, Any] | None:
        now = utc_now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            kind_filter = ""
            if kinds:
                kind_filter = " AND task_kind IN (" + ",".join("?" for _ in kinds) + ")"
            row = db.execute(
                "SELECT * FROM task_queue WHERE status IN ('queued','retry_wait') AND next_run_at<=?"
                + kind_filter + " ORDER BY priority,created_at LIMIT 1",
                (now, *(kinds or ())),
            ).fetchone()
            if row is None:
                return None
            changed = db.execute(
                """UPDATE task_queue SET status='running',attempt_count=attempt_count+1,
                heartbeat_at=?,started_at=COALESCE(started_at,?) WHERE id=?
                AND status IN ('queued','retry_wait')""",
                (now, now, row["id"]),
            ).rowcount
            if not changed:
                return None
            claimed = dict(db.execute("SELECT * FROM task_queue WHERE id=?", (row["id"],)).fetchone())
        claimed["payload"] = json.loads(claimed.pop("payload_json") or "{}")
        return claimed

    def heartbeat_task(self, task_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE task_queue SET heartbeat_at=? WHERE id=? AND status='running'",
                (utc_now(), task_id),
            )

    def complete_task(self, task_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE task_queue SET status='completed',heartbeat_at=?,finished_at=?,last_error=NULL WHERE id=?",
                (utc_now(), utc_now(), task_id),
            )

    def fail_or_retry_task(self, task_id: str, error: str, *, retryable: bool = True) -> bool:
        """记录失败；返回 True 表示还会自动重试。"""
        with self.connection() as db:
            row = db.execute("SELECT attempt_count,max_attempts FROM task_queue WHERE id=?", (task_id,)).fetchone()
            if row is None:
                return False
            retry = retryable and int(row["attempt_count"]) < int(row["max_attempts"])
            next_run = (datetime.now(timezone.utc) + timedelta(seconds=min(5, 2 ** int(row["attempt_count"])))).isoformat()
            db.execute(
                """UPDATE task_queue SET status=?,next_run_at=?,heartbeat_at=NULL,last_error=?,
                retryable=?,finished_at=? WHERE id=?""",
                ("retry_wait" if retry else "failed", next_run, error[:1000],
                 int(retryable), None if retry else utc_now(), task_id),
            )
            return retry

    def quarantine_document(self, document_id: str, source_path: str) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE documents SET source_path=?,inspection_status='quarantined',
                status='failed',updated_at=? WHERE id=?""",
                (source_path, utc_now(), document_id),
            )

    def retry_task_for_entity(self, entity_id: str) -> bool:
        with self.connection() as db:
            changed = db.execute(
                """UPDATE task_queue SET status='queued',attempt_count=0,next_run_at=?,last_error=NULL,
                finished_at=NULL WHERE entity_id=? AND status='failed' AND retryable=1""",
                (utc_now(), entity_id),
            ).rowcount
            return bool(changed)

    def get_task_for_entity(self, entity_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM task_queue WHERE entity_id=? ORDER BY created_at DESC LIMIT 1",
                (entity_id,),
            ).fetchone()
            if not row:
                return None
            result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json") or "{}")
        return result

    def update_processing_step(
        self, task_id: str, step_name: str, *, status: str, progress: int,
        error_code: str | None = None, error_message: str | None = None,
    ) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute(
                """INSERT INTO processing_steps(
                id,task_id,step_name,status,progress,attempt_count,error_code,error_message,
                started_at,finished_at,updated_at) VALUES(?,?,?,?,?,1,?,?,?, ?,?)
                ON CONFLICT(task_id,step_name) DO UPDATE SET status=excluded.status,
                progress=excluded.progress,attempt_count=processing_steps.attempt_count+
                CASE WHEN excluded.status='running' THEN 1 ELSE 0 END,error_code=excluded.error_code,
                error_message=excluded.error_message,started_at=COALESCE(processing_steps.started_at,excluded.started_at),
                finished_at=excluded.finished_at,updated_at=excluded.updated_at""",
                (str(uuid4()), task_id, step_name, status, progress, error_code, error_message,
                 now if status == "running" else None,
                 now if status in {"completed", "failed", "skipped"} else None, now),
            )

    def get_processing_steps(self, entity_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT s.* FROM processing_steps s JOIN task_queue q ON q.id=s.task_id
                WHERE q.entity_id=? ORDER BY s.started_at,s.updated_at""",
                (entity_id,),
            )]

    def update_job(
        self, job_id: str, *, status: str, stage: str, progress: int,
        error_code: str | None = None, error_message: str | None = None,
    ) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute(
                """UPDATE jobs SET status=?,stage=?,progress=?,error_code=?,error_message=?,
                started_at=COALESCE(started_at,?),finished_at=? WHERE id=?""",
                (status, stage, progress, error_code, error_message, now,
                 now if status in {"completed", "failed"} else None, job_id),
            )

    def set_document_running(self, document_id: str) -> None:
        with self.connection() as db:
            db.execute("UPDATE documents SET status='running',updated_at=? WHERE id=?", (utc_now(), document_id))

    def complete_document(
        self, document_id: str, *, extracted_text: str, ocr_used: bool,
        page_count: int | None, chunk_count: int, collection: str,
        format_info: dict[str, Any] | None = None,
        ocr_engine: str | None = None,
        ocr_quality: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE documents SET status='completed',extracted_text=?,ocr_used=?,page_count=?,
                chunk_count=?,vector_collection=?,updated_at=?,error_code=NULL WHERE id=?""",
                (extracted_text, int(ocr_used), page_count, chunk_count, collection, utc_now(), document_id),
            )
        version_id = self.update_document_version(
            document_id, status="completed", inspection=format_info,
            ocr_engine=ocr_engine, ocr_quality=ocr_quality,
        )
        self.save_document_artifact(
            version_id, "extracted_text", "parse",
            {"page_count": page_count, "ocr_used": ocr_used}, content=extracted_text,
        )

    def complete_parse(
        self, document_id: str, *, extracted_text: str, ocr_used: bool,
        page_count: int | None, format_info: dict[str, Any] | None = None,
        ocr_engine: str | None = None,
        ocr_quality: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE documents SET status='parsed',extracted_text=?,ocr_used=?,page_count=?,
                error_code=NULL,updated_at=? WHERE id=?""",
                (extracted_text, int(ocr_used), page_count, utc_now(), document_id),
            )
        version_id = self.update_document_version(
            document_id, status="parsed", inspection=format_info,
            ocr_engine=ocr_engine, ocr_quality=ocr_quality,
        )
        self.save_document_artifact(
            version_id, "extracted_text", "parse",
            {"page_count": page_count, "ocr_used": ocr_used}, content=extracted_text,
        )
        if ocr_quality:
            self.save_document_artifact(
                version_id, "ocr_quality", "ocr", {"pages": ocr_quality},
            )

    def save_chunk_preview(
        self, document_id: str, config: ChunkingConfig, *, provider: str,
        model: str | None, fallback: str | None, usage: dict[str, int] | None,
        chunk_count: int,
    ) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE documents SET status='previewed',chunk_method=?,chunk_size=?,overlap=?,
                chunk_count=?,preview_provider=?,preview_model=?,preview_fallback=?,preview_usage_json=?,
                vector_collection=NULL,error_code=NULL,updated_at=? WHERE id=?""",
                (config.method.value, config.chunk_size, config.overlap, chunk_count, provider,
                 model, fallback, json.dumps(usage or {}, ensure_ascii=False), utc_now(), document_id),
            )
        self.record_chunk_version(
            document_id, config, provider=provider, model=model,
            chunk_count=chunk_count, status="previewed",
        )

    def set_document_indexing(self, document_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE documents SET status='indexing',error_code=NULL,updated_at=? WHERE id=?",
                (utc_now(), document_id),
            )

    def complete_index(self, document_id: str, *, collection: str, chunk_count: int) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE documents SET status='completed',vector_collection=?,chunk_count=?,
                error_code=NULL,updated_at=? WHERE id=?""",
                (collection, chunk_count, utc_now(), document_id),
            )

    def mark_index_published(self, document_id: str, *, collection: str, embedding_model: str) -> str:
        return self.publish_index_version(
            document_id, embedding_model=embedding_model, collection=collection,
        )

    def fail_document(self, document_id: str, code: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE documents SET status='failed',error_code=?,updated_at=? WHERE id=?",
                (code, utc_now(), document_id),
            )

    def save_metadata(self, document_id: str, values_by_key: dict[str, Any]) -> dict[str, str]:
        now = utc_now()
        with self.connection() as db:
            fields = {row["field_key"]: dict(row) for row in db.execute("SELECT * FROM metadata_fields WHERE active=1")}
            unknown = set(values_by_key) - set(fields)
            if unknown:
                raise ValueError(f"未知元数据字段：{', '.join(sorted(unknown))}")
            for key, field in fields.items():
                default_value = field["default_value"]
                if default_value is not None:
                    try:
                        default_value = json.loads(default_value)
                    except (TypeError, json.JSONDecodeError):
                        pass
                value = values_by_key.get(key, default_value)
                if field["required"] and (value is None or str(value).strip() == ""):
                    raise ValueError(f"元数据字段“{field['display_name']}”为必填项")
                if value is not None:
                    self.validate_metadata_value(field["value_type"], value, field["display_name"])
                    db.execute(
                        """INSERT INTO document_metadata(document_id,field_id,value,created_at,updated_at)
                        VALUES(?,?,?,?,?) ON CONFLICT(document_id,field_id) DO UPDATE SET
                        value=excluded.value,updated_at=excluded.updated_at""",
                        (document_id, field["id"], json.dumps(value, ensure_ascii=False), now, now),
                    )
            db.execute("UPDATE documents SET updated_at=? WHERE id=?", (now, document_id))
        return self.get_document_metadata(document_id)

    @staticmethod
    def validate_metadata_value(value_type: str, value: Any, display_name: str) -> None:
        valid = True
        if value_type == "text":
            valid = isinstance(value, str)
        elif value_type == "number":
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif value_type == "boolean":
            valid = isinstance(value, bool)
        elif value_type == "tags":
            valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
        elif value_type == "date":
            valid = isinstance(value, str)
            if valid:
                try:
                    date.fromisoformat(value)
                except ValueError:
                    valid = False
        if not valid:
            raise ValueError(f"元数据字段“{display_name}”的值与 {value_type} 类型不匹配")

    def get_document_metadata(self, document_id: str) -> dict[str, Any]:
        with self.connection() as db:
            rows = db.execute(
                """SELECT f.field_key,m.value FROM document_metadata m
                JOIN metadata_fields f ON f.id=m.field_id WHERE m.document_id=?""",
                (document_id,),
            )
            result: dict[str, Any] = {}
            for row in rows:
                try:
                    result[row["field_key"]] = json.loads(row["value"])
                except (TypeError, json.JSONDecodeError):
                    result[row["field_key"]] = row["value"]
            return result

    def replace_chunks(self, document_id: str, chunks: list[Chunk]) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute("DELETE FROM chunks WHERE document_id=?", (document_id,))
            db.executemany(
                "INSERT INTO chunks VALUES(?,?,?,?,?,?,?,?,?)",
                [(chunk.id, chunk.document_id, chunk.index, chunk.text, chunk.embedding_text,
                  chunk.token_count, json.dumps(chunk.locator, ensure_ascii=False), chunk.content_hash, now)
                 for chunk in chunks],
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            result = dict(row) if row else None
        if result is not None:
            task = self.get_task_for_entity(job_id)
            if task:
                result.update({
                    "attempt_count": task["attempt_count"],
                    "max_attempts": task["max_attempts"],
                    "heartbeat_at": task["heartbeat_at"],
                    "last_task_error": task["last_error"],
                    "recoverable": task["status"] == "failed" and bool(task.get("retryable", 1)),
                })
            result["steps"] = self.get_processing_steps(job_id)
        return result

    def get_document(self, document_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
        result["metadata"] = self.get_document_metadata(document_id)
        if result.get("preview_usage_json"):
            try:
                result["preview_usage"] = json.loads(result["preview_usage_json"])
            except json.JSONDecodeError:
                result["preview_usage"] = {}
        result.pop("preview_usage_json", None)
        if result.get("ocr_quality_json"):
            try:
                result["ocr_quality"] = json.loads(result["ocr_quality_json"])
                for item in result["ocr_quality"]:
                    item.pop("lines", None)
            except json.JSONDecodeError:
                result["ocr_quality"] = []
        result.pop("ocr_quality_json", None)
        return result

    def get_document_lineage(self, document_id: str) -> dict[str, Any] | None:
        current_document = self.get_document(document_id)
        if current_document is None:
            return None
        with self.connection() as db:
            versions = [dict(row) for row in db.execute(
                "SELECT * FROM document_versions WHERE document_id=? ORDER BY version_number",
                (document_id,),
            )]
            chunks = [dict(row) for row in db.execute(
                "SELECT * FROM chunk_versions WHERE document_id=? ORDER BY version_number",
                (document_id,),
            )]
            indexes = [dict(row) for row in db.execute(
                "SELECT * FROM index_versions WHERE document_id=? ORDER BY version_number",
                (document_id,),
            )]
            artifacts = [dict(row) for row in db.execute(
                """SELECT a.* FROM document_artifacts a JOIN document_versions v ON v.id=a.version_id
                WHERE v.document_id=? ORDER BY a.created_at""",
                (document_id,),
            )]
            related_documents = [dict(row) for row in db.execute(
                """SELECT id,filename,status,pipeline_fingerprint,current_version_id,
                current_chunk_version_id,current_index_version_id,is_family_active,created_at,updated_at
                FROM documents WHERE document_family_id=? ORDER BY created_at""",
                (current_document.get("document_family_id") or document_id,),
            )]
        for row in versions:
            for key in ("inspection_json", "ocr_quality_json"):
                if row.get(key):
                    try:
                        row[key.removesuffix("_json")] = json.loads(row.pop(key))
                    except json.JSONDecodeError:
                        pass
        for row in chunks:
            if row.get("config_json"):
                row["config"] = json.loads(row.pop("config_json"))
        for row in artifacts:
            row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
        return {
            "document_family_id": current_document.get("document_family_id") or document_id,
            "related_documents": related_documents,
            "document_versions": versions,
            "chunk_versions": chunks,
            "index_versions": indexes,
            "artifacts": artifacts,
        }

    def get_ocr_page_evidence(self, document_id: str, page: int) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute(
                """SELECT v.ocr_quality_json FROM document_versions v JOIN documents d
                ON d.current_version_id=v.id WHERE d.id=?""",
                (document_id,),
            ).fetchone()
        if not row or not row["ocr_quality_json"]:
            return None
        try:
            details = json.loads(row["ocr_quality_json"])
        except json.JSONDecodeError:
            return None
        return next((item for item in details if int(item.get("page", 0)) == page), None)

    def list_documents(self) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,filename,extension,status,ocr_used,page_count,chunk_method,chunk_count,"
                "vector_collection,document_family_id,is_family_active,created_at,updated_at "
                "FROM documents ORDER BY created_at DESC LIMIT 100"
            )]

    def list_published_documents(self) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT id,vector_collection FROM documents
                WHERE status='completed' AND vector_collection IS NOT NULL AND is_family_active=1"""
            )]

    def paginate_documents(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        offset = (page - 1) * page_size
        with self.connection() as db:
            total = int(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
            items = [dict(row) for row in db.execute(
                "SELECT id,filename,extension,status,ocr_used,page_count,chunk_method,chunk_count,"
                "vector_collection,document_family_id,is_family_active,created_at,updated_at FROM documents "
                "ORDER BY created_at DESC LIMIT ? OFFSET ?", (page_size, offset),
            )]
        return {"items": items, **self._page_meta(page, page_size, total)}

    def get_chunks(self, document_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM chunks WHERE document_id=? ORDER BY chunk_index LIMIT ?",
                (document_id, limit),
            )
            result = [dict(row) for row in rows]
        for row in result:
            row["locator"] = json.loads(row.pop("locator_json"))
        return result

    def get_chunks_by_ids(self, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        with self.connection() as db:
            rows = db.execute(
                f"""SELECT c.*,d.filename FROM chunks c JOIN documents d ON d.id=c.document_id
                WHERE c.id IN ({placeholders})""", chunk_ids,
            )
            result = {row["id"]: dict(row) for row in rows}
        for row in result.values():
            row["locator"] = json.loads(row.pop("locator_json"))
        return result

    def create_ocr_review(self, review_id: str, document_id: str, model: str) -> None:
        with self.connection() as db:
            db.execute(
                """INSERT INTO ocr_reviews(id,document_id,status,model,created_at)
                VALUES(?,?,'queued',?,?)""",
                (review_id, document_id, model, utc_now()),
            )

    def set_ocr_review_running(self, review_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE ocr_reviews SET status='running',started_at=? WHERE id=?",
                (utc_now(), review_id),
            )

    def complete_ocr_review(
        self, review_id: str, issues: list[ReviewIssue], usage: dict[str, int],
        estimated_cost_cny: float, rejected_count: int,
    ) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute("DELETE FROM ocr_review_issues WHERE review_id=?", (review_id,))
            db.executemany(
                """INSERT INTO ocr_review_issues(
                id,review_id,issue_index,page,source_excerpt,suggested_text,issue_type,
                confidence,reason,start_offset,end_offset) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                [(str(uuid4()), review_id, index, issue.page, issue.source_excerpt,
                  issue.suggested_text, issue.issue_type, issue.confidence, issue.reason,
                  issue.start_offset, issue.end_offset)
                 for index, issue in enumerate(issues)],
            )
            db.execute(
                """UPDATE ocr_reviews SET status='completed',issue_count=?,rejected_count=?,
                prompt_tokens=?,completion_tokens=?,total_tokens=?,estimated_cost_cny=?,
                error_code=NULL,error_message=NULL,finished_at=? WHERE id=?""",
                (len(issues), rejected_count, usage.get("prompt_tokens", 0),
                 usage.get("completion_tokens", 0), usage.get("total_tokens", 0),
                 estimated_cost_cny, now, review_id),
            )

    def fail_ocr_review(self, review_id: str, code: str, message: str) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE ocr_reviews SET status='failed',error_code=?,error_message=?,
                finished_at=? WHERE id=?""",
                (code, message[:500], utc_now(), review_id),
            )

    def get_ocr_review(self, review_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM ocr_reviews WHERE id=?", (review_id,)).fetchone()
            return dict(row) if row else None

    def get_ocr_review_issues(self, review_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM ocr_review_issues WHERE review_id=? ORDER BY issue_index",
                (review_id,),
            )]

    def list_document_ocr_reviews(self, document_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM ocr_reviews WHERE document_id=? ORDER BY created_at DESC LIMIT 20",
                (document_id,),
            )]

    @staticmethod
    def _page_meta(page: int, page_size: int, total: int) -> dict[str, int]:
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": max(1, (total + page_size - 1) // page_size),
        }

    def replace_document_tables(
        self, document_id: str, tables: tuple[ExtractedTable, ...],
    ) -> list[str]:
        """原子替换一次解析得到的原生表格和行。"""
        now = utc_now()
        table_ids: list[str] = []
        with self.connection() as db:
            db.execute("DELETE FROM extracted_tables WHERE document_id=?", (document_id,))
            for table_index, table in enumerate(tables):
                table_id = str(uuid4())
                table_ids.append(table_id)
                db.execute(
                    """INSERT INTO extracted_tables(
                    id,document_id,table_index,name,source_kind,locator_json,header_rows,
                    row_count,column_count,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (table_id, document_id, table_index, table.name, table.source_kind,
                     json.dumps(table.locator, ensure_ascii=False), table.header_rows,
                     table.row_count, table.column_count, now),
                )
                db.executemany(
                    "INSERT INTO extracted_table_rows(table_id,row_index,values_json) VALUES(?,?,?)",
                    [(table_id, row_index, json.dumps(list(values), ensure_ascii=False))
                     for row_index, values in enumerate(table.rows)],
                )
        with self.connection() as db:
            document = db.execute(
                "SELECT current_version_id FROM documents WHERE id=?", (document_id,)
            ).fetchone()
        if document and document["current_version_id"]:
            snapshot = []
            for table_id in table_ids:
                table = self.get_extracted_table(table_id)
                rows = self.get_all_table_rows(table_id)
                if table:
                    snapshot.append({
                        "table": table,
                        "rows": rows,
                    })
            self.save_document_artifact(
                document["current_version_id"], "tables", "table_extraction",
                {"table_count": len(snapshot)},
                content=json.dumps(snapshot, ensure_ascii=False),
            )
        return table_ids

    @staticmethod
    def _table_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["locator"] = json.loads(result.pop("locator_json"))
        source_kind = result.get("source_kind")
        result["processing_tier"] = {
            "native": 1, "pdf_layout": 2, "ocr_text": 3,
        }.get(source_kind, 1)
        result["requires_visual_model"] = source_kind == "ocr_text"
        return result

    def list_document_tables(
        self, document_id: str, page: int = 1, page_size: int = 10,
    ) -> dict[str, Any]:
        offset = (page - 1) * page_size
        with self.connection() as db:
            total = int(db.execute(
                "SELECT COUNT(*) FROM extracted_tables WHERE document_id=?", (document_id,),
            ).fetchone()[0])
            rows = db.execute(
                "SELECT * FROM extracted_tables WHERE document_id=? "
                "ORDER BY table_index LIMIT ? OFFSET ?",
                (document_id, page_size, offset),
            )
            items = [self._table_dict(row) for row in rows]
        return {"items": items, **self._page_meta(page, page_size, total)}

    def get_extracted_table(self, table_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM extracted_tables WHERE id=?", (table_id,)).fetchone()
            return self._table_dict(row) if row else None

    def get_table_rows(
        self, table_id: str, page: int = 1, page_size: int = 50,
    ) -> dict[str, Any] | None:
        table = self.get_extracted_table(table_id)
        if table is None:
            return None
        offset = (page - 1) * page_size
        with self.connection() as db:
            rows = db.execute(
                "SELECT row_index,values_json FROM extracted_table_rows WHERE table_id=? "
                "ORDER BY row_index LIMIT ? OFFSET ?", (table_id, page_size, offset),
            )
            items = [
                {"row_index": int(row["row_index"]), "values": json.loads(row["values_json"])}
                for row in rows
            ]
        return {"table": table, "items": items, **self._page_meta(page, page_size, table["row_count"])}

    def get_all_table_rows(self, table_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [
                {"row_index": int(row["row_index"]), "values": json.loads(row["values_json"])}
                for row in db.execute(
                    "SELECT row_index,values_json FROM extracted_table_rows WHERE table_id=? ORDER BY row_index",
                    (table_id,),
                )
            ]

    def create_structure_template(
        self, name: str, description: str, fields: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = utc_now()
        template_id = str(uuid4())
        with self.connection() as db:
            db.execute(
                "INSERT INTO structure_templates VALUES(?,?,?,1,?,?)",
                (template_id, name, description, now, now),
            )
            db.executemany(
                """INSERT INTO structure_template_fields(
                id,template_id,field_key,display_name,value_type,required,description,enum_json,sort_order
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                [(str(uuid4()), template_id, field["field_key"], field["display_name"],
                  field["value_type"], int(field.get("required", False)),
                  field.get("description", ""),
                  json.dumps(field.get("enum_values"), ensure_ascii=False)
                  if field.get("enum_values") else None, index)
                 for index, field in enumerate(fields)],
            )
        return self.get_structure_template(template_id) or {}

    def get_structure_template(self, template_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM structure_templates WHERE id=?", (template_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            fields = [dict(item) for item in db.execute(
                "SELECT * FROM structure_template_fields WHERE template_id=? ORDER BY sort_order",
                (template_id,),
            )]
        result["active"] = bool(result["active"])
        for field in fields:
            field["required"] = bool(field["required"])
            field["enum_values"] = json.loads(field.pop("enum_json")) if field.get("enum_json") else []
        result["fields"] = fields
        return result

    def list_structure_templates(
        self, page: int = 1, page_size: int = 10,
    ) -> dict[str, Any]:
        offset = (page - 1) * page_size
        with self.connection() as db:
            total = int(db.execute(
                "SELECT COUNT(*) FROM structure_templates WHERE active=1"
            ).fetchone()[0])
            ids = [row["id"] for row in db.execute(
                "SELECT id FROM structure_templates WHERE active=1 ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (page_size, offset),
            )]
        return {
            "items": [item for item in (self.get_structure_template(item_id) for item_id in ids) if item],
            **self._page_meta(page, page_size, total),
        }

    def create_structure_job(
        self, job_id: str, document_id: str, template_id: str | None,
        model: str, table_ids: list[str], *, page_numbers: list[int] | None = None,
        cloud_required: bool = True,
    ) -> None:
        with self.connection() as db:
            db.execute(
                """INSERT INTO structure_jobs(
                id,document_id,template_id,status,model,table_ids_json,created_at,page_numbers_json,cloud_required,mode
                ) VALUES(?,?,?,'queued',?,?,?,?,?,?)""",
                (job_id, document_id, template_id, model,
                 json.dumps(table_ids, ensure_ascii=False), utc_now(),
                 json.dumps(page_numbers or []), int(cloud_required),
                 "generic" if template_id is None else "template"),
            )

    def set_structure_job_running(self, job_id: str) -> bool:
        with self.connection() as db:
            return bool(db.execute(
                "UPDATE structure_jobs SET status='running',started_at=? WHERE id=? AND status='queued'",
                (utc_now(), job_id),
            ).rowcount)

    def plan_structure_steps(self, job_id: str, total_steps: int) -> None:
        with self.connection() as db:
            db.execute("UPDATE structure_jobs SET total_steps=? WHERE id=?", (total_steps, job_id))

    def get_structure_checkpoints(self, job_id: str) -> set[str]:
        with self.connection() as db:
            return {row["step_key"] for row in db.execute(
                "SELECT step_key FROM structure_checkpoints WHERE job_id=?", (job_id,),
            )}

    def set_current_structure_step(self, job_id: str, step_key: str, page: int | None) -> None:
        now = utc_now()
        with self.connection() as db:
            db.execute(
                "UPDATE structure_jobs SET current_step=?,current_page=? WHERE id=?", (step_key, page, job_id),
            )
            db.execute(
                "UPDATE task_queue SET heartbeat_at=? WHERE entity_id=? AND task_kind='structure' AND status='running'",
                (now, job_id),
            )

    def checkpoint_structure_step(
        self, job_id: str, step_key: str, page: int | None, outcome: str,
        records: list[dict[str, Any]], usage: dict[str, int], estimated_cost_cny: float,
        request_id: str | None = None,
    ) -> None:
        now = utc_now()
        with self.connection() as db:
            inserted = db.execute(
                """INSERT INTO structure_checkpoints(job_id,step_key,page_number,outcome,request_id,completed_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(job_id,step_key) DO NOTHING""",
                (job_id, step_key, page, outcome, request_id, now),
            ).rowcount
            if not inserted:
                return
            next_index = db.execute(
                "SELECT COALESCE(MAX(record_index)+1,0) FROM structured_records WHERE job_id=?", (job_id,),
            ).fetchone()[0]
            db.executemany(
                """INSERT INTO structured_records(
                id,job_id,record_index,source_table_id,source_row,data_json,evidence_json,
                confidence,validation_json,review_status,created_at,updated_at,locator_json,labels_json
                ) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?)""",
                [(str(uuid5(NAMESPACE_URL, f"structured-record:{job_id}:{step_key}:{index}")),
                  job_id, next_index + index, record.get("source_table_id"), record.get("source_row"),
                  json.dumps(record.get("data", {}), ensure_ascii=False),
                  json.dumps(record.get("evidence", {}), ensure_ascii=False),
                  record.get("confidence", "低"), json.dumps(record.get("validation", []), ensure_ascii=False),
                  now, now, json.dumps(record.get("locator", {}), ensure_ascii=False),
                  json.dumps(record.get("labels", {}), ensure_ascii=False))
                 for index, record in enumerate(records)],
            )
            db.execute(
                """UPDATE structure_jobs SET completed_steps=completed_steps+1,record_count=record_count+?,
                prompt_tokens=prompt_tokens+?,completion_tokens=completion_tokens+?,total_tokens=total_tokens+?,
                estimated_cost_cny=ROUND(estimated_cost_cny+?,8),
                last_request_id=COALESCE(?,last_request_id) WHERE id=?""",
                (len(records), usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                 usage.get("total_tokens", 0), estimated_cost_cny, request_id, job_id),
            )

    def finish_structure_job(self, job_id: str) -> None:
        with self.connection() as db:
            db.execute(
                """UPDATE structure_jobs SET status='completed',error_code=NULL,error_message=NULL,
                current_page=NULL,current_step=NULL,failed_page=NULL,failed_step=NULL,finished_at=? WHERE id=?""",
                (utc_now(), job_id),
            )

    def fail_structure_job(
        self, job_id: str, code: str, message: str, *, usage: dict[str, int] | None = None,
        estimated_cost_cny: float = 0, request_id: str | None = None,
    ) -> None:
        usage = usage or {}
        with self.connection() as db:
            db.execute(
                """UPDATE structure_jobs SET status='failed',error_code=?,error_message=?,
                failed_page=current_page,failed_step=current_step,current_page=NULL,current_step=NULL,
                prompt_tokens=prompt_tokens+?,completion_tokens=completion_tokens+?,total_tokens=total_tokens+?,
                estimated_cost_cny=ROUND(estimated_cost_cny+?,8),last_request_id=COALESCE(?,last_request_id),
                finished_at=? WHERE id=? AND status='running'""",
                (code, message[:500], usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                 usage.get("total_tokens", 0), estimated_cost_cny, request_id, utc_now(), job_id),
            )

    _NONRESUMABLE_STRUCTURE_ERRORS = {
        "STRUCTURE_SOURCE_MISSING", "STRUCTURE_PLAN_CHANGED", "STRUCTURE_PAGE_UNREADABLE",
    }

    def requeue_structure_job(self, job_id: str, *, require_task: bool) -> bool:
        now = utc_now()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("SELECT status,error_code FROM structure_jobs WHERE id=?", (job_id,)).fetchone()
            if (not job or job["status"] != "failed"
                    or job["error_code"] in self._NONRESUMABLE_STRUCTURE_ERRORS):
                return False
            if require_task:
                queued = db.execute(
                    """UPDATE task_queue SET status='queued',attempt_count=0,retryable=1,next_run_at=?,
                    last_error=NULL,heartbeat_at=NULL,started_at=NULL,finished_at=NULL
                    WHERE entity_id=? AND task_kind='structure' AND status='failed'""",
                    (now, job_id),
                ).rowcount
                if not queued:
                    return False
            db.execute(
                """UPDATE structure_jobs SET status='queued',error_code=NULL,error_message=NULL,
                failed_page=NULL,failed_step=NULL,current_page=NULL,current_step=NULL,started_at=NULL,finished_at=NULL
                WHERE id=?""",
                (job_id,),
            )
            return True

    def get_structure_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM structure_jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["page_outcomes"] = [dict(item) for item in db.execute(
                """SELECT page_number AS page,outcome FROM structure_checkpoints WHERE job_id=?
                AND page_number IS NOT NULL AND step_key LIKE 'page:%' ORDER BY page_number""",
                (job_id,),
            )]
        result["table_ids"] = json.loads(result.pop("table_ids_json"))
        result["page_numbers"] = json.loads(result.pop("page_numbers_json"))
        result["cloud_required"] = bool(result["cloud_required"])
        result["resumable"] = (result["status"] == "failed"
                               and result["error_code"] not in self._NONRESUMABLE_STRUCTURE_ERRORS)
        return result

    def get_latest_structure_job(self, document_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            result = db.execute(
                "SELECT id FROM structure_jobs WHERE document_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
                (document_id,),
            ).fetchone()
        return self.get_structure_job(result["id"]) if result else None

    @staticmethod
    def _structured_record_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["data"] = json.loads(result.pop("data_json"))
        result["evidence"] = json.loads(result.pop("evidence_json"))
        result["validation"] = json.loads(result.pop("validation_json"))
        result["locator"] = json.loads(result.pop("locator_json"))
        result["labels"] = json.loads(result.pop("labels_json"))
        return result

    def list_structured_records(
        self, job_id: str, page: int = 1, page_size: int = 50,
    ) -> dict[str, Any]:
        offset = (page - 1) * page_size
        with self.connection() as db:
            total = int(db.execute(
                "SELECT COUNT(*) FROM structured_records WHERE job_id=?", (job_id,),
            ).fetchone()[0])
            rows = db.execute(
                "SELECT * FROM structured_records WHERE job_id=? ORDER BY record_index LIMIT ? OFFSET ?",
                (job_id, page_size, offset),
            )
            items = [self._structured_record_dict(row) for row in rows]
        return {"items": items, **self._page_meta(page, page_size, total)}

    def get_all_structured_records(self, job_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [self._structured_record_dict(row) for row in db.execute(
                "SELECT * FROM structured_records WHERE job_id=? ORDER BY record_index", (job_id,),
            )]

    def get_structured_record(self, record_id: str) -> dict[str, Any] | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM structured_records WHERE id=?", (record_id,)).fetchone()
            return self._structured_record_dict(row) if row else None

    def update_structured_record(
        self, record_id: str, data: dict[str, Any], review_status: str,
    ) -> dict[str, Any] | None:
        now = utc_now()
        with self.connection() as db:
            row = db.execute("SELECT * FROM structured_records WHERE id=?", (record_id,)).fetchone()
            if not row:
                return None
            before = row["data_json"]
            after = json.dumps(data, ensure_ascii=False)
            db.execute(
                "INSERT INTO structured_record_edits VALUES(?,?,?,?,?)",
                (str(uuid4()), record_id, before, after, now),
            )
            db.execute(
                "UPDATE structured_records SET data_json=?,review_status=?,updated_at=? WHERE id=?",
                (after, review_status, now, record_id),
            )
            updated = db.execute("SELECT * FROM structured_records WHERE id=?", (record_id,)).fetchone()
            return self._structured_record_dict(updated)

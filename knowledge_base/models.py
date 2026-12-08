"""知识库领域模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ChunkMethod(str, Enum):
    SMART = "smart_structure"
    FIXED = "fixed_token"
    UNIT = "document_unit"
    SEMANTIC = "semantic"
    TABLE = "table_aware"
    LLM = "llm_boundary"


@dataclass(frozen=True, slots=True)
class ChunkingConfig:
    method: ChunkMethod = ChunkMethod.SMART
    chunk_size: int = 380
    overlap: int = 60
    semantic_threshold: float = 0.45

    def __post_init__(self) -> None:
        if not 80 <= self.chunk_size <= 480:
            raise ValueError("切片大小必须在 80～480 Token 之间")
        if not 0 <= self.overlap < self.chunk_size:
            raise ValueError("重叠长度必须大于等于 0 且小于切片大小")
        if self.overlap > 120:
            raise ValueError("重叠长度不能超过 120 Token")
        if not 0.0 <= self.semantic_threshold <= 1.0:
            raise ValueError("语义阈值必须在 0～1 之间")


@dataclass(frozen=True, slots=True)
class StructuralUnit:
    text: str
    locator: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    document_id: str
    index: int
    text: str
    embedding_text: str
    token_count: int
    locator: dict[str, Any]
    content_hash: str

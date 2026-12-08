"""文档中可复用的原生表格结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ExtractedTable:
    """从源文件直接读取的表格，不包含大模型生成内容。"""

    name: str
    rows: tuple[tuple[str, ...], ...]
    locator: dict[str, Any] = field(default_factory=dict)
    source_kind: str = "native"
    header_rows: int = 1

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def column_count(self) -> int:
        return max((len(row) for row in self.rows), default=0)


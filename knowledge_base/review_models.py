"""OCR 语义审校的领域模型。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ReviewIssue:
    page: int | None
    source_excerpt: str
    suggested_text: str
    issue_type: str
    confidence: str
    reason: str
    start_offset: int
    end_offset: int


@dataclass(frozen=True, slots=True)
class ReviewResult:
    issues: list[ReviewIssue]
    usage: dict[str, int]
    model: str
    rejected_count: int = 0

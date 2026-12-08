"""结构感知、表格感知、固定 Token、文档单元和语义切分。"""

from __future__ import annotations

from hashlib import sha256
import math
import re
from typing import Protocol, Sequence
from uuid import NAMESPACE_URL, uuid5

from .models import Chunk, ChunkMethod, ChunkingConfig, StructuralUnit


class EmbeddingTools(Protocol):
    def encode_tokens(self, text: str) -> list[int]: ...
    def decode_tokens(self, tokens: Sequence[int]) -> str: ...
    def encode_documents(self, texts: list[str]) -> list[list[float]]: ...


_PAGE_RE = re.compile(r"^--- 第 (\d+) 页 ---(?:（OCR）)?$")
_SLIDE_RE = re.compile(r"^--- 第 (\d+) 页幻灯片 ---$")
_SHEET_RE = re.compile(r"^--- 工作表：(.*?) ---$")
_TABLE_RE = re.compile(r"^--- 表格 (\d+) ---$")
_SENTENCE_RE = re.compile(r"(?<=[。！？；.!?;])\s*|\n+")


def _token_count(tools: EmbeddingTools, text: str) -> int:
    return len(tools.encode_tokens(text))


def _locator_prefix(locator: dict[str, object]) -> str:
    if "page" in locator:
        return f"第 {locator['page']} 页"
    if "slide" in locator:
        return f"第 {locator['slide']} 页幻灯片"
    if "sheet" in locator:
        return f"工作表：{locator['sheet']}"
    if "table" in locator:
        return f"表格 {locator['table']}"
    return ""


def structural_units(text: str) -> list[StructuralUnit]:
    """把现有提取器生成的页/工作表标记转换为结构单元。"""
    units: list[StructuralUnit] = []
    locator: dict[str, object] = {}
    body: list[str] = []

    def flush() -> None:
        content = "\n".join(body).strip()
        if content:
            units.append(StructuralUnit(content, dict(locator)))
        body.clear()

    for line in text.splitlines():
        stripped = line.strip()
        match = _PAGE_RE.match(stripped)
        if match:
            flush()
            locator = {"page": int(match.group(1)), "ocr": "（OCR）" in stripped}
            continue
        match = _SLIDE_RE.match(stripped)
        if match:
            flush()
            locator = {"slide": int(match.group(1))}
            continue
        match = _SHEET_RE.match(stripped)
        if match:
            flush()
            locator = {"sheet": match.group(1)}
            continue
        match = _TABLE_RE.match(stripped)
        if match:
            flush()
            locator = {**locator, "table": int(match.group(1))}
            continue
        body.append(line)
    flush()
    return units or ([StructuralUnit(text.strip(), {})] if text.strip() else [])


def _sentences(text: str) -> list[str]:
    return [item.strip() for item in _SENTENCE_RE.split(text) if item.strip()]


def _hard_token_windows(
    text: str, tools: EmbeddingTools, size: int, overlap: int
) -> list[str]:
    tokens = tools.encode_tokens(text)
    if not tokens:
        return []
    step = max(1, size - overlap)
    result: list[str] = []
    for start in range(0, len(tokens), step):
        decoded = tools.decode_tokens(tokens[start : start + size]).strip()
        if decoded:
            result.append(decoded)
        if start + size >= len(tokens):
            break
    return result


def _recursive_parts(text: str, tools: EmbeddingTools, size: int) -> list[str]:
    if _token_count(tools, text) <= size:
        return [text.strip()] if text.strip() else []
    for separator in ("\n\n", "\n", "。", "！", "？", "；", ". ", "; ", "，", ", "):
        pieces = [piece.strip() for piece in text.split(separator) if piece.strip()]
        if len(pieces) <= 1:
            continue
        result: list[str] = []
        current = ""
        joiner = separator if separator.strip() else "\n"
        for piece in pieces:
            candidate = f"{current}{joiner if current else ''}{piece}"
            if current and _token_count(tools, candidate) > size:
                result.extend(_recursive_parts(current, tools, size))
                current = piece
            else:
                current = candidate
        if current:
            result.extend(_recursive_parts(current, tools, size))
        return result
    return _hard_token_windows(text, tools, size, 0)


def _merge_with_overlap(
    parts: list[str], tools: EmbeddingTools, size: int, overlap: int
) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    for part in parts:
        candidate = "\n".join([*current, part]).strip()
        if current and _token_count(tools, candidate) > size:
            chunks.append("\n".join(current).strip())
            tail: list[str] = []
            tail_tokens = 0
            for previous in reversed(current):
                count = _token_count(tools, previous)
                if tail and tail_tokens + count > overlap:
                    break
                tail.insert(0, previous)
                tail_tokens += count
            current = tail
            if current and _token_count(tools, "\n".join([*current, part])) > size:
                current = []
        current.append(part)
    if current:
        chunks.append("\n".join(current).strip())
    return [item for item in chunks if item]


def _smart_chunks(unit: StructuralUnit, config: ChunkingConfig, tools: EmbeddingTools) -> list[str]:
    paragraphs = [item.strip() for item in re.split(r"\n\s*\n", unit.text) if item.strip()]
    parts: list[str] = []
    for paragraph in paragraphs or [unit.text]:
        parts.extend(_recursive_parts(paragraph, tools, config.chunk_size))
    return _merge_with_overlap(parts, tools, config.chunk_size, config.overlap)


def _semantic_chunks(unit: StructuralUnit, config: ChunkingConfig, tools: EmbeddingTools) -> list[str]:
    sentences = _sentences(unit.text)
    if len(sentences) < 2:
        return _smart_chunks(unit, config, tools)
    vectors = tools.encode_documents(sentences)
    groups: list[list[str]] = [[sentences[0]]]
    group_tokens = _token_count(tools, sentences[0])
    for index in range(1, len(sentences)):
        left, right = vectors[index - 1], vectors[index]
        similarity = sum(a * b for a, b in zip(left, right))
        sentence_tokens = _token_count(tools, sentences[index])
        should_break = (
            similarity < config.semantic_threshold
            or group_tokens + sentence_tokens > config.chunk_size
        )
        if should_break:
            groups.append([])
            group_tokens = 0
        groups[-1].append(sentences[index])
        group_tokens += sentence_tokens
    return ["".join(group).strip() for group in groups if group]


def _looks_like_table(unit: StructuralUnit) -> bool:
    lines = [line for line in unit.text.splitlines() if line.strip()]
    return bool(lines) and (
        "table" in unit.locator
        or "sheet" in unit.locator
        or sum("\t" in line for line in lines) >= max(1, len(lines) // 2)
    )


def _table_chunks(unit: StructuralUnit, config: ChunkingConfig, tools: EmbeddingTools) -> list[tuple[str, dict[str, object]]]:
    """按“表头 + 完整数据行”切分。表头会在每个块中重复，普通情况下不拆散单行。"""
    lines = [line.strip() for line in unit.text.splitlines() if line.strip()]
    if not lines:
        return []
    header, rows = lines[0], lines[1:]
    if not rows:
        return [(part, dict(unit.locator)) for part in _recursive_parts(header, tools, config.chunk_size)]

    groups: list[tuple[str, dict[str, object]]] = []
    current: list[str] = []
    row_start = 1
    for row_number, row in enumerate(rows, start=1):
        candidate = "\n".join([header, *current, row])
        if current and _token_count(tools, candidate) > config.chunk_size:
            locator = {**unit.locator, "row_start": row_start, "row_end": row_number - 1}
            groups.append(("\n".join([header, *current]), locator))
            current = []
            row_start = row_number
        if _token_count(tools, "\n".join([header, row])) > config.chunk_size:
            locator = {**unit.locator, "row_start": row_number, "row_end": row_number}
            available = max(20, config.chunk_size - _token_count(tools, header) - 2)
            for part in _hard_token_windows(row, tools, available, 0):
                groups.append((f"{header}\n{part}", locator))
            row_start = row_number + 1
        else:
            current.append(row)
    if current:
        groups.append((
            "\n".join([header, *current]),
            {**unit.locator, "row_start": row_start, "row_end": len(rows)},
        ))
    return groups


def chunks_from_candidates(
    document_id: str,
    candidates: list[tuple[str, dict[str, object]]],
    config: ChunkingConfig,
    tools: EmbeddingTools,
) -> list[Chunk]:
    """把已确定边界的原文组装成稳定切片，并对超长结果做硬上限保护。"""
    bounded: list[tuple[str, dict[str, object]]] = []
    for content, locator in candidates:
        prefix = _locator_prefix(locator)
        prefix_tokens = _token_count(tools, prefix) if prefix else 0
        if _token_count(tools, f"{prefix}\n\n{content}".strip()) <= config.chunk_size:
            bounded.append((content, locator))
            continue
        available = max(20, config.chunk_size - prefix_tokens - 2)
        bounded.extend(
            (part, locator)
            for part in _hard_token_windows(content, tools, available, min(config.overlap, available // 3))
        )

    chunks: list[Chunk] = []
    for index, (content, locator) in enumerate(bounded):
        content = content.strip()
        if not content:
            continue
        prefix = _locator_prefix(locator)
        embedding_text = f"{prefix}\n\n{content}".strip()
        digest = sha256(content.encode("utf-8")).hexdigest()
        chunk_id = str(uuid5(NAMESPACE_URL, f"{document_id}:{index}:{digest}"))
        chunks.append(Chunk(
            id=chunk_id, document_id=document_id, index=index, text=content,
            embedding_text=embedding_text, token_count=_token_count(tools, embedding_text),
            locator=locator, content_hash=digest,
        ))
    return chunks


def create_chunks(
    document_id: str,
    text: str,
    config: ChunkingConfig,
    tools: EmbeddingTools,
) -> list[Chunk]:
    units = structural_units(text)
    candidates: list[tuple[str, dict[str, object]]] = []

    if config.method is ChunkMethod.FIXED:
        for item in _hard_token_windows(text, tools, config.chunk_size, config.overlap):
            candidates.append((item, {}))
    else:
        for unit in units:
            if config.method is ChunkMethod.TABLE or _looks_like_table(unit):
                candidates.extend(_table_chunks(unit, config, tools))
                continue
            if config.method is ChunkMethod.UNIT:
                texts = _recursive_parts(unit.text, tools, config.chunk_size)
            elif config.method is ChunkMethod.SEMANTIC:
                texts = _semantic_chunks(unit, config, tools)
            else:
                texts = _smart_chunks(unit, config, tools)
            candidates.extend((item, dict(unit.locator)) for item in texts)
    return chunks_from_candidates(document_id, candidates, config, tools)

"""Build searchable row chunks while retaining prose from the source document."""

from collections import defaultdict
from dataclasses import replace
from difflib import SequenceMatcher
from hashlib import sha256
import re
from typing import Any
import unicodedata
from uuid import NAMESPACE_URL, uuid5

from .chunking import EmbeddingTools, create_chunks
from .models import Chunk, ChunkMethod, ChunkingConfig


TABLE_INDEX_CONFIG = ChunkingConfig(method=ChunkMethod.SMART)


def build_table_chunks(
    document_id: str, source_text: str, records: list[dict[str, Any]], tools: EmbeddingTools,
) -> list[Chunk]:
    selected_tables = {(record["locator"].get("slide"), record["locator"].get("table"))
                       for record in records if record["locator"].get("page") is None
                       and record["locator"].get("table") is not None}
    selected_sheets = {record["locator"].get("sheet") for record in records
                       if record["locator"].get("sheet") is not None}
    chunks = [chunk for chunk in create_chunks(document_id, source_text, TABLE_INDEX_CONFIG, tools)
              if (chunk.locator.get("slide"), chunk.locator.get("table")) not in selected_tables
              and chunk.locator.get("sheet") not in selected_sheets]
    chunks = [replace(chunk, index=index) for index, chunk in enumerate(chunks)]
    seen_locations: dict[tuple[Any, ...], int] = defaultdict(int)
    for record in records:
        locator = dict(record["locator"])
        location = tuple(locator.get(key) for key in ("page", "sheet", "slide", "table", "row"))
        seen_locations[location] += 1
        locator["kind"] = "table_row"
        locator["row_start"] = locator["row_end"] = locator["row"]
        fields = [f"{record['labels'].get(key, key)}：{value if value is not None else ''}"
                  for key, value in record["data"].items()]
        context = locator.get("table_name") or "表格"
        text = f"{context}\n" + "\n".join(fields)
        tokens = tools.encode_tokens(text)
        # The stored row remains lossless even when its embedding input is bounded.
        limit = TABLE_INDEX_CONFIG.chunk_size
        embedding_text = text if len(tokens) <= limit else tools.decode_tokens(tokens[:limit])
        digest = sha256(text.encode("utf-8")).hexdigest()
        stable_id = uuid5(NAMESPACE_URL, f"table-row:{document_id}:{location}:{seen_locations[location]}")
        chunks.append(Chunk(str(stable_id), document_id, len(chunks), text, embedding_text,
                            min(len(tokens), limit), locator, digest))
    return chunks


def _normalized(text: str) -> str:
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", text).casefold())


def row_query_match(query: str, chunk: dict[str, Any]) -> int:
    """Prefer distinctive cell values when near-identical rows share a vector neighborhood."""
    if chunk["locator"].get("kind") != "table_row":
        return 0
    needle = _normalized(query)[:500]
    if not needle:
        return 0
    best = 0
    for field in chunk["text"].splitlines()[1:]:
        _, separator, raw_value = field.partition("：")
        cell = _normalized(raw_value)[:500]
        if not separator or not cell:
            continue
        minimum_length = 2 if cell.isdecimal() else 3
        if min(len(cell), len(needle)) < minimum_length:
            continue
        match = SequenceMatcher(None, needle, cell, autojunk=False).find_longest_match().size
        if match >= minimum_length and (match == len(cell) or match == len(needle)
                                        or match >= 4 and 2 * match >= len(cell)):
            best = max(best, match)
    return best

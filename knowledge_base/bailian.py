"""阿里云百炼大模型边界切分：模型只返回句子范围，不允许改写原文。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from .chunking import _looks_like_table, _sentences, _table_chunks, chunks_from_candidates, structural_units
from .models import Chunk, ChunkingConfig


@dataclass(frozen=True, slots=True)
class BailianResult:
    chunks: list[Chunk]
    usage: dict[str, int]
    model: str


class BailianChunkingError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BailianBoundaryChunker:
    DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None,
                 model: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        self.api_key = api_key or os.getenv("DASHSCOPE_API_KEY") or os.getenv("codex")
        self.base_url = (base_url or os.getenv("BAILIAN_BASE_URL") or self.DEFAULT_BASE_URL).rstrip("/")
        self.model = model or os.getenv("BAILIAN_MODEL") or "qwen-flash"
        self.transport = transport
        self._validate_url()

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def public_status(self) -> dict[str, Any]:
        parsed = urlparse(self.base_url)
        return {"configured": self.configured, "model": self.model, "endpoint": parsed.hostname or ""}

    def _validate_url(self) -> None:
        parsed = urlparse(self.base_url)
        host = (parsed.hostname or "").lower()
        allowed = host == "dashscope.aliyuncs.com" or host.endswith(".maas.aliyuncs.com")
        if parsed.scheme != "https" or not allowed:
            raise ValueError("百炼地址必须使用 HTTPS 且属于阿里云 DashScope 域名")

    @staticmethod
    def _parse_groups(content: str, sentence_count: int) -> list[tuple[int, int]]:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.I)
        payload = json.loads(cleaned)
        groups = payload.get("groups")
        if not isinstance(groups, list) or not groups:
            raise ValueError("大模型未返回有效切分边界")
        result: list[tuple[int, int]] = []
        expected = 1
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError("大模型边界格式错误")
            start, end = group.get("start"), group.get("end")
            if not isinstance(start, int) or not isinstance(end, int) or start != expected or end < start:
                raise ValueError("大模型边界存在遗漏、重叠或乱序")
            result.append((start, end))
            expected = end + 1
        if expected != sentence_count + 1:
            raise ValueError("大模型边界未完整覆盖原文")
        return result

    def _request_groups(self, sentences: list[str], target_tokens: int) -> tuple[list[tuple[int, int]], dict[str, int]]:
        if not self.api_key:
            raise BailianChunkingError("BAILIAN_NOT_CONFIGURED", "未配置百炼 API Key")
        numbered = "\n".join(f"{index}. {text}" for index, text in enumerate(sentences, start=1))
        request = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": (
                    "你是文档切分器。仅决定连续句子的分组边界，不要改写、删除或重排。"
                    "返回 JSON：{\"groups\":[{\"start\":1,\"end\":3}]} 。"
                )},
                {"role": "user", "content": f"目标每块约 {target_tokens} Token。\n{numbered}"},
            ],
            "temperature": 0,
            "max_tokens": 512,
            "enable_thinking": False,
            "response_format": {"type": "json_object"},
        }
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                with httpx.Client(timeout=30, transport=self.transport) as client:
                    response = client.post(
                        f"{self.base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"}, json=request,
                    )
                if response.status_code == 401:
                    raise BailianChunkingError("BAILIAN_AUTH_ERROR", "百炼 API Key 无效")
                if response.status_code == 403:
                    raise BailianChunkingError("BAILIAN_PERMISSION_ERROR", "百炼拒绝请求，请检查模型权限、地域或额度限制")
                if response.status_code == 429:
                    if attempt == 0:
                        last_error = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
                        continue
                    raise BailianChunkingError("BAILIAN_RATE_LIMIT", "百炼请求过于频繁，请稍后重试")
                if response.status_code >= 500:
                    if attempt == 0:
                        last_error = httpx.HTTPStatusError("server error", request=response.request, response=response)
                        continue
                    raise BailianChunkingError("BAILIAN_SERVER_ERROR", "百炼服务暂时异常")
                if response.status_code >= 400:
                    raise BailianChunkingError("BAILIAN_REQUEST_ERROR", f"百炼请求格式被拒绝（HTTP {response.status_code}）")
                try:
                    body = response.json()
                    content = body["choices"][0]["message"]["content"]
                    usage = body.get("usage") or {}
                    return self._parse_groups(content, len(sentences)), {
                        "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                        "completion_tokens": int(usage.get("completion_tokens", 0)),
                        "total_tokens": int(usage.get("total_tokens", 0)),
                    }
                except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                    raise BailianChunkingError("BAILIAN_INVALID_RESPONSE", "百炼返回的切分结果格式无效") from exc
            except httpx.ConnectError as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise BailianChunkingError("BAILIAN_NETWORK_ERROR", "本机无法连接百炼 HTTPS 服务，请检查防火墙、代理或网络权限") from exc
            except httpx.TimeoutException as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise BailianChunkingError("BAILIAN_TIMEOUT", "百炼请求超时") from exc
            except httpx.NetworkError as exc:
                last_error = exc
                if attempt == 0:
                    continue
                raise BailianChunkingError("BAILIAN_NETWORK_ERROR", "百炼网络连接失败") from exc
        raise BailianChunkingError("BAILIAN_NETWORK_ERROR", "百炼服务不可用") from last_error

    def create_chunks(self, document_id: str, text: str, config: ChunkingConfig, tools: Any) -> BailianResult:
        candidates: list[tuple[str, dict[str, object]]] = []
        totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for unit in structural_units(text):
            if _looks_like_table(unit):
                candidates.extend(_table_chunks(unit, config, tools))
                continue
            sentences = _sentences(unit.text)
            if len(sentences) < 2:
                candidates.append((unit.text, dict(unit.locator)))
                continue
            batches: list[list[str]] = []
            current: list[str] = []
            current_tokens = 0
            for sentence in sentences:
                count = len(tools.encode_tokens(sentence))
                if current and (len(current) >= 80 or current_tokens + count > 6000):
                    batches.append(current)
                    current, current_tokens = [], 0
                current.append(sentence)
                current_tokens += count
            if current:
                batches.append(current)
            for batch in batches:
                groups, usage = self._request_groups(batch, config.chunk_size)
                for key in totals:
                    totals[key] += usage[key]
                for start, end in groups:
                    # 只从原句重建，不使用模型生成的正文。
                    candidates.append(("".join(batch[start - 1:end]), dict(unit.locator)))
        return BailianResult(chunks_from_candidates(document_id, candidates, config, tools), totals, self.model)

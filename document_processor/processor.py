"""文档来源解析和提取器分派。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

from .exceptions import ExtractionError, SourceError, UnsupportedFormatError
from .extractors import EXTRACTORS
from .inspection import inspect_file
from .models import ExtractionResult


class DocumentProcessor:
    """根据扩展名，把文档流分派给相应的文本提取器。"""

    def __init__(self, *, max_download_size: int = 50 * 1024 * 1024) -> None:
        self.max_download_size = max_download_size

    @property
    def supported_extensions(self) -> tuple[str, ...]:
        return tuple(sorted(EXTRACTORS))

    def process(self, source: str | Path) -> str:
        """处理本地文件路径或 HTTP(S) URL。"""
        return self.process_detailed(source).text

    def process_detailed(self, source: str | Path) -> ExtractionResult:
        """处理来源并返回文字和 OCR 元数据。"""
        with self._open_source(source) as (stream, filename):
            return self.process_stream_detailed(stream, filename)

    def process_stream(self, stream: BinaryIO, filename: str) -> str:
        """处理二进制文档流；filename 用于确定文件格式。"""
        return self.process_stream_detailed(stream, filename).text

    def process_stream_detailed(
        self, stream: BinaryIO, filename: str
    ) -> ExtractionResult:
        """处理二进制文档流，并返回文字和 OCR 元数据。"""
        suffix = Path(filename).suffix.lower()
        if not suffix:
            raise UnsupportedFormatError("文件名不包含扩展名，无法判断文档格式")
        if suffix not in EXTRACTORS:
            supported = ", ".join(self.supported_extensions)
            raise UnsupportedFormatError(
                f"暂不支持 {suffix} 格式；当前支持：{supported}"
            )

        try:
            if stream.seekable():
                stream.seek(0)
            data = stream.read(self.max_download_size + 1)
            if len(data) > self.max_download_size:
                raise SourceError(
                    f"文件超过 {self.max_download_size // 1024 // 1024} MB 限制"
                )
            inspection = inspect_file(data, filename)
        except SourceError:
            raise

        extractor = EXTRACTORS.get(inspection.detected_extension)
        if extractor is None:
            supported = ", ".join(self.supported_extensions)
            raise UnsupportedFormatError(
                f"暂不支持 {suffix} 格式；当前支持：{supported}"
            )

        try:
            extracted = extractor(BytesIO(data))
            if isinstance(extracted, ExtractionResult):
                return replace(extracted, format_info=inspection.to_dict())
            return ExtractionResult(text=extracted, format_info=inspection.to_dict())
        except ExtractionError:
            raise
        except ImportError as exc:
            package = getattr(exc, "name", None) or "对应依赖"
            raise ExtractionError(
                f"缺少依赖 {package}，请运行 pip install -r requirements.txt"
            ) from exc
        except Exception as exc:
            raise ExtractionError(f"解析 {filename} 失败：{exc}") from exc

    @contextmanager
    def _open_source(
        self, source: str | Path
    ) -> Iterator[tuple[BinaryIO, str]]:
        source_text = str(source)
        parsed = urlparse(source_text)

        if parsed.scheme.lower() in {"http", "https"}:
            stream, filename = self._download(source_text)
            try:
                yield stream, filename
            finally:
                stream.close()
            return

        path = Path(source).expanduser()
        if not path.is_file():
            raise SourceError(f"本地文件不存在或不是普通文件：{path}")

        try:
            with path.open("rb") as stream:
                yield stream, path.name
        except OSError as exc:
            raise SourceError(f"无法读取本地文件 {path}：{exc}") from exc

    def _download(self, url: str) -> tuple[BytesIO, str]:
        parsed = urlparse(url)
        filename = Path(unquote(parsed.path)).name
        if not filename or not Path(filename).suffix:
            raise SourceError("URL 路径中必须包含带扩展名的文件名")

        request = Request(url, headers={"User-Agent": "DocumentProcessorDemo/1.0"})
        try:
            with urlopen(request, timeout=30) as response:
                content_length = response.headers.get("Content-Length")
                if content_length and int(content_length) > self.max_download_size:
                    raise SourceError(
                        f"远程文件超过 {self.max_download_size // 1024 // 1024} MB 限制"
                    )

                data = response.read(self.max_download_size + 1)
                if len(data) > self.max_download_size:
                    raise SourceError(
                        f"远程文件超过 {self.max_download_size // 1024 // 1024} MB 限制"
                    )
        except SourceError:
            raise
        except (HTTPError, URLError, OSError, ValueError) as exc:
            raise SourceError(f"下载失败：{exc}") from exc

        return BytesIO(data), filename


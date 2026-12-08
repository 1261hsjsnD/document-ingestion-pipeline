"""HTML 可见文本提取（仅使用 Python 标准库）。"""

from html.parser import HTMLParser
from typing import BinaryIO

from .text import extract_text as decode_text


class _VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._ignored_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            text = " ".join(data.split())
            if text:
                self.parts.append(text)


def extract_text(stream: BinaryIO) -> str:
    parser = _VisibleTextParser()
    parser.feed(decode_text(stream))
    return "\n".join(parser.parts)


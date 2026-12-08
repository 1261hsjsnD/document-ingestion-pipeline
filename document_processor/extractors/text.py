"""纯文本及文本型配置文件提取。"""

from typing import BinaryIO


def extract_text(stream: BinaryIO) -> str:
    data = stream.read()
    for encoding in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode("utf-8", errors="replace")


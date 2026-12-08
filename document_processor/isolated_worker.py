"""独立文档解析子进程入口。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .exceptions import DocumentProcessorError
from .processor import DocumentProcessor
from .serialization import extraction_to_dict


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--filename", required=True)
    parser.add_argument("--output", required=True)
    arguments = parser.parse_args()
    source = Path(arguments.source).resolve()
    output = Path(arguments.output).resolve()
    if not source.is_file():
        raise FileNotFoundError("隔离解析源文件不存在")
    try:
        with source.open("rb") as stream:
            result = DocumentProcessor().process_stream_detailed(stream, arguments.filename)
        payload = {"ok": True, "result": extraction_to_dict(result)}
        return_code = 0
    except DocumentProcessorError as exc:
        payload = {
            "ok": False, "error_code": type(exc).__name__,
            "error_message": str(exc)[:500],
        }
        return_code = 2
    except Exception:
        payload = {
            "ok": False, "error_code": "ISOLATED_WORKER_ERROR",
            "error_message": "隔离解析进程发生未预期错误",
        }
        return_code = 3
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())


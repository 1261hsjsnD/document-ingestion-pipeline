"""文档处理器 Demo 的命令行入口。"""

from __future__ import annotations

import argparse
import sys

from document_processor import DocumentProcessor, DocumentProcessorError


def configure_output_encoding() -> None:
    """让 Windows 终端和重定向文件统一使用 UTF-8。"""
    for output in (sys.stdout, sys.stderr):
        reconfigure = getattr(output, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="从本地文件或 URL 中提取文本")
    parser.add_argument("source", help="本地文件路径或 HTTP(S) URL")
    parser.add_argument(
        "-o",
        "--output",
        help="把结果写入指定 UTF-8 文本文件；不填写时输出到终端",
    )
    return parser


def main() -> int:
    configure_output_encoding()
    args = build_parser().parse_args()
    processor = DocumentProcessor()

    try:
        text = processor.process(args.source)
    except DocumentProcessorError as exc:
        print(f"处理失败：{exc}", file=sys.stderr)
        return 1

    if args.output:
        with open(args.output, "w", encoding="utf-8") as output_file:
            output_file.write(text)
        print(f"提取结果已写入：{args.output}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


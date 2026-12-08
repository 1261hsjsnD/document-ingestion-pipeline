"""在独立 Python 子进程中解析不可信文档。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from .exceptions import ExtractionError, FileValidationError, UnsupportedFormatError
from .models import ExtractionResult
from .serialization import extraction_from_dict


def parse_file_isolated(
    source_path: Path, filename: str, *, timeout_seconds: int = 180,
) -> ExtractionResult:
    if not source_path.is_file():
        raise ExtractionError("待解析文件不存在")
    with TemporaryDirectory(prefix="document-parser-") as directory:
        output = Path(directory) / "result.json"
        command = [
            sys.executable, "-m", "document_processor.isolated_worker",
            "--source", str(source_path.resolve()),
            "--filename", filename,
            "--output", str(output),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            child_env = os.environ.copy()
            child_env.update({
                "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2",
                "TOKENIZERS_PARALLELISM": "false",
            })
            completed = subprocess.run(
                command, cwd=str(Path(__file__).resolve().parent.parent),
                capture_output=True, text=True, timeout=timeout_seconds,
                check=False, creationflags=creationflags, env=child_env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExtractionError(f"文档解析超过 {timeout_seconds} 秒，已终止隔离进程") from exc
        if not output.is_file():
            raise ExtractionError("隔离解析失败，请确认文件未损坏且未超过资源限制")
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
            if not payload.get("ok"):
                code = payload.get("error_code")
                message = str(payload.get("error_message") or "隔离解析失败")[:500]
                if code == "FileValidationError":
                    raise FileValidationError(message)
                if code == "UnsupportedFormatError":
                    raise UnsupportedFormatError(message)
                raise ExtractionError(message)
            return extraction_from_dict(payload["result"])
        except (FileValidationError, UnsupportedFormatError, ExtractionError):
            raise
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ExtractionError(f"隔离解析结果无效：{exc}") from exc


"""Web 应用配置。"""

from pathlib import Path

MAX_UPLOAD_SIZE = 50 * 1024 * 1024
# multipart 边界和字段头需要少量额外空间。
MAX_REQUEST_BODY_SIZE = MAX_UPLOAD_SIZE + 1024 * 1024
MAX_CONCURRENT_PARSERS = 2
PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"


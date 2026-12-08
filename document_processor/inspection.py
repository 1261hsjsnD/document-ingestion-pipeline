"""上传文件的内容签名、内部结构和资源规模预检。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from io import BytesIO
import mimetypes
from pathlib import Path
import zipfile

from PIL import Image, UnidentifiedImageError

from .exceptions import FileValidationError


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".json", ".xml", ".yaml", ".yml", ".ini",
    ".cfg", ".conf", ".log", ".sql", ".py", ".js", ".css", ".html", ".htm", ".csv",
}
OOXML_MARKERS = {
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
    ".xlsm": "xl/workbook.xml",
    ".pptx": "ppt/presentation.xml",
}
IMAGE_FORMAT_TO_EXTENSION = {
    "PNG": ".png", "JPEG": ".jpg", "BMP": ".bmp", "TIFF": ".tiff",
}
MAX_ARCHIVE_UNCOMPRESSED = 500 * 1024 * 1024
MAX_ARCHIVE_RATIO = 200


@dataclass(frozen=True, slots=True)
class FileInspection:
    declared_extension: str
    detected_extension: str
    detected_mime: str
    status: str
    issues: tuple[str, ...] = ()
    encrypted: bool = False
    page_count: int | None = None
    archive_uncompressed_bytes: int | None = None

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["issues"] = list(self.issues)
        return result


def _inspect_office_zip(data: bytes, extension: str) -> tuple[int, tuple[str, ...]]:
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            names = {item.filename.replace("\\", "/") for item in infos}
            marker = OOXML_MARKERS[extension]
            if marker not in names:
                raise FileValidationError(f"文件内容不是有效的 {extension} 文档")
            if any(name.startswith("/") or "../" in f"/{name}" for name in names):
                raise FileValidationError("Office 文档包含不安全的内部路径")
            total = sum(max(0, item.file_size) for item in infos)
            compressed = sum(max(1, item.compress_size) for item in infos)
            if total > MAX_ARCHIVE_UNCOMPRESSED:
                raise FileValidationError("Office 文档解压后体积超过 500 MB 安全限制")
            if total > 10 * 1024 * 1024 and total / compressed > MAX_ARCHIVE_RATIO:
                raise FileValidationError("Office 文档压缩比异常，疑似压缩炸弹")
            return total, ()
    except FileValidationError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise FileValidationError(f"Office 文档内部结构损坏：{exc}") from exc


def _inspect_pdf(data: bytes) -> tuple[bool, int | None]:
    if not data.startswith(b"%PDF-"):
        raise FileValidationError("PDF 文件头签名不正确")
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data), strict=False)
        encrypted = bool(reader.is_encrypted)
        if encrypted:
            raise FileValidationError("PDF 已加密，当前不能安全解析")
        return encrypted, len(reader.pages)
    except FileValidationError:
        raise
    except Exception as exc:
        raise FileValidationError(f"PDF 文件损坏或结构不完整：{exc}") from exc


def _inspect_image(data: bytes, declared: str) -> tuple[str, int]:
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        with Image.open(BytesIO(data)) as image:
            detected = IMAGE_FORMAT_TO_EXTENSION.get((image.format or "").upper(), declared)
            frames = int(getattr(image, "n_frames", 1))
            return detected, frames
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise FileValidationError(f"图片文件损坏或格式不正确：{exc}") from exc


def inspect_file(data: bytes, filename: str) -> FileInspection:
    """检查文件真实类型；不通过时抛出可安全展示的验证错误。"""
    if not data:
        raise FileValidationError("不能处理空文件")
    declared = Path(filename).suffix.lower()
    detected = declared
    encrypted = False
    page_count: int | None = None
    archive_size: int | None = None
    issues: list[str] = []

    if declared == ".pdf":
        encrypted, page_count = _inspect_pdf(data)
        detected = ".pdf"
    elif declared in OOXML_MARKERS:
        if not data.startswith(b"PK"):
            raise FileValidationError(f"{declared} 文件头不是有效的 Office Open XML 格式")
        archive_size, _ = _inspect_office_zip(data, declared)
    elif declared == ".xls":
        if not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
            raise FileValidationError(".xls 文件头不是有效的复合文档格式")
    elif declared in IMAGE_EXTENSIONS:
        detected, page_count = _inspect_image(data, declared)
        equivalent = {declared, detected} <= {".jpg", ".jpeg"} or {declared, detected} <= {".tif", ".tiff"}
        if detected != declared and not equivalent:
            raise FileValidationError(f"文件后缀 {declared} 与实际图片格式 {detected} 不一致")
    elif declared in TEXT_EXTENSIONS:
        sample = data[:65536]
        if sample and sample.count(b"\x00") / len(sample) > 0.01:
            raise FileValidationError("文本文件包含大量二进制空字节，实际格式可能与后缀不一致")
    else:
        raise FileValidationError(f"不支持或无法验证的文件格式：{declared or '无后缀'}")

    mime = mimetypes.guess_type(f"file{detected}")[0] or "application/octet-stream"
    return FileInspection(
        declared_extension=declared,
        detected_extension=detected,
        detected_mime=mime,
        status="allowed",
        issues=tuple(issues),
        encrypted=encrypted,
        page_count=page_count,
        archive_uncompressed_bytes=archive_size,
    )

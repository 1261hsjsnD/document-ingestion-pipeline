"""统一文档文本提取接口。"""

from .exceptions import (
    DocumentProcessorError,
    ExtractionError,
    FileValidationError,
    OcrError,
    OcrPageLimitError,
    SourceError,
    UnsupportedFormatError,
)
from .models import ExtractionResult
from .processor import DocumentProcessor

__all__ = [
    "DocumentProcessor",
    "DocumentProcessorError",
    "ExtractionError",
    "FileValidationError",
    "ExtractionResult",
    "OcrError",
    "OcrPageLimitError",
    "SourceError",
    "UnsupportedFormatError",
]


"""OCR 服务公共接口。"""

from .engine import OcrTextResult, is_ocr_initialized, recognize_image
from .settings import (
    MAX_IMAGE_PIXELS, MAX_OCR_IMAGE_SIDE, MAX_OCR_PAGES, MIN_OCR_CONFIDENCE,
    OCR_DPI, OCR_ENGINE_NAME,
)

__all__ = [
    "MAX_IMAGE_PIXELS",
    "MAX_OCR_IMAGE_SIDE",
    "MAX_OCR_PAGES",
    "OCR_DPI",
    "OCR_ENGINE_NAME",
    "MIN_OCR_CONFIDENCE",
    "OcrTextResult",
    "is_ocr_initialized",
    "recognize_image",
]


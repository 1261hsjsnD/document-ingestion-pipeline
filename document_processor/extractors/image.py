"""常见扫描图片及多页 TIFF OCR。"""

from __future__ import annotations

from typing import BinaryIO
import warnings

from PIL import Image, UnidentifiedImageError

from ..exceptions import ExtractionError, OcrPageLimitError
from ..models import ExtractionResult
from ..ocr import (
    MAX_IMAGE_PIXELS,
    MAX_OCR_PAGES,
    OCR_ENGINE_NAME,
    recognize_image,
)
from ..ocr.quality import page_quality, prepare_image


def extract_text(stream: BinaryIO) -> ExtractionResult:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            source = Image.open(stream)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombWarning) as exc:
        raise ExtractionError(f"无法读取图片：{exc}") from exc

    with source:
        frame_count = int(getattr(source, "n_frames", 1))
        if frame_count > MAX_OCR_PAGES:
            raise OcrPageLimitError(
                f"图片包含 {frame_count} 页，超过 {MAX_OCR_PAGES} 页 OCR 限制"
            )

        pages: list[str] = []
        ocr_pages: list[int] = []
        ocr_details = []
        for frame_index in range(frame_count):
            source.seek(frame_index)
            width, height = source.size
            if width * height > MAX_IMAGE_PIXELS:
                raise ExtractionError(
                    f"第 {frame_index + 1} 页图片像素超过 {MAX_IMAGE_PIXELS:,} 限制"
                )

            raw_image = source.convert("RGB").copy()
            try:
                image, prepare_issues = prepare_image(raw_image)
                try:
                    result = recognize_image(image)
                    detail = page_quality(frame_index + 1, image, result, prepare_issues)
                finally:
                    image.close()
            finally:
                raw_image.close()

            page_number = frame_index + 1
            pages.append(f"--- 第 {page_number} 页 ---（OCR）\n{result.text}".rstrip())
            ocr_pages.append(page_number)
            ocr_details.append(detail)

    return ExtractionResult(
        text="\n\n".join(pages),
        ocr_used=True,
        ocr_engine=OCR_ENGINE_NAME,
        ocr_pages=tuple(ocr_pages),
        page_count=frame_count,
        ocr_details=tuple(ocr_details),
    )


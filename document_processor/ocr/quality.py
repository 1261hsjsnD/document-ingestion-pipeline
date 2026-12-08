"""OCR 图像预处理和页级质量评分。"""

from __future__ import annotations

from PIL import Image, ImageFilter, ImageOps, ImageStat

from ..models import OcrLine, OcrPageDetail
from .engine import OcrTextResult
from .settings import MAX_OCR_IMAGE_SIDE, MIN_OCR_CONFIDENCE


def prepare_image(image: Image.Image) -> tuple[Image.Image, tuple[str, ...]]:
    """修正手机照片方向，并在不放大的前提下限制超大图片。"""
    issues: list[str] = []
    prepared = ImageOps.exif_transpose(image).convert("RGB")
    if prepared.size != image.size:
        issues.append("已根据 EXIF 修正图片方向")
    if max(prepared.size) > MAX_OCR_IMAGE_SIDE:
        prepared.thumbnail((MAX_OCR_IMAGE_SIDE, MAX_OCR_IMAGE_SIDE), Image.Resampling.LANCZOS)
        issues.append("图片尺寸过大，OCR 前已等比缩放")
    gray = ImageOps.grayscale(prepared)
    contrast = float(ImageStat.Stat(gray).stddev[0])
    if contrast < 22:
        enhanced = ImageOps.autocontrast(prepared, cutoff=1)
        prepared.close()
        prepared = enhanced
        issues.append("图片对比度偏低，OCR 前已增强")
    gray.close()
    return prepared, tuple(issues)


def page_quality(page: int, image: Image.Image, result: OcrTextResult, pre_issues: tuple[str, ...] = ()) -> OcrPageDetail:
    issues = list(pre_issues)
    gray = ImageOps.grayscale(image)
    contrast = float(ImageStat.Stat(gray).stddev[0])
    edges = gray.filter(ImageFilter.FIND_EDGES)
    sharpness = float(ImageStat.Stat(edges).var[0])
    gray.close()
    edges.close()
    if contrast < 18:
        issues.append("页面对比度较低")
    if sharpness < 120:
        issues.append("页面可能模糊")
    if result.average_confidence is not None and result.average_confidence < MIN_OCR_CONFIDENCE:
        issues.append("OCR 平均置信度较低，建议人工复核")
    if result.line_count == 0:
        issues.append("未识别到文字")
    confidence = result.average_confidence if result.average_confidence is not None else 0.5
    penalty = min(0.45, len(issues) * 0.08)
    score = round(max(0.0, min(1.0, confidence - penalty + 0.08)), 4)
    lines = tuple(OcrLine(text=text, confidence=score_value, box=box) for text, score_value, box in result.lines)
    return OcrPageDetail(
        page=page,
        character_count=sum(not char.isspace() for char in result.text),
        line_count=result.line_count,
        average_confidence=result.average_confidence,
        quality_score=score,
        issues=tuple(dict.fromkeys(issues)),
        lines=lines,
    )

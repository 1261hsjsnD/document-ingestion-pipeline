"""RapidOCR 的延迟加载、线程安全封装。"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import fmean
from threading import Lock
from typing import Any

from ..exceptions import OcrError
from .settings import OCR_ENGINE_NAME


@dataclass(frozen=True, slots=True)
class OcrTextResult:
    text: str
    line_count: int
    average_confidence: float | None
    lines: tuple[tuple[str, float | None, tuple[tuple[float, float], ...]], ...] = ()


_initialization_lock = Lock()
_inference_lock = Lock()
_engine: Any | None = None


def _get_engine() -> Any:
    global _engine
    if _engine is not None:
        return _engine

    with _initialization_lock:
        if _engine is None:
            try:
                from rapidocr import RapidOCR

                _engine = RapidOCR()
            except Exception as exc:
                raise OcrError(f"OCR 引擎初始化失败：{exc}") from exc
    return _engine


def is_ocr_initialized() -> bool:
    return _engine is not None


def recognize_image(image: Any) -> OcrTextResult:
    """识别 Pillow 图片、图片字节或 RapidOCR 支持的其他图像输入。"""
    engine = _get_engine()
    try:
        # ONNX Runtime 会并行使用 CPU；串行调用可避免多个大页面同时挤占内存。
        with _inference_lock:
            output = engine(image)
    except Exception as exc:
        raise OcrError(f"OCR 识别失败：{exc}") from exc

    raw_texts = getattr(output, "txts", None)
    raw_scores = getattr(output, "scores", None)
    raw_boxes = getattr(output, "boxes", None)
    texts = tuple(raw_texts) if raw_texts is not None else ()
    scores = tuple(float(score) for score in raw_scores) if raw_scores is not None else ()
    boxes = tuple(raw_boxes) if raw_boxes is not None else ()
    normalized: list[str] = []
    lines: list[tuple[str, float | None, tuple[tuple[float, float], ...]]] = []
    for index, raw_text in enumerate(texts):
        text = str(raw_text).strip()
        if not text:
            continue
        normalized.append(text)
        score = scores[index] if index < len(scores) else None
        raw_box = boxes[index] if index < len(boxes) else ()
        points: list[tuple[float, float]] = []
        try:
            for point in raw_box:
                points.append((round(float(point[0]), 2), round(float(point[1]), 2)))
        except (TypeError, ValueError, IndexError):
            points = []
        lines.append((text, score, tuple(points)))
    confidence = round(fmean(scores), 5) if scores else None
    return OcrTextResult(
        text="\n".join(normalized),
        line_count=len(normalized),
        average_confidence=confidence,
        lines=tuple(lines),
    )


def engine_name() -> str:
    return OCR_ENGINE_NAME


"""使用 PDFium 将 PDF 页面渲染成 OCR 图片。"""

from __future__ import annotations

from types import TracebackType

from PIL import Image

from ..exceptions import OcrError
from .settings import OCR_DPI


class PdfRenderer:
    def __init__(self, pdf_data: bytes) -> None:
        try:
            import pypdfium2 as pdfium

            self._document = pdfium.PdfDocument(pdf_data)
        except Exception as exc:
            raise OcrError(f"扫描 PDF 渲染器初始化失败：{exc}") from exc

    @property
    def page_count(self) -> int:
        return len(self._document)

    def render_page(self, page_index: int) -> Image.Image:
        page = None
        bitmap = None
        try:
            page = self._document[page_index]
            bitmap = page.render(scale=OCR_DPI / 72)
            # copy 后即可安全释放 PDFium 的原生位图。
            return bitmap.to_pil().convert("RGB").copy()
        except Exception as exc:
            raise OcrError(f"第 {page_index + 1} 页渲染失败：{exc}") from exc
        finally:
            if bitmap is not None:
                bitmap.close()
            if page is not None:
                page.close()

    def close(self) -> None:
        self._document.close()

    def __enter__(self) -> "PdfRenderer":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


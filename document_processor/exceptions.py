"""文档处理器异常定义。"""


class DocumentProcessorError(Exception):
    """所有可预期文档处理错误的基类。"""


class SourceError(DocumentProcessorError):
    """文件来源无效、无法读取或下载失败。"""


class UnsupportedFormatError(DocumentProcessorError):
    """文件扩展名不在支持列表中。"""

    retryable = False


class ExtractionError(DocumentProcessorError):
    """提取器无法解析文档。"""


class FileValidationError(ExtractionError):
    """文件内容、签名或内部结构未通过安全预检。"""

    retryable = False


class OcrError(ExtractionError):
    """OCR 无法识别或初始化。"""


class OcrPageLimitError(OcrError):
    """需要 OCR 的页面数量超过安全限制。"""



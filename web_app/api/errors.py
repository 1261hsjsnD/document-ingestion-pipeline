"""统一 API 错误模型和异常处理器。"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHttpException

logger = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return _error_response(422, "INVALID_REQUEST", "请上传一个有效的文档文件")

    @app.exception_handler(StarletteHttpException)
    async def handle_http_error(
        request: Request, exc: StarletteHttpException
    ) -> JSONResponse:
        if exc.status_code == 413:
            return _error_response(413, "FILE_TOO_LARGE", "上传内容超过 50 MB 限制")
        message = str(exc.detail) if exc.detail else "请求处理失败"
        return _error_response(exc.status_code, "HTTP_ERROR", message)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "未处理的 Web 请求异常",
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        return _error_response(500, "INTERNAL_ERROR", "服务器内部错误")


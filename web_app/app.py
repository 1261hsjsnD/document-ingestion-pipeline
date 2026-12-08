"""FastAPI 应用入口。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api.errors import register_exception_handlers
from .api.knowledge_routes import router as knowledge_router, service as knowledge_service
from .api.routes import router
from .api.structured_routes import router as structured_router
from .config import MAX_REQUEST_BODY_SIZE

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="文档文本提取器",
    description="上传常见文档并提取文字；扫描 PDF 和图片自动执行 OCR。",
    version="1.0.0",
    max_body_size=MAX_REQUEST_BODY_SIZE,
)
register_exception_handlers(app)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "testserver"],
)
app.include_router(router)
app.include_router(knowledge_router)
app.include_router(structured_router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def protect_local_write_origins(request: Request, call_next):
    """无登录本地模式下阻止外部网页借浏览器发起写操作。"""
    if request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        if origin:
            from urllib.parse import urlparse

            hostname = (urlparse(origin).hostname or "").lower()
            if hostname not in {"127.0.0.1", "localhost", "testserver"}:
                return JSONResponse(
                    {"error": {"code": "UNTRUSTED_ORIGIN", "message": "拒绝来自非本机页面的写操作"}},
                    status_code=403,
                )
    return await call_next(request)


@app.get("/", include_in_schema=False, response_class=FileResponse)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.on_event("shutdown")
def shutdown_knowledge_service() -> None:
    knowledge_service.close()


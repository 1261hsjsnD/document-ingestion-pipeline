"""本地文档知识库：切分、向量化、元数据和检索。"""

from .models import ChunkMethod, ChunkingConfig
from .service import KnowledgeBaseService

__all__ = ["ChunkMethod", "ChunkingConfig", "KnowledgeBaseService"]

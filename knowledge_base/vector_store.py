"""Qdrant 本地向量存储。"""

from __future__ import annotations

from pathlib import Path
import re
from threading import Lock
from typing import Any

from .models import Chunk


class QdrantVectorStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.mkdir(parents=True, exist_ok=True)
        self._client = None
        self._lock = Lock()

    def _get_client(self):
        if self._client is None:
            with self._lock:
                if self._client is None:
                    from qdrant_client import QdrantClient

                    self._client = QdrantClient(path=str(self.path))
        return self._client

    @staticmethod
    def collection_name(model_name: str, dimension: int) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_]+", "_", model_name).strip("_").lower()
        return f"document_chunks_{safe}_{dimension}_v1"

    def ensure_collection(self, collection: str, dimension: int) -> None:
        from qdrant_client.models import Distance, VectorParams

        client = self._get_client()
        if not client.collection_exists(collection):
            client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
            )

    def upsert(
        self, collection: str, chunks: list[Chunk], vectors: list[list[float]],
        metadata: dict[str, Any], filename: str,
    ) -> None:
        from qdrant_client.models import PointStruct

        points = []
        for chunk, vector in zip(chunks, vectors):
            points.append(PointStruct(
                id=chunk.id,
                vector=vector,
                payload={
                    "chunk_id": chunk.id,
                    "document_id": chunk.document_id,
                    "filename": filename,
                    "chunk_index": chunk.index,
                    "locator": chunk.locator,
                    "metadata": metadata,
                },
            ))
        if points:
            self._get_client().upsert(collection_name=collection, points=points, wait=True)

    def search(
        self, collection: str, vector: list[float], top_k: int,
        score_threshold: float | None, document_ids: list[str] | None,
        metadata_filters: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

        must = []
        if document_ids:
            must.append(FieldCondition(key="document_id", match=MatchAny(any=document_ids)))
        for key, value in (metadata_filters or {}).items():
            must.append(FieldCondition(key=f"metadata.{key}", match=MatchValue(value=value)))
        query_filter = Filter(must=must) if must else None
        response = self._get_client().query_points(
            collection_name=collection,
            query=vector,
            query_filter=query_filter,
            limit=top_k,
            score_threshold=score_threshold,
            with_payload=True,
        )
        return [
            {"id": str(point.id), "score": point.score, "payload": point.payload or {}}
            for point in response.points
        ]

    def update_metadata(self, collection: str, document_id: str, metadata: dict[str, Any]) -> None:
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        self._get_client().set_payload(
            collection_name=collection,
            payload={"metadata": metadata},
            points=Filter(must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]),
            wait=True,
        )

    def delete_document(self, collection: str, document_id: str) -> None:
        """在重新向量化前移除该文档的旧切片，避免检索到过期边界。"""
        from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

        self._get_client().delete(
            collection_name=collection,
            points_selector=FilterSelector(filter=Filter(
                must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
            )),
            wait=True,
        )

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

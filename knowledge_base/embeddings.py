"""本地 Sentence Transformers 嵌入模型封装。"""

from __future__ import annotations

from collections.abc import Sequence
from threading import Lock


class SentenceTransformerEmbedder:
    def __init__(
        self,
        model_name: str = "BAAI/bge-small-zh-v1.5",
        model_path: str | None = None,
    ) -> None:
        self.model_name = model_name
        self.model_path = model_path
        self._model = None
        self._lock = Lock()

    def _load(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from sentence_transformers import SentenceTransformer

                    self._model = SentenceTransformer(self.model_path or self.model_name)
        return self._model

    @property
    def dimension(self) -> int:
        model = self._load()
        getter = getattr(model, "get_embedding_dimension", None)
        if getter is None:
            getter = model.get_sentence_embedding_dimension
        return int(getter())

    def encode_tokens(self, text: str) -> list[int]:
        return list(self._load().tokenizer.encode(text, add_special_tokens=False))

    def decode_tokens(self, tokens: Sequence[int]) -> str:
        return self._load().tokenizer.decode(list(tokens), skip_special_tokens=True)

    def encode_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._load().encode(
            texts,
            batch_size=16,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [vector.tolist() for vector in vectors]

    def encode_query(self, query: str) -> list[float]:
        return self.encode_documents([query])[0]

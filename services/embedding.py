"""Embedding service.

Uses FastEmbed's ONNX build of sentence-transformers/all-MiniLM-L6-v2 when
available. FastEmbed needs no PyTorch, which keeps the deployed footprint small
enough for a 512 MB instance. If the model cannot be loaded (package missing,
no internet for the first download, restricted machine), the service falls back
to a deterministic scikit-learn HashingVectorizer so the application still
works end-to-end.
"""

from __future__ import annotations

import logging
import threading

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer

from config import Config

logger = logging.getLogger(__name__)


class EmbeddingService:
    def __init__(self) -> None:
        self._model = None
        self._backend: str | None = None
        self._lock = threading.Lock()
        self._hasher = HashingVectorizer(
            n_features=Config.HASHING_DIMENSIONS,
            ngram_range=(1, 2),
            alternate_sign=False,
            norm="l2",
            strip_accents="unicode",
            lowercase=True,
        )

    def _initialise(self) -> None:
        if self._backend is not None:
            return
        with self._lock:
            if self._backend is not None:
                return
            if Config.EMBEDDING_BACKEND == "tfidf":
                self._backend = "tfidf"
                logger.warning("Embedding backend forced to TF-IDF hashing vectorizer")
                return

            try:
                from fastembed import TextEmbedding

                options: dict = {"model_name": Config.EMBEDDING_MODEL}
                if Config.FASTEMBED_CACHE_DIR:
                    options["cache_dir"] = Config.FASTEMBED_CACHE_DIR
                if Config.FASTEMBED_THREADS:
                    options["threads"] = Config.FASTEMBED_THREADS
                self._model = TextEmbedding(**options)
                self._backend = "fastembed"
                logger.info("Loaded FastEmbed model: %s", Config.EMBEDDING_MODEL)
            except Exception as exc:  # noqa: BLE001 - graceful degradation is intended
                logger.warning("FastEmbed unavailable (%s); using TF-IDF hashing fallback", exc)
                self._model = None
                self._backend = "tfidf"

    @property
    def backend(self) -> str:
        self._initialise()
        return self._backend

    @property
    def model_id(self) -> str:
        """Stable identifier stored alongside cached paper embeddings."""
        self._initialise()
        if self._backend == "fastembed":
            return f"fastembed:{Config.EMBEDDING_MODEL}"
        return "tfidf-hashing-4096"

    @staticmethod
    def _normalise(vectors: np.ndarray) -> np.ndarray:
        vectors = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        return vectors / norms

    def encode(self, texts: str | list[str]) -> np.ndarray:
        """Return L2-normalised float32 vectors, one row per input text."""
        if isinstance(texts, str):
            texts = [texts]
        texts = [text if text and text.strip() else "untitled document" for text in texts]
        self._initialise()

        if self._backend == "fastembed":
            vectors = self._normalise(np.vstack(list(self._model.embed(texts))))
        else:
            vectors = self._hasher.transform(texts).toarray()

        return np.ascontiguousarray(vectors, dtype=np.float32)

    def status(self) -> dict:
        return {
            "backend": self.backend,
            "model": Config.EMBEDDING_MODEL if self.backend == "fastembed" else "HashingVectorizer (scikit-learn)",
            "dimensions": int(self.encode("test").shape[1]),
            "cache_key": self.model_id,
            "semantic_scholar_enabled": True,
            "semantic_scholar_api_key": bool(Config.S2_API_KEY),
        }


embedder = EmbeddingService()

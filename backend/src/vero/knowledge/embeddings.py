"""Optional embeddings for vector search, from any OpenAI-compatible /embeddings API.

The endpoint is operator configuration (like VERO_OPENAI_COMPAT) and may point at a
private address such as a local Ollama. Neither users nor the model can change it.
"""

from __future__ import annotations

from typing import Protocol

import httpx
import numpy as np
from numpy.typing import NDArray

from vero.config import Settings

Vector = NDArray[np.float32]


class EmbeddingError(Exception):
    pass


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str]) -> list[Vector]: ...


def normalize(v: Vector) -> Vector:
    n = float(np.linalg.norm(v))
    return (v / n).astype(np.float32) if n > 0 else v.astype(np.float32)


def to_blob(v: Vector) -> bytes:
    return np.asarray(v, dtype="<f4").tobytes()


def from_blob(b: bytes) -> Vector:
    return np.frombuffer(b, dtype="<f4")


class OpenAICompatEmbedder:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        batch_size: int = 32,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = base_url.rstrip("/") + "/embeddings"
        self.model = model
        self.api_key = api_key
        self.batch_size = batch_size
        self.transport = transport

    async def embed(self, texts: list[str]) -> list[Vector]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        out: list[Vector] = []
        async with httpx.AsyncClient(
            transport=self.transport, timeout=60, follow_redirects=False
        ) as client:
            for i in range(0, len(texts), self.batch_size):
                batch = texts[i : i + self.batch_size]
                try:
                    r = await client.post(
                        self.url, json={"model": self.model, "input": batch}, headers=headers
                    )
                except httpx.HTTPError as exc:
                    raise EmbeddingError(
                        f"Embedding service unreachable ({type(exc).__name__})"
                    ) from None
                if r.status_code != 200:
                    raise EmbeddingError(f"Embedding service returned {r.status_code}")
                try:
                    data = sorted(r.json()["data"], key=lambda d: d["index"])
                    vecs = [normalize(np.asarray(d["embedding"], dtype=np.float32)) for d in data]
                except (KeyError, TypeError, ValueError):
                    raise EmbeddingError(
                        "Embedding service returned an unexpected response"
                    ) from None
                if len(vecs) != len(batch):
                    raise EmbeddingError("Embedding service returned the wrong number of vectors")
                out.extend(vecs)
        return out


def embedder_for(settings: Settings) -> Embedder | None:
    if not settings.embeddings_enabled:
        return None
    assert settings.embedding_base_url and settings.embedding_model
    key = settings.embedding_api_key.get_secret_value() if settings.embedding_api_key else None
    return OpenAICompatEmbedder(
        settings.embedding_base_url, settings.embedding_model, key, settings.embedding_batch_size
    )

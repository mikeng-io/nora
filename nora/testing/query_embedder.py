"""A stand-in for the embedding model: texts that share words lie near, one hashed axis a word."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence

__all__ = ["DIMENSIONS", "FakeQueryEmbedder", "bag_of_words"]

#: The production width (`nora.infra.embedder.DIMENSIONS`).
DIMENSIONS = 2048

_TOKEN = re.compile(r"\w+")


def bag_of_words(text: str) -> list[float]:
    """A unit vector with one hashed axis per distinct word of `text`
    (lower-cased); the empty text gets an axis of its own. Two texts' cosine
    is their shared words over the root of the product of their counts."""
    vec = [0.0] * DIMENSIONS
    words = set(_TOKEN.findall(text.lower())) or {"\x00"}
    for word in words:
        vec[int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % DIMENSIONS] += 1
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


class FakeQueryEmbedder:
    """`nora.domain.memory_index.QueryEmbedder`: `vectors[text]` when given,
    else `bag_of_words(text)`; raises `fail` when set (the embedder down).
    Records every text it was asked to embed."""

    def __init__(
        self, vectors: Mapping[str, Sequence[float]] | None = None, *,
        fail: BaseException | None = None,
    ) -> None:
        self.vectors = dict(vectors or {})
        self.fail = fail
        self.calls: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        if self.fail is not None:
            raise self.fail
        vec = list(self.vectors.get(text) or bag_of_words(text))
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec]

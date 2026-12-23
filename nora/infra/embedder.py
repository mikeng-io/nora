"""Use last-token pooling and normalized vectors so cosine and inner product rank alike. Stop
the tick on an outage because it says nothing about the input. Back off individual rejections
and continue. Limit exception text to a status or class because inputs contain room content.
A crafted image must fail here, never inside the shared server: an oversized one is refused
before it is decoded.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import time
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any, NamedTuple

import aiohttp

from nora.domain.embedder_input import FORMAT_VERSION, image_prompt, text_prompt
from nora.domain.model_spending import ModelSpending, SpendingRefusedError

__all__ = [
    "DIMENSIONS",
    "MAX_DECODE_PIXELS",
    "MAX_SEND_PIXELS",
    "QUERY_TIMEOUT_SECONDS",
    "SAFE_TEXT_CHARS",
    "SERVED_MODEL_TTL_SECONDS",
    "TOKEN_BUDGET",
    "EmbedInputRejectedError",
    "EmbedderRejectedError",
    "EmbedderUnavailableError",
    "LlamaEmbedder",
    "TextVector",
    "fingerprint",
    "model_file",
]

#: Qwen3-VL-Embedding-2B's width (store 2048, index the first 256).
DIMENSIONS = 2048

#: The server's micro-batch (`-ub 2048`, the bake-off's): a pooled embedding
#: is computed in one, so no prompt may be longer. The budget leaves room for
#: the special tokens llama-server adds.
UBATCH = 2048
TOKEN_BUDGET = UBATCH - 48

#: Skip tokenization below this threshold because 880 characters at 2.11 tokens each plus prompt
#: overhead fit the budget.
SAFE_TEXT_CHARS = 880

#: Each merged token covers 32 by 32 pixels. Cap images at 256 tokens because larger batches can
#: exceed the server's 4 GiB limit.
MAX_SEND_PIXELS = 256 * 32 * 32
#: A file claiming more pixels than this is refused before decoding: a
#: decompression bomb is a few KB that inflates to gigabytes.
MAX_DECODE_PIXELS = 64_000_000

#: Bound the entire query because tokenization and embedding timeouts can accumulate. Fall back
#: to lexical search when time runs out.
QUERY_TIMEOUT_SECONDS = 10.0
#: Cache the model check briefly to save a round trip while bounding exposure to model swaps.
SERVED_MODEL_TTL_SECONDS = 60.0

#: llama.cpp's default multimodal marker, for a server whose /props names none.
_DEFAULT_MARKER = "<__media__>"


class TextVector(NamedTuple):
    """A text's vector, and whether the text was cut to fit the server's
    micro-batch first, so the vector stands for its head only."""

    vector: list[float]
    truncated: bool


class EmbedderUnavailableError(RuntimeError):
    """The embedder did not answer usefully; nothing is known about the input."""


class EmbedderRejectedError(RuntimeError):
    """This input cannot be embedded: refused by the server, or undecodable."""


class EmbedInputRejectedError(EmbedderRejectedError):
    """The input's own bytes cannot be decoded for embedding, before any embedder call."""


def fingerprint(model_id: str) -> str:
    """What `memory_node.embedding_model` records: the configured model id
    (`<gguf file name>@<sha256 prefix>`) plus the formatter's version. A
    vector whose fingerprint is not the current one is another model's."""
    return f"{model_id}+fmt{FORMAT_VERSION}"


def model_file(model_id: str) -> str:
    """The GGUF file name a configured model id names (before the `@`)."""
    return model_id.partition("@")[0]


def _normalised(raw: Any) -> list[float]:
    """One pooled row as `DIMENSIONS` unit-length floats, or unavailable."""
    vec = raw
    if isinstance(vec, list) and vec and isinstance(vec[0], list):
        if len(vec) != 1:
            raise EmbedderUnavailableError(f"{len(vec)} pooled rows, not one")
        vec = vec[0]
    if not isinstance(vec, list) or len(vec) != DIMENSIONS:
        width = len(vec) if isinstance(vec, list) else type(vec).__name__
        raise EmbedderUnavailableError(f"a vector of {width}, not {DIMENSIONS}")
    try:
        floats = [float(x) for x in vec]
    except (TypeError, ValueError) as exc:
        raise EmbedderUnavailableError("a vector that is not numbers") from exc
    norm = math.sqrt(math.fsum(x * x for x in floats))
    if not math.isfinite(norm) or norm == 0.0:
        raise EmbedderUnavailableError("a vector with no direction")
    return [x / norm for x in floats]


#: Pillow's own words for bytes that end early or contradict their format.
_PILLOW_FAULTS = ("truncated", "broken", "corrupt")


def _pillow_input_fault(exc: Exception) -> bool:
    """Whether Pillow named a fault in the bytes; an unidentified format may be this host's."""
    return isinstance(exc, (OSError, SyntaxError)) and any(
        fault in str(exc).lower() for fault in _PILLOW_FAULTS)


def _as_sendable(data: bytes) -> bytes:
    """`data` decoded and re-encoded as the PNG of its first frame, at most `MAX_SEND_PIXELS`."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            if width * height > MAX_DECODE_PIXELS:
                raise EmbedInputRejectedError(f"image of {width}x{height} pixels refused")
            img.seek(0)
            frame = img.convert("RGBA" if "A" in img.getbands() else "RGB")
        if width * height > MAX_SEND_PIXELS:
            scale = math.sqrt(MAX_SEND_PIXELS / (width * height))
            frame = frame.resize(
                (max(1, int(width * scale)), max(1, int(height * scale))),
                Image.Resampling.BICUBIC,
            )
        out = io.BytesIO()
        frame.save(out, format="PNG")
        return out.getvalue()
    except EmbedderRejectedError:
        raise
    except Exception as exc:  # an escape would wedge the worker on this row
        kind = EmbedInputRejectedError if _pillow_input_fault(exc) else EmbedderRejectedError
        raise kind(f"undecodable image ({type(exc).__name__})") from exc


class LlamaEmbedder:
    """Request one vector at a time. Verify the configured query model before embedding because
    vectors from different models cannot be compared.
    """

    def __init__(
        self, base_url: str, *, timeout_seconds: float = 120.0,
        query_model_file: str | None = None,
        query_timeout_seconds: float = QUERY_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        spending: ModelSpending | None = None, model: str = "",
    ) -> None:
        self._base = base_url.rstrip("/")
        # `model` is the configured id, by which a spending limit finds the price.
        self._spending, self._model = spending, model
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._marker: str | None = None
        self._query_model_file = query_model_file
        self._query_timeout = query_timeout_seconds
        self._clock = clock
        self._served_ok_at: float | None = None

    async def served_model(self) -> str:
        """The file name of the model the server loaded (/props
        `model_path`), so the worker can refuse to stamp vectors with a
        fingerprint the server is not serving."""
        props = await self._call("GET", "/props", None)
        path = props.get("model_path") if isinstance(props, dict) else None
        if not path:
            raise EmbedderUnavailableError("the server names no model")
        return PurePosixPath(str(path)).name

    async def embed_query(self, text: str) -> list[float]:
        """The question's vector, within one `query_timeout_seconds`
        deadline for every call it makes, or unavailable."""
        try:
            return await asyncio.wait_for(self._query(text), self._query_timeout)
        except TimeoutError as exc:
            raise EmbedderUnavailableError("the query timed out") from exc

    async def _query(self, text: str) -> list[float]:
        if self._query_model_file is not None:
            now = self._clock()
            fresh = (
                self._served_ok_at is not None
                and now - self._served_ok_at < SERVED_MODEL_TTL_SECONDS
            )
            if not fresh:
                self._served_ok_at = None
                served = await self.served_model()
                if served != self._query_model_file:
                    raise EmbedderUnavailableError("the server serves another model")
                self._served_ok_at = now
        return (await self._embed_text(text, "query")).vector

    async def embed_document(self, text: str) -> TextVector:
        """`text`'s vector, and whether only its head fitted (`truncated`):
        the worker counts that, which is the signal for chunking."""
        return await self._embed_text(text, "document")

    async def embed_image(self, data: bytes) -> list[float]:
        sendable = await asyncio.to_thread(_as_sendable, data)
        payload = [base64.b64encode(sendable).decode()]
        marker = await self._media_marker()
        try:
            return await self._embed({"prompt_string": image_prompt(marker),
                                      "multimodal_data": payload})
        except (EmbedderRejectedError, EmbedderUnavailableError):
            # A restarted server may know another marker: read it again, and
            # retry once if it did change.
            self._marker = None
            fresh = await self._media_marker()
            if fresh == marker:
                raise
        return await self._embed({"prompt_string": image_prompt(fresh),
                                  "multimodal_data": payload})

    async def _embed_text(self, text: str, role: str) -> TextVector:
        prompt, truncated = await self._fitted(text, role)
        return TextVector(await self._embed({"prompt_string": prompt}), truncated)

    async def _fitted(self, text: str, role: str) -> tuple[str, bool]:
        """Shorten prompts by the server's own token count and report clipping."""
        if len(text) <= SAFE_TEXT_CHARS:
            return text_prompt(text, role), False
        whole = len(text)
        for _ in range(4):
            prompt = text_prompt(text, role)
            resp = await self._call("POST", "/tokenize", {
                "content": prompt, "add_special": True, "parse_special": True,
            })
            tokens = resp.get("tokens") if isinstance(resp, dict) else None
            if not isinstance(tokens, list):
                raise EmbedderUnavailableError("a /tokenize answer with no tokens")
            if len(tokens) <= TOKEN_BUDGET:
                return prompt, len(text) < whole
            text = text[:max(SAFE_TEXT_CHARS, int(len(text) * TOKEN_BUDGET / len(tokens) * 0.95))]
            if len(text) <= SAFE_TEXT_CHARS:
                break
        return text_prompt(text[:SAFE_TEXT_CHARS], role), True

    async def _media_marker(self) -> str:
        """Refresh after failed image calls because unpinned servers pick a marker per start."""
        if self._marker is None:
            props = await self._call("GET", "/props", None)
            named = props.get("media_marker") if isinstance(props, dict) else None
            self._marker = str(named) if named else _DEFAULT_MARKER
        return self._marker

    async def _embed(self, content: dict[str, Any]) -> list[float]:
        if self._spending is not None:
            try:
                # This server reports no usage, so a priced call stays at its largest cost.
                await self._spending.admit(model=self._model, output_ceiling=0,
                                           input_bytes=len(json.dumps(content).encode()))
            except SpendingRefusedError as exc:
                raise EmbedderUnavailableError(str(exc)) from exc
        resp = await self._call("POST", "/embedding", {"content": content})
        row = resp[0] if isinstance(resp, list) and resp else resp
        if not isinstance(row, dict) or "embedding" not in row:
            raise EmbedderUnavailableError("an answer with no embedding")
        return _normalised(row["embedding"])

    async def _healthy(self) -> bool:
        try:
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session,
                session.get(self._base + "/health") as resp,
            ):
                return resp.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False

    async def _call(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        status: int | None = None
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.request(method, self._base + path, json=body) as resp,
            ):
                status = resp.status
                if status == 200:
                    return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            # ValueError: an answer that is not JSON.
            raise EmbedderUnavailableError(type(exc).__name__) from exc
        if 400 <= status < 500:
            raise EmbedderRejectedError(f"HTTP {status}")
        # A 5xx from a server that is still healthy is about this input.
        if status >= 500 and await self._healthy():
            raise EmbedderRejectedError(f"HTTP {status}")
        raise EmbedderUnavailableError(f"HTTP {status}")

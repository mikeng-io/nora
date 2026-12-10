"""Turn held visual media bytes into one vector in the memory-index space."""

from __future__ import annotations

import math

from nora.infra.embedder import EmbedderRejectedError, EmbedInputRejectedError, LlamaEmbedder
from nora.infra.vision.preprocess import FrameExtractionError, extract_frame, probe_duration

# Start, middle and end sample a clip without duration-proportional queue cost;
# mean-pooling keeps it one point in the 2048-dimensional space.
_FRAME_POSITIONS = (0.15, 0.5, 0.85)


def _top_level(media_type: str) -> str:
    return media_type.split("/", 1)[0].strip().lower()


def _subtype(media_type: str) -> str:
    parts = media_type.split("/", 1)
    return parts[1].split(";", 1)[0].strip().lower() if len(parts) == 2 else ""


def _mean(vectors: list[list[float]]) -> list[float]:
    width = len(vectors[0])
    pooled = [sum(vector[index] for vector in vectors) / len(vectors) for index in range(width)]
    norm = math.sqrt(sum(value * value for value in pooled))
    if not norm:
        raise EmbedderRejectedError("the sampled media vector is empty")
    return [value / norm for value in pooled]


async def embed_media_bytes(
    embedder: LlamaEmbedder, data: bytes, media_type: str,
) -> list[float]:
    """Embed the bytes; motion media use pooled frames rather than only the first."""
    if not data:
        raise EmbedInputRejectedError("empty media bytes")
    top = _top_level(media_type)
    if top == "image" and _subtype(media_type) != "gif":
        return await embedder.embed_image(data, media_type)
    if top not in ("image", "video"):
        raise EmbedInputRejectedError("media item is not visual")
    duration = await probe_duration(data)
    positions = (0.0,) if duration is None else tuple(
        max(0.0, min(duration - 0.001, duration * position))
        for position in _FRAME_POSITIONS
    )
    frames: list[bytes] = []
    failures: list[FrameExtractionError] = []
    for position in dict.fromkeys(positions):
        try:
            frame = await extract_frame(data, position)
        except FrameExtractionError as exc:
            failures.append(exc)
            continue
        if frame not in frames:
            frames.append(frame)
    if not frames:
        # Unusable only when every refusal named the input; any other stays counted.
        if all(failure.input_fault for failure in failures):
            raise EmbedInputRejectedError("no visual frame decoded")
        raise EmbedderRejectedError(f"no visual frame decoded ({failures[0]})")
    vectors = [await embedder.embed_image(frame, "image/png") for frame in frames]
    return vectors[0] if len(vectors) == 1 else _mean(vectors)

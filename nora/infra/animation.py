"""What a GIF's bytes hold, and the same animation as the silent looping video that some platforms
play in a GIF's place. Whatever cannot be read or made is said to be so, never passed on.
"""

from __future__ import annotations

import asyncio
import io
import logging
import tempfile
from pathlib import Path
from typing import Literal

from PIL import Image

from nora.infra.vision.preprocess import PREPROCESS_TIMEOUT_SECONDS, Runner, _run

log = logging.getLogger("nora.animation")

GIF, LOOP_VIDEO = "image/gif", "video/mp4"
GifKind = Literal["animated", "still", "broken"]

#: Frames per second of the video. A GIF times each frame in 10 ms steps and a player wants a steady
#: rate, so a frame is repeated for as long as it lasts.
_FPS = 30


def gif_kind(data: bytes) -> GifKind:
    """`animated` when at least two frames differ, `still` when a GIF shows one picture throughout,
    `broken` when any frame cannot be decoded. Blocking: every frame is decoded."""
    try:
        with Image.open(io.BytesIO(data), formats=["GIF"]) as picture:
            first = picture.convert("RGBA").tobytes()
            moves = False
            for index in range(1, getattr(picture, "n_frames", 1)):
                picture.seek(index)
                moves |= picture.convert("RGBA").tobytes() != first
    except Exception as exc:  # noqa: BLE001 — Pillow raises many kinds on hostile bytes
        log.warning("a GIF could not be decoded: %s", type(exc).__name__)
        return "broken"
    return "animated" if moves else "still"


def _loop_args(target: Path) -> list[str]:
    """H.264 in yuv420p with even sides and no sound; the same GIF gives the same bytes again."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-protocol_whitelist", "pipe", "-f", "gif", "-i", "pipe:0",
        "-vf", f"fps={_FPS},scale=ceil(iw/2)*2:ceil(ih/2)*2:flags=lanczos,setsar=1,format=yuv420p",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "1",
        "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
        "-movflags", "+faststart", "-f", "mp4", str(target),
    ]


async def loop_video(
    gif: bytes, *, run: Runner = _run, timeout_seconds: float = PREPROCESS_TIMEOUT_SECONDS,
) -> bytes | None:
    """The animation of `gif` as a silent MP4 to be played over and over, or None when it could not
    be made. An MP4 carries no loop of its own: whoever sends it marks it as an animation."""
    with tempfile.TemporaryDirectory(prefix="nora-loop-") as scratch:
        target = Path(scratch) / "loop.mp4"
        code, _, err = await run(_loop_args(target), timeout_seconds, gif)
        if code != 0 or not target.exists():
            log.warning("a GIF could not be made a video (rc %s): %s",
                        code, err[-300:].decode("utf-8", "replace"))
            return None
        return await asyncio.to_thread(target.read_bytes) or None

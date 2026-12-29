"""What a GIF's bytes hold, and the same animation as the silent looping video that some platforms
play in a GIF's place. Both are done in a process apart, within limits; whatever cannot be read or
made is said to be so, never passed on.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, cast, get_args

from nora.infra.killable import answer_of

log = logging.getLogger("nora.animation")

GIF, LOOP_VIDEO = "image/gif", "video/mp4"
#: `animated` when at least two frames differ, `still` when a GIF shows one picture throughout,
#: `too_large` when it is past a limit, `broken` when a frame cannot be decoded.
GifKind = Literal["animated", "still", "broken", "too_large"]

_SCRIPT = str(Path(__file__).with_name("gif_process.py"))


@dataclass(frozen=True)
class GifLimits:
    """What one GIF may be, and what looking at it or making it a video may take."""

    gif_bytes: int = 32 * 1024 * 1024
    #: Of the canvas, then of all frames together: 2048 x 2048, and 128 such frames.
    pixels: int = 2048 * 2048
    all_pixels: int = 128 * 2048 * 2048
    frames: int = 1000
    gif_seconds: float = 60.0
    video_bytes: int = 64 * 1024 * 1024
    #: Frames per second of the video. A GIF times each frame by itself and a player wants a steady
    #: rate, so a frame is repeated for as long as it lasts.
    fps: int = 30
    #: Of address space, of which ffmpeg claims about twice what it uses.
    # ponytail: per process; a few of the largest at once would need a place in a line.
    memory: int = 1024 * 1024 * 1024
    cpu_seconds: int = 30
    wall_seconds: float = 30.0


async def _asked(gif: bytes, limits: GifLimits, *, video: bool) -> bytes | None:
    """The answer of a process apart, None when it failed or ran out of something."""
    asked = json.dumps({"video": video, "limits": asdict(limits)})
    try:
        with tempfile.TemporaryDirectory(prefix="nora-gif-") as folder:
            async with asyncio.timeout(limits.wall_seconds):
                answer = await answer_of(_SCRIPT, asked, gif, folder)
    except (OSError, TimeoutError) as exc:
        log.warning("a GIF was not worked on to the end: %s (video=%s)", type(exc).__name__, video)
        return None
    if answer is None:
        log.warning("a GIF could not be worked on: too much of something, or no ffmpeg (video=%s)",
                    video)
    return answer


async def gif_kind(gif: bytes, *, limits: GifLimits | None = None) -> GifKind:
    """What `gif` is. One that could not be looked at to the end counts as broken."""
    limits = limits or GifLimits()
    if len(gif) > limits.gif_bytes:
        return "too_large"
    said = (await _asked(gif, limits, video=False) or b"").decode()
    return cast("GifKind", said) if said in get_args(GifKind) else "broken"


async def loop_video(gif: bytes, *, limits: GifLimits | None = None) -> bytes | None:
    """The animation of `gif` as a silent MP4 to be played over and over, or None when it could not
    be made. An MP4 carries no loop of its own: whoever sends it marks it as an animation."""
    limits = limits or GifLimits()
    return None if len(gif) > limits.gif_bytes else await _asked(gif, limits, video=True)

"""Has each small copy made in a process that is killed at the limit, with whatever it started."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from nora.media.domain.small_copies import (
    LONG_SIDE,
    MAKE_SECONDS,
    MOST_MEMORY,
    MOST_PICTURE_BYTES,
    MOST_PIXELS,
    MOST_VIDEO_BYTES,
    CannotBeMadeError,
    MadeCopy,
    MakingFailedError,
)

_SCRIPT = str(Path(__file__).with_name("small_copy_process.py"))


class SmallCopyProcess:
    """Satisfies `SmallCopyMaker`, one process for each original."""

    def __init__(self, *, memory: int = MOST_MEMORY) -> None:
        self._memory = memory

    async def make(self, data: bytes, *, video: bool) -> MadeCopy:
        if len(data) > (MOST_VIDEO_BYTES if video else MOST_PICTURE_BYTES):
            raise CannotBeMadeError
        asked = json.dumps({
            "video": video, "long_side": LONG_SIDE, "most_pixels": MOST_PIXELS,
            "memory": self._memory, "seconds": int(MAKE_SECONDS)})
        with tempfile.TemporaryDirectory(prefix="small-copy-") as folder:
            answer = await _answer_of(asked, data, folder)
        head, _, copy = answer.partition(b"\n")
        told = json.loads(head)
        if not copy:
            raise CannotBeMadeError(tuple(told["size"]) if told["size"] else None)
        (width, height), (upright_width, upright_height) = told["small"], told["size"]
        return MadeCopy(copy, width, height, upright_width, upright_height, told["seconds"])


async def _answer_of(asked: str, data: bytes, folder: str) -> bytes:
    # Isolated and with no setting of Nora's: what decodes a stranger's file holds no secret.
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", _SCRIPT, asked, cwd=folder,
        env={"PATH": os.environ.get("PATH", os.defpath)}, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True)
    try:
        answer, _ = await process.communicate(data)
    finally:
        # The whole group: a video's decoder is a process of its own.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        await asyncio.shield(process.wait())
    if process.returncode != 0 or not answer:
        raise MakingFailedError
    return answer

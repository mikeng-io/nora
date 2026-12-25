"""Has each small copy and each clean film made in a process that is killed at the limit, with
whatever it started."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from nora.media.adapters.clean_film import UncleanError, read_back, streamed_and_cut
from nora.media.domain.clean_film import MadeFilm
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
        told, copy = await _made(data, self._memory, video=video, film=False)
        if not copy:
            raise CannotBeMadeError(tuple(told["size"]) if told["size"] else None)
        (width, height), (upright_width, upright_height) = told["small"], told["size"]
        return MadeCopy(copy, width, height, upright_width, upright_height, told["seconds"])


class CleanFilmProcess:
    """Satisfies `SmallCopyMaker` for clean films. What the process wrote is read back here."""

    def __init__(self, *, memory: int = MOST_MEMORY) -> None:
        self._memory = memory

    async def make(self, data: bytes, *, video: bool) -> MadeFilm:
        if not video:
            raise CannotBeMadeError
        try:
            if streamed_and_cut(data):
                raise CannotBeMadeError
            _, film = await _made(data, self._memory, video=True, film=True)
            # Every unit of a long film is looked at, while others are answered.
            return MadeFilm(film, await asyncio.to_thread(read_back, film))
        except UncleanError as exc:
            raise CannotBeMadeError from exc


async def _made(
    data: bytes, memory: int, *, video: bool, film: bool,
) -> tuple[dict[str, Any], bytes]:
    """What the process told of the copy, and the copy, empty when there can be none."""
    if len(data) > (MOST_VIDEO_BYTES if video else MOST_PICTURE_BYTES):
        raise CannotBeMadeError
    asked = json.dumps({
        "video": video, "film": film, "long_side": LONG_SIDE, "most_pixels": MOST_PIXELS,
        "memory": memory, "seconds": int(MAKE_SECONDS), "most_bytes": MOST_VIDEO_BYTES})
    with tempfile.TemporaryDirectory(prefix="small-copy-") as folder:
        answer = await _answer_of(asked, data, folder)
    head, _, copy = answer.partition(b"\n")
    return json.loads(head), copy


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

"""Has one script answer in a process that is killed with whatever it started. A thread that decodes
a stranger's file cannot be stopped; this can, by a time limit or by who waits going away."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys


async def answer_of(script: str, asked: str, data: bytes, folder: str) -> bytes | None:
    """What `script` wrote, given `asked` as its argument and `data` on its stdin, in `folder`; None
    when it failed or wrote nothing."""
    # Isolated and with no setting of Nora's: what decodes a stranger's file holds no secret.
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", script, asked, cwd=folder,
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
    return answer if process.returncode == 0 and answer else None

"""Run `learn()` in a process of its own, so its CPU work never holds the event loop.

The faces go in and the learning comes out through pipes: nothing is written to disk, and a
failure says only that it failed."""

from __future__ import annotations

import asyncio
import contextlib
import os
import pickle
import sys
from collections.abc import Collection, Sequence

from nora.media.domain.faces import Confirmation, Face, Learning, MatcherSettings, Refusal


class LearningFailedError(RuntimeError):
    """The learning process did not finish with an answer."""


class LearnApart:
    def __init__(self, *, timeout_seconds: float) -> None:
        self._timeout = timeout_seconds

    async def __call__(
        self, faces: Sequence[Face], settings: MatcherSettings, *,
        confirmed: Collection[Confirmation], refused: Collection[Refusal],
        withheld: Collection[str],
    ) -> Learning:
        work = pickle.dumps((
            tuple(faces), settings, tuple(confirmed), tuple(refused), tuple(withheld)))
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", __name__, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(self._timeout):
                answer, _ = await process.communicate(work)
        except TimeoutError as exc:
            raise LearningFailedError("learning ran out of time") from exc
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        if process.returncode != 0:
            raise LearningFailedError("learning stopped without an answer")
        learned = pickle.loads(answer)  # noqa: S301 - written by this module's own process
        if not isinstance(learned, Learning):
            raise LearningFailedError("learning gave no answer")
        return learned


def main() -> None:
    from nora.media.domain.face_learning import learn

    with contextlib.suppress(OSError):
        os.nice(10)
    faces, settings, confirmed, refused, withheld = pickle.load(  # noqa: S301 - our own parent
        sys.stdin.buffer)
    learned = learn(faces, settings, confirmed=confirmed, refused=refused, withheld=withheld)
    sys.stdout.buffer.write(pickle.dumps(learned))


if __name__ == "__main__":
    main()

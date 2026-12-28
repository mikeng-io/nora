"""Nora as a process of her own that a test kills: `python nora_until_killed.py CONFIG MARK`.
She answers, and stops with `MARK` written once a turn's line is sent and its end is not."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from nora.app.bridge_queue import WorkRunner
from tests.integration.door_beside_nora_world import Beside, Signal


async def main(config: Path, mark: Path) -> None:
    finish = WorkRunner._finish

    async def _finish(
        self: WorkRunner, work: Any, state: str, *rest: Any, **more: Any,
    ) -> bool:
        if (work.kind, state) == ("turn", "done"):
            mark.touch()  # noqa: ASYNC240 — she only waits for the kill after it
            await asyncio.Event().wait()
        return await finish(self, work, state, *rest, **more)

    WorkRunner._finish = _finish  # type: ignore[method-assign]
    async with Beside(config, Signal(), "").nora():
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))

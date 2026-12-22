"""Unit tests: the public door's share of what a running Nora holds, over a fake part of hers."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import pytest

from nora.app.door_share import Share, Unavailable


class _Bindings:
    """A part of hers with a block, as her bindings' `mutation`, and a read."""

    @contextlib.asynccontextmanager
    async def mutation(self) -> AsyncIterator[None]:
        yield

    async def person(self, person_id: str) -> str:
        return person_id


async def test_a_call_made_inside_a_gated_block_runs_on_the_blocks_permit() -> None:
    bindings = Share(permits=1, wait_seconds=0.2).gated(_Bindings())
    async with asyncio.timeout(1), bindings.mutation():
        # The only permit is the block's: a read inside it never waits for a second.
        assert await bindings.person("generated-person") == "generated-person"


async def test_a_call_that_gets_no_permit_in_time_is_unavailable() -> None:
    bindings = Share(permits=1, wait_seconds=0.05).gated(_Bindings())
    entered, release = asyncio.Event(), asyncio.Event()

    async def _holding() -> None:
        async with bindings.mutation():
            entered.set()
            await release.wait()

    holder = asyncio.create_task(_holding())
    await entered.wait()
    with pytest.raises(Unavailable):
        await bindings.person("generated-person")
    release.set()
    await holder

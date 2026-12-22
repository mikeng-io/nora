"""Unit tests: the public door's share of what a running Nora holds, over a fake part of hers."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest

from nora.app.door_share import BoundedLines, Share, Unavailable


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


class _Lines:
    """Portal lines over her record store: a read of one."""

    async def find(self, owners: frozenset[str], operation_id: str) -> None:
        return None


async def _while_held(share: Share, call: Callable[[], Awaitable[object]]) -> None:
    """Run `call` while another task holds the share's only permit."""
    entered, release = asyncio.Event(), asyncio.Event()

    async def _holding() -> None:
        async with share.held():
            entered.set()
            await release.wait()

    holder = asyncio.create_task(_holding())
    await entered.wait()
    try:
        await call()
    finally:
        release.set()
        await holder


async def test_a_call_that_gets_no_permit_in_time_is_unavailable() -> None:
    share = Share(permits=1, wait_seconds=0.05)
    bindings = share.gated(_Bindings())
    with pytest.raises(Unavailable):
        await _while_held(share, lambda: bindings.person("generated-person"))


async def test_a_portal_line_read_through_her_record_store_holds_a_permit() -> None:
    share = Share(permits=1, wait_seconds=0.05)
    lines = BoundedLines(_Lines(), share=share, wait_seconds=0.05)
    with pytest.raises(Unavailable):
        await _while_held(share, lambda: lines.find(frozenset(), "generated-operation"))

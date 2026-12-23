"""The work runner's lanes on real Postgres, in the shape bridge mode gives it: turns of a bridged
platform and of portal rooms wait in one table, and neither may hold up the other. The model is
held by an event, never by a time. Generated placeholders."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.bridge_obligations import turn_payload
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision
from nora.infra.sql.schema import BRIDGE_WORK
from tests.integration.portal_world import (
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    owe,
    process,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000


@pytest.fixture
async def world(clean_pg_url: str, tmp_path: Any, monkeypatch: Any) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    try:
        yield built
    finally:
        await built.engine.dispose()


class _PortalHeld(Echo):
    """Answers every turn, a portal turn only once it is let go."""

    def __init__(self) -> None:
        super().__init__()
        self.let_go = asyncio.Event()

    async def invoke(self, *, ctx: Any, **kwargs: Any) -> Any:
        if ctx.message.platform == PORTAL:
            self.entered.set()
            await self.let_go.wait()
        return await super().invoke(ctx=ctx, **kwargs)


async def _owe_on_signal(world: World, text: str) -> None:
    """A tag in the group and its turn, as the bridge's ingest leaves them."""
    message = NormalizedMessage("signal", GROUP, "group", PERSON, None, MS, text, {},
                                message_id=uuid.uuid4().hex, admitted_unit=UNIT)

    async def turn(conn: Any, row_id: int) -> None:
        await world.bridge.enqueue_work(
            conn, event_id=None, kind="turn", ordinal=1, platform="signal", account_key="generated",
            conversation_id=GROUP, payload=turn_payload(
                tag_id=uuid.uuid4().hex[:12], message=message, row_id=row_id, occasion="tag",
                decision=EngageDecision(engage=True, reason="tag")))

    await world.record_store().append(message=message, person_id=PERSON, tx_hook=turn)


async def _states(world: World, platform: str) -> list[str]:
    async with world.engine.connect() as conn:
        return list((await conn.execute(sa.select(BRIDGE_WORK.c.state).where(
            BRIDGE_WORK.c.platform == platform).order_by(BRIDGE_WORK.c.id))).scalars())


async def _until_done(world: World, platform: str) -> None:
    async with asyncio.timeout(60):  # only ends a test whose turns never do
        while set(await _states(world, platform)) != {"done"}:  # noqa: ASYNC110 — in Postgres
            await asyncio.sleep(0.05)


async def test_portal_turns_waiting_or_held_never_hold_up_a_turn_of_another_platform(
    world: World,
) -> None:
    model = _PortalHeld()
    nora = process(world, model)
    nora.runner._live_platforms = lambda: frozenset({PORTAL, "signal"})
    for n in range(10):  # two people's messages, every one older than the tag
        for person in (PERSON, OTHER):
            await owe(world, f"Fixture {person} {n}", person=person, at_ms=MS + n)
    await _owe_on_signal(world, "nora Fixture tag")
    running = asyncio.ensure_future(nora.runner.run())
    try:
        async with asyncio.timeout(60):
            await model.entered.wait()
        await _until_done(world, "signal")
        # One portal turn at a time; the rest are kept, none dropped or refused.
        assert sorted(await _states(world, PORTAL)) == ["pending"] * 19 + ["running"]
        model.let_go.set()
        await _until_done(world, PORTAL)
    finally:
        model.let_go.set()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await nora.close()


async def test_the_portals_worker_answers_each_person_in_the_order_they_wrote(
    world: World,
) -> None:
    model = Echo()
    nora = process(world, model)
    for n in range(4):
        for person in (PERSON, OTHER):
            await owe(world, f"Fixture {person} {n}", person=person, at_ms=MS + n)
    running = asyncio.ensure_future(nora.runner.run())
    try:
        await _until_done(world, PORTAL)
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        await nora.close()
    said = [shown["prompt"].rsplit("Fixture fixture-", 1)[1] for shown in model.shown]
    asked = {person: [0, 1, 2, 3] for person in (PERSON, OTHER)}
    got = {p: [int(text.split()[1]) for text in said
               if text.startswith(p.removeprefix("fixture-") + " ")] for p in asked}
    assert got == asked

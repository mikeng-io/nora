"""Who may speak is asked again before a reply leaves, on the real queue, pipeline and deliverer
over managed grants. The model is held by an event while the grant changes. Generated
placeholders."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.resource_registry import room_address, unit_address
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.portal_world import (
    GROUP,
    PERSON,
    UNIT,
    Echo,
    Process,
    World,
    build_world,
    due,
    owe,
    owe_on_signal,
    portal_lines,
    process,
    turn_row,
)

pytestmark = pytest.mark.integration

MS = 1_760_000_000_000
SPEAK = Statement(
    Identity(PERSON), Action.SPEAK, room_address("signal", GROUP), Effect.ALLOW, authored())
DIRECT = Statement(
    Identity(PERSON), Action.DIRECT, unit_address(UNIT), Effect.ALLOW, authored())
#: Each room, and the statement that lets the person be answered there.
ROOMS = pytest.mark.parametrize("room", ["group", "direct"])


class _CountedGrants(FakeGrantStore):
    """Counts the questions put to the permission service."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        self.asked += len(questions)
        return await super().ask(questions, registry)


@dataclass
class Managed:
    services: ManagedServices
    grants: _CountedGrants
    bindings: FakeBindingStore
    statements: FakeStatementRecord

    async def end(self, how: str, room: str) -> None:
        """End the person's right to be answered in the room."""
        held = SPEAK if room == "group" else DIRECT
        if how == "suspended":
            await self.bindings.set_lifecycle(
                person_id=PERSON, lifecycle=PersonLifecycle.SUSPENDED)
            return
        await self.statements.change(release=(held,), operation_id="generated-end")
        await self.services.authority.publish()


async def _managed() -> Managed:
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), _CountedGrants()
    services = ManagedServices(
        bindings, statements, grants,
        FakeTopologySource(rooms={f"signal/{GROUP}": (UNIT, False)}, units={UNIT: "generated-ws"},
                           workspaces={"generated-ws"}, primary_unit=UNIT),
        FakeIdentityRegistry(), FakeLinkRequests())
    await bindings.register(
        person=ManagedPerson(PERSON, PersonLifecycle.ACTIVE, display_name="Fixture person"),
        account=ManagedAccount("generated-account", PERSON, "signal",
                               frozenset({Identifier("signal", "uuid", PERSON)}),
                               AccountState.BOUND))
    await statements.change(add=(SPEAK, DIRECT), operation_id="generated-seed")
    await services.authority.publish()
    return Managed(services, grants, bindings, statements)


@pytest.fixture
async def world(clean_pg_url: str, tmp_path: Any, monkeypatch: Any) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    try:
        yield built
    finally:
        await built.engine.dispose()


async def _owed(world: World, managed: Managed, model: Echo, room: str) -> tuple[Process, int]:
    nora = process(world, model, access=managed.services.access)
    nora.runner._live_platforms = lambda: frozenset({"signal", "portal"})
    owing = owe_on_signal if room == "group" else owe
    return nora, await owing(world, "Fixture question", at_ms=MS)


async def _left(world: World, nora: Process, room: str) -> list[str]:
    """Everything of hers that reached the room."""
    if room == "group":
        return [text for _, text in nora.sink.sent]
    return [line["body"] for line in await portal_lines(world) if line["is_nora"]]


async def _while_she_works(nora: Process, model: Echo, change: Any) -> None:
    """Run the turn, and make `change` between its start and its reply."""
    model.hold = asyncio.Event()
    running = asyncio.ensure_future(nora.run_next())
    async with asyncio.timeout(30):
        await model.entered.wait()
        await change()
        model.hold.set()
        await running


@ROOMS
@pytest.mark.parametrize("how", ["grant ended", "suspended"])
async def test_a_person_whose_right_ends_while_she_works_gets_no_reply(world, room, how):
    managed, model = await _managed(), Echo(texts=("Fixture answer", "Fixture second answer"))
    nora, work = await _owed(world, managed, model, room)

    await _while_she_works(nora, model, lambda: managed.end(how, room))

    assert model.invocations == 1
    assert await _left(world, nora, room) == []
    assert (await turn_row(world, work))["state"] == "done"  # ended, never tried again
    assert nora.metrics.get("nora_denied_senders_total") == 1
    await nora.close()


@ROOMS
async def test_a_reply_waits_out_an_access_outage_and_is_then_sent_once(world, room):
    managed, model = await _managed(), Echo()
    nora, work = await _owed(world, managed, model, room)

    async def outage() -> None:
        managed.grants.down = True

    await _while_she_works(nora, model, outage)
    assert await _left(world, nora, room) == []

    for _ in range(6):  # more looks than a failing turn has attempts
        row = await turn_row(world, work)
        assert (row["state"], row["attempts"]) == ("pending", 0)
        await due(world, work)
        await nora.run_next()
    assert model.invocations == 1  # waiting pays for no model call
    assert await _left(world, nora, room) == []

    managed.grants.down = False
    await due(world, work)
    await nora.run_next()
    assert await _left(world, nora, room) == ["reply-to-Fixture question"]
    assert (await turn_row(world, work))["state"] == "done"
    assert await nora.run_next() is None
    await nora.close()


async def test_a_turn_that_waited_ends_when_the_right_is_gone_by_then(world):
    managed, model = await _managed(), Echo()
    nora, work = await _owed(world, managed, model, "group")

    async def outage() -> None:
        managed.grants.down = True

    await _while_she_works(nora, model, outage)
    managed.grants.down = False
    await managed.end("grant ended", "group")
    await due(world, work)
    await nora.run_next()

    row = await turn_row(world, work)
    assert row["state"] == "intentional_skip"
    assert row["result"]["admission"] == "sender_not_allowed"
    assert (model.invocations, nora.sink.sent) == (1, [])
    await nora.close()


@ROOMS
async def test_a_reply_to_someone_still_allowed_costs_one_question(world, room):
    managed, model = await _managed(), Echo()
    nora, _ = await _owed(world, managed, model, room)
    before = 0

    async def count_from_here() -> None:
        nonlocal before
        before = managed.grants.asked

    await _while_she_works(nora, model, count_from_here)

    assert await _left(world, nora, room) == ["reply-to-Fixture question"]
    assert managed.grants.asked - before == 1
    await nora.close()

"""A change stream over the real Keto store and the real `AuthorityService`, on an injected clock:
another identity's grant write held in flight across the open and a fixed check neither refuses
the stream nor closes it, and its frames equal those of a run with no write.
"""

from __future__ import annotations

import asyncio
import functools
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest

from nora.documents import DocumentChangeAudience
from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.documents import WRITTEN_COLLECTIONS, document_change
from nora.domain.managed import OutcomeStatus, room_scope_id
from nora.infra.ory import KetoClient
from nora.people import AuthorityService, named_viewable_rooms
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub
from tests.fakes import ManualClock, settle
from tests.integration.managed_ory import keto_module as keto_module
from tests.unit.test_live_change_streams import ROOM_A, ROOM_B, TIMINGS, _addr, _person

pytestmark = pytest.mark.integration

ALICE = Caller(kind=CallerKind.PERSON, person_id="alice", session_id="sess-alice")


def _allow(person: str, room: tuple[str, str]) -> Statement:
    return Statement(Identity(person), Action.VIEW, _addr(room), Effect.ALLOW, authored())


@dataclass
class _Run:
    frames: list[tuple[float, bytes]] = field(default_factory=list)
    closed_at: list[float] = field(default_factory=list)


class _Answered:
    """The documents audience, telling the test when each real Keto answer is in."""

    def __init__(self, inner: DocumentChangeAudience) -> None:
        self.inner = inner
        self.answered = asyncio.Event()

    async def reach(self, person_id: str) -> Any:
        try:
            return await self.inner.reach(person_id)
        finally:
            self.answered.set()


async def _run(urls: tuple[str, str], *, hold: bool) -> _Run:
    """Alice's stream over its life; with `hold`, bob's write is in flight until the first check."""
    patching, released = asyncio.Event(), asyncio.Event()

    class _Holding(KetoClient):
        async def patch_tuples(self, *, inserts=(), deletes=()):
            if hold and not released.is_set():
                patching.set()
                await released.wait()
            return await super().patch_tuples(inserts=inserts, deletes=deletes)

    clock, run = ManualClock(), _Run()
    topology = FakeTopologySource(
        rooms={room_scope_id(*room): ("family", False) for room in (ROOM_A, ROOM_B)},
        units={"family": "home"}, workspaces={"home"},
    )
    bindings, statements = FakeBindingStore(), FakeStatementRecord()
    for person in ("alice", "bob"):
        await _person(bindings, person)
    async with aiohttp.ClientSession() as session:
        grants = KetoGrantStore(_Holding(session=session, read_url=urls[0], write_url=urls[1]))
        authority = AuthorityService(bindings, statements, grants, topology)
        seeded = (_allow("alice", ROOM_A), _allow("bob", ROOM_B))
        assert (await statements.change(add=seeded, operation_id="seed")
                ).status is OutcomeStatus.COMPLETE
        released.set()  # the seed itself is not held
        assert (await authority.publish()).status is OutcomeStatus.COMPLETE
        released.clear()
        audience = _Answered(DocumentChangeAudience(functools.partial(
            named_viewable_rooms, topology=topology, authority=authority)))
        hub = ChangeHub({ContractName.DOCUMENTS: audience}, TIMINGS, clock)
        hub.listening(True)
        writing = None
        if hold:  # bob leaves room B; the patch waits in flight
            assert (await statements.change(release=seeded[1:], operation_id="bob-leaves")
                    ).status is OutcomeStatus.COMPLETE
            writing = asyncio.create_task(authority.publish())
            await patching.wait()

        async def answered_at(at: float) -> None:
            audience.answered.clear()
            await clock.advance_to(at)
            await asyncio.wait_for(audience.answered.wait(), 10)
            await settle()

        stream = await hub.open(ALICE, lambda: ALICE)
        assert stream is not None  # the open is answered while bob's write is in flight

        async def write(frame: bytes) -> None:
            run.frames.append((clock.time(), frame))

        task = asyncio.get_running_loop().create_task(stream.run(write))
        task.add_done_callback(lambda _t: run.closed_at.append(clock.time()))
        await settle()
        await answered_at(TIMINGS.check)  # the first fixed check, the write still in flight
        assert not task.done()
        if writing is not None:
            released.set()
            assert (await writing).status is OutcomeStatus.COMPLETE
        await clock.advance_to(40.0)
        hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
        await answered_at(41.0)  # its decision
        await answered_at(2 * TIMINGS.check)
        await answered_at(3 * TIMINGS.check)
        await clock.advance_to(TIMINGS.life + 1)
        await asyncio.wait_for(task, 10)
    return run


async def test_another_identitys_write_in_flight_neither_refuses_nor_closes_the_stream(
    keto_module: tuple[str, str],
) -> None:
    control = await _run(keto_module, hold=False)
    held = await _run(keto_module, hold=True)
    assert held.frames == control.frames
    assert held.closed_at == control.closed_at == [TIMINGS.life]
    assert any(frame.startswith(b"data: ") for _, frame in control.frames)  # the positive control

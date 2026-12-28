"""`graph` `messages` against real Postgres and Keto, managed identity: a person sees both sides
of their own direct chats across their accounts, and nothing of anyone else's, in every shape
the room-based read got wrong. Placeholders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import ReadOutcome
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.people.adapters.keto_grant_store import KetoGrantStore
from nora.people.app.managed_authority import AuthorityService
from nora.testing.managed import FakeIdentityRegistry, FakeTopologySource
from tests.infra.test_direct_transcript import T0, _Clock, say, walk
from tests.integration.managed_ory import keto_module as keto_module

pytestmark = pytest.mark.integration

ADA_UUID = "a0000000-0000-4000-8000-000000000001"
BEN_UUID = "b0000000-0000-4000-8000-000000000002"
DEV_UUID = "d0000000-0000-4000-8000-000000000004"
ADA_SIGNAL = ("signal", ADA_UUID)
ADA_WA = ("whatsapp", "85200000011@s.whatsapp.net")
BEN_SIGNAL = ("signal", BEN_UUID)
DEV_SIGNAL = ("signal", DEV_UUID)
NOBODYS = ("signal", "+85200000077")
UNIT = ResourceAddress(ResourceKind.UNIT, "u1")
ADA_ROOM = ResourceAddress(ResourceKind.GROUP_ROOM, f"signal/{ADA_UUID}")


class _LoseDirectOnSecondAsk(KetoGrantStore):
    """Releases Ada's `direct` in real Keto between the read and its release."""

    def __init__(self, client: KetoClient, statements: SqlStatementRecord) -> None:
        super().__init__(client)
        self._statements = statements
        self.authority: AuthorityService | None = None
        self.armed = False
        self.asks = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        if self.armed:
            self.asks += 1
            if self.asks == 2 and self.authority is not None:
                out = await self._statements.change(
                    release=(_direct("p1"),), operation_id=f"op-{uuid4().hex[:8]}")
                assert out.status is OutcomeStatus.COMPLETE
                assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE
        return await super().ask(questions, registry)


def _direct(person: str) -> Statement:
    return Statement(Identity(person), Action.DIRECT, UNIT, Effect.ALLOW, authored())


@dataclass
class _World:
    engine: Any
    bindings: SqlBindingStore
    grants: _LoseDirectOnSecondAsk
    access: IdentityAccess
    store: SqlRecordStore
    topology: FakeTopologySource

    def reads(self, access: Any = None) -> DirectTranscriptReads:
        return DirectTranscriptReads(
            access=access or self.access, primary_unit=lambda: "u1",
            rows=SqlTranscriptHistory(self.engine), screen=lambda _text: None, clock=_Clock(),
            read_timeout=60,
        )

    async def texts(self, viewer: str) -> list[str]:
        read = await self.reads().list_messages(viewer, room="accounts")
        assert read.outcome is ReadOutcome.OK and read.complete, read
        return [m.text for m in read.payload.items]


async def _register(bindings: SqlBindingStore, person: str, platform: str,
                    *identifiers: tuple[str, str]) -> None:
    out = await bindings.register(
        person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform=platform,
            identifiers=frozenset(Identifier(platform, k, v) for k, v in identifiers),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE


@pytest.fixture
async def world(clean_pg_url, keto_module) -> AsyncIterator[_World]:
    """Ada holds Signal and WhatsApp, Ben and Dev hold Signal; all may talk with Nora directly,
    and Ben is also granted the room keyed by Ada's Signal address."""
    engine = create_sql_engine(clean_pg_url)
    bindings, statements = SqlBindingStore(engine), SqlStatementRecord(engine)
    await _register(bindings, "p1", "signal", ("uuid", ADA_UUID), ("phone", "+85200000001"))
    await _register(bindings, "p1", "whatsapp", ("phone", "+85200000011"),
                    ("lid", "100000000011"))
    await _register(bindings, "p2", "signal", ("uuid", BEN_UUID))
    await _register(bindings, "p4", "signal", ("uuid", DEV_UUID))
    topology = FakeTopologySource(
        rooms={room_scope_id(*ADA_SIGNAL): ("u1", False)}, units={"u1"}, primary_unit="u1",
    )
    try:
        async with aiohttp.ClientSession() as http:
            read_url, write_url = keto_module
            grants = _LoseDirectOnSecondAsk(
                KetoClient(http, read_url=read_url, write_url=write_url), statements)
            authority = AuthorityService(bindings, statements, grants, topology)
            grants.authority = authority
            out = await statements.change(add=(
                _direct("p1"), _direct("p2"), _direct("p4"),
                Statement(Identity("p2"), Action.SPEAK, ADA_ROOM, Effect.ALLOW, authored()),
                Statement(Identity("p2"), Action.VIEW, ADA_ROOM, Effect.ALLOW, authored()),
            ), operation_id=f"seed-{uuid4().hex[:8]}")
            assert out.status is OutcomeStatus.COMPLETE
            assert (await authority.publish()).status is OutcomeStatus.COMPLETE
            access = IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                                    registry=FakeIdentityRegistry())
            store = SqlRecordStore(engine, direct_owner=access.direct_owner)
            yield _World(engine, bindings, grants, access, store, topology)
    finally:
        await engine.dispose()


async def _chat(world: _World) -> None:
    """Ada and Ben each talk with Nora, interleaved in time; Ada on both her accounts."""
    s = world.store
    await say(s, ADA_SIGNAL, person="p1", ts=T0 + 1_000, body="ada one")
    await say(s, BEN_SIGNAL, person="p2", ts=T0 + 1_500, body="ben one")
    await say(s, ADA_SIGNAL, person=None, ts=T0 + 2_000, body="nora to ada", nora=True)
    await say(s, BEN_SIGNAL, person=None, ts=T0 + 2_500, body="nora to ben", nora=True)
    await say(s, ADA_WA, person="p1", ts=T0 + 3_000, body="ada two")
    await say(s, ADA_WA, person=None, ts=T0 + 4_000, body="nora to ada again", nora=True)


ADA_SEES = ["nora to ada again", "ada two", "nora to ada", "ada one"]
BEN_SEES = ["nora to ben", "ben one"]


async def test_a_person_sees_both_sides_of_their_chats_across_two_accounts_in_one_order(world):
    await _chat(world)

    read = await world.reads().list_messages("p1", room="accounts")

    assert [(m.text, m.platform, m.said_by) for m in read.payload.items] == [
        ("nora to ada again", "whatsapp", "nora"), ("ada two", "whatsapp", "person"),
        ("nora to ada", "signal", "nora"), ("ada one", "signal", "person"),
    ]
    assert await world.texts("p2") == BEN_SEES


async def test_another_persons_lines_on_any_page_never_appear(world):
    await _chat(world)

    pages = await walk(world.reads(), "p1", limit=1)

    assert [text for page in pages for text in page] == ADA_SEES


async def test_a_room_id_that_resolves_to_nobody_shows_to_nobody(world):
    await _chat(world)
    await say(world.store, NOBODYS, person=None, ts=T0 + 5_000, body="to nobody", nora=True)
    await say(world.store, NOBODYS, person=None, ts=T0 + 5_500, body="from nobody",
              sender=NOBODYS[1])

    assert await world.texts("p1") == ADA_SEES and await world.texts("p2") == BEN_SEES


async def test_a_room_another_person_holds_grants_on_shows_only_to_its_holder(world):
    await _chat(world)

    assert await world.texts("p2") == BEN_SEES
    assert await world.texts("p1") == ADA_SEES


async def test_noras_line_whose_persons_line_was_deleted_stays_that_persons(world):
    await _chat(world)
    async with world.engine.begin() as conn:
        ben_line = (await conn.execute(sa.text(
            "SELECT id FROM messages WHERE body = 'ben one'"))).scalar_one()
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, ts) VALUES (:id, 's', :ts)"
        ), {"id": ben_line, "ts": T0 + 9_000})

    assert await world.texts("p1") == ADA_SEES
    assert await world.texts("p2") == ["nora to ben"]


async def test_an_unlinked_account_leaves_its_lines_with_their_owner_and_later_ones_with_nobody(
    world,
):
    await _chat(world)
    out = await world.bindings.revoke_binding(account=Identifier("signal", "uuid", ADA_UUID))
    assert out.status is OutcomeStatus.COMPLETE
    await say(world.store, ADA_SIGNAL, person=None, ts=T0 + 6_000, body="after the unlink",
              nora=True)

    assert await world.texts("p1") == ADA_SEES
    assert "after the unlink" not in await world.texts("p2")


async def test_two_merged_identities_the_survivor_sees_both(world):
    await _chat(world)
    await say(world.store, DEV_SIGNAL, person="p4", ts=T0 + 500, body="dev before the merge")

    out = await world.bindings.consolidate(survivor="p1", former="p4")

    assert out.status is OutcomeStatus.COMPLETE
    assert await world.texts("p1") == [*ADA_SEES, "dev before the merge"]


async def test_direct_lost_between_the_read_and_its_release_shows_nothing(world):
    await _chat(world)
    world.grants.armed = True

    read = await world.reads().list_messages("p1", room="accounts")

    assert world.grants.asks >= 2
    assert read.outcome is ReadOutcome.NOTHING_FOUND and read.payload is None
    assert (await world.reads().list_messages(
        "p1", room="accounts")).outcome is ReadOutcome.NOTHING_FOUND


async def test_direct_never_granted_shows_nothing(world):
    await _chat(world)

    read = await world.reads().list_messages("p9", room="accounts")

    assert read.outcome is ReadOutcome.NOTHING_FOUND and read.payload is None


async def test_keto_that_cannot_be_reached_is_unavailable(world):
    await _chat(world)
    async with aiohttp.ClientSession() as http:
        dead = KetoClient(http, read_url="http://127.0.0.1:9", write_url="http://127.0.0.1:9")
        access = IdentityAccess(
            bindings=world.bindings,
            authority=AuthorityService(world.bindings, SqlStatementRecord(world.engine),
                                       KetoGrantStore(dead), world.topology),
            topology=world.topology, registry=FakeIdentityRegistry(),
        )

        read = await world.reads(access).list_messages("p1", room="accounts")

    assert read.outcome is ReadOutcome.UNAVAILABLE and read.payload is None

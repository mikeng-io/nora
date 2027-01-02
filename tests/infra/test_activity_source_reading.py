"""What a round of the digital collector records of the source itself, and that nothing about one
person's account shows in what the status read then answers (docs/design/web/status.md)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app import source_health
from nora.app.activity import DigitalActivity
from nora.domain.activity import ActivitySource
from nora.domain.models import PersonRef
from nora.domain.source_health import STATUS_SCOPE
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.activity_schema import HEAD
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.builders import HONG_KONG
from tests.contract.test_steam_presence_contract import (
    _PLAYERS,
    ABSENT,
    PRIVATE,
    PUBLIC,
    _SteamAdapter,
)
from tests.infra.test_health_history import MINUTE
from tests.infra.test_recorded_health_door import HEALTH, Door, door  # noqa: F401

PATHS = (HEALTH, f"{HEALTH}/activity", f"{HEALTH}/activity/interruptions")


@dataclass
class Installation:
    """Who belongs to a unit, and the Steam accounts they linked."""

    members: str = "ab"
    linked: dict[str, str] = field(default_factory=lambda: {PUBLIC: "a"})

    async def round(
        self, engine: Any, source: ActivitySource, at_ms: int, *, managed: Any = None,
    ) -> None:
        room = Conversation("signal", frozenset({"room"}), frozenset(self.members),
                            primary_id="room", unit="north")
        policy = Policy((room,), _by_id={("signal", "room"): room})
        persons = Persons(
            {person: PersonRef(person, f"Member {person}") for person in "ab"},
            {**{("signal", person): person for person in "ab"},
             **{("steam", account): person for account, person in self.linked.items()}})
        access = IdentityAccess.for_files(persons, policy)
        registration = SqlItemRegistration(
            RegistrationScope(policy, persons, access=managed),
            RuntimeRevisions({}, policy, persons),
            clock=lambda: datetime.fromtimestamp(at_ms / 1000, UTC))
        graph = memory.wire.graph_query_engine(
            engine, access, LineagePolicy.from_policy(policy, access=access), zone=HONG_KONG)
        await DigitalActivity(
            SqlActivityStore(engine, registration), access, graph, (source,)).collect(source)


@pytest.fixture
async def steam() -> AsyncIterator[_SteamAdapter]:
    server = _SteamAdapter()
    await server.start()
    yield server
    await server.stop()


async def _answers(
    door: Door, steam: _SteamAdapter, base_ms: int, before: Installation, after: Installation,  # noqa: F811
    between: Any = lambda: None, person: str = "spaceadmin",
) -> list[tuple[int, str]]:
    """Every answer to `person` after ten minutes of rounds before a change and ten after it."""
    async with door.engine.begin() as conn:
        await conn.execute(sa.delete(SOURCE_HEALTH))
    for minute in range(0, 20, 2):
        if minute == 10:
            between()
        now = before if minute < 10 else after
        await now.round(door.engine, steam.provider, base_ms + minute * MINUTE)
    return [await door.get(path, person) for path in PATHS]


@pytest.mark.parametrize(("before", "after"), [
    (Installation(), Installation(linked={PUBLIC: "a", PRIVATE: "b"})),
    (Installation(linked={PUBLIC: "a", PRIVATE: "b"}), Installation()),
    (Installation(), Installation(linked={})),
    (Installation(linked={}), Installation()),
    (Installation(), Installation(members="b")),
    (Installation(members="b"), Installation()),
    (Installation(linked={ABSENT: "a"}), Installation(linked={ABSENT: "a"})),
    (Installation(), Installation(linked={PUBLIC: "a", ABSENT: "b"})),
], ids=["linked", "unlinked", "last_one_unlinked", "first_one_linked", "left", "returned",
        "alone_and_never_answered", "another_never_answered"])
async def test_nothing_one_person_does_changes_a_byte_while_the_source_answers(
    door: Door, steam: _SteamAdapter, before: Installation, after: Installation,  # noqa: F811
) -> None:
    base = int(time.time() * 1000) - 20 * MINUTE
    nothing_happened = await _answers(door, steam, base, Installation(), Installation())
    assert '"state": "ok"' in nothing_happened[1][1]
    assert await _answers(door, steam, base, before, after) == nothing_happened


async def test_an_account_turning_private_changes_no_byte(
    door: Door, steam: _SteamAdapter, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    base = int(time.time() * 1000) - 20 * MINUTE
    alone = Installation()
    nothing_happened = await _answers(door, steam, base, alone, alone)

    def turns_private() -> None:
        monkeypatch.setitem(_PLAYERS, PUBLIC, {**_PLAYERS[PUBLIC], "communityvisibilitystate": 1})

    assert await _answers(door, steam, base, alone, alone, turns_private) == nothing_happened
    async with door.engine.connect() as conn:
        theirs = (await conn.scalars(sa.select(SOURCE_HEALTH.c.outcome).where(
            SOURCE_HEALTH.c.scope != STATUS_SCOPE).order_by(SOURCE_HEALTH.c.id))).all()
    assert theirs == ["ok"] * 5 + ["private_hidden"] * 5, "the account's own rows do say it"


@pytest.mark.parametrize(("mode", "reason"), [("unauth", '"refused"'), ("notjson", "null")])
async def test_a_source_failing_for_everybody_shows_with_one_account_linked(
    door: Door, steam: _SteamAdapter, mode: str, reason: str,  # noqa: F811
) -> None:
    base = int(time.time() * 1000) - 20 * MINUTE
    alone = Installation()
    _, (_, part), (_, past) = await _answers(
        door, steam, base, alone, alone, lambda: setattr(steam, "mode", mode))
    said = f'"state": "unavailable", "reason": {reason}'
    assert said in part and past.count('"state"') == 1 and said in past


@pytest.mark.parametrize("mode", ["unauth", "limited", "broken"])
async def test_who_may_not_manage_cannot_tell_who_linked_an_account_while_the_source_fails(
    door: Door, steam: _SteamAdapter, mode: str,  # noqa: F811
) -> None:
    base = int(time.time() * 1000) - 20 * MINUTE
    steam.mode = mode
    nobody, one = Installation(linked={}), Installation()
    two = Installation(linked={PUBLIC: "a", PRIVATE: "b"})
    whole = [await _answers(door, steam, base, *who) for who in ((nobody, nobody), (nobody, one))]
    assert whole[0] != whole[1], "whoever may manage does see it"
    seen = [await _answers(door, steam, base, *who, person="viewer") for who in (
        (nobody, nobody), (nobody, one), (one, two), (two, nobody), (one, one), (two, two))]
    assert all(answers == seen[0] for answers in seen)


async def _source_rows(engine: Any) -> list[tuple[str, list[str] | None]]:
    h = SOURCE_HEALTH.c
    async with engine.connect() as conn:
        rows = await conn.execute(
            sa.select(h.outcome, h.units).where(h.scope == STATUS_SCOPE).order_by(h.id))
        return [(row.outcome, row.units) for row in rows]


async def test_a_round_writes_one_reading_of_its_source_that_no_unit_reads(
    door: Door, steam: _SteamAdapter,  # noqa: F811
) -> None:
    """Coverage, rollups and watermarks ask for readings a unit is admitted to."""
    both = Installation(linked={PUBLIC: "a", PRIVATE: "b"})
    await both.round(door.engine, steam.provider, int(time.time() * 1000))
    assert await _source_rows(door.engine) == [("ok", [])]


async def test_a_round_that_could_not_read_who_belongs_here_asks_and_ends_nothing(
    door: Door, steam: _SteamAdapter,  # noqa: F811
) -> None:
    class Unavailable:
        is_file_backend = False

        async def member_units(self, _: str) -> tuple[str, ...]:
            raise RuntimeError("generated")

    now = int(time.time() * 1000)
    await Installation().round(door.engine, steam.provider, now - MINUTE)

    async def kept() -> Any:
        async with door.engine.connect() as conn:
            return (await conn.execute(sa.select(HEAD))).all()

    before, asked = await kept(), len(steam.requests)
    assert len(before) == asked == 1
    await Installation().round(door.engine, steam.provider, now, managed=Unavailable())
    assert len(steam.requests) == asked
    assert await _source_rows(door.engine) == [("ok", [])], "the round before is the last word"
    assert await kept() == before, "nobody's activity was ended"


async def test_an_account_whose_row_cannot_be_written_is_no_fault_of_the_source(
    door: Door, steam: _SteamAdapter, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    async def refuse(*_: Any) -> None:
        raise RuntimeError("generated")

    monkeypatch.setattr(SqlActivityStore, "record", refuse)
    with pytest.raises(RuntimeError):
        await Installation().round(door.engine, steam.provider, int(time.time() * 1000))
    assert await _source_rows(door.engine) == [("ok", [])]


async def test_a_reading_that_hangs_does_not_hold_the_round(
    door: Door, steam: _SteamAdapter, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    async def hang(*_: Any) -> bool:
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(SqlActivityStore, "record_source", hang)
    monkeypatch.setattr(source_health, "WRITE_TIMEOUT_SECONDS", 0.01)
    # The bound is the reading's own; this one only ends the test where that is missing.
    async with asyncio.timeout(30):
        await Installation().round(door.engine, steam.provider, int(time.time() * 1000))
    assert await _source_rows(door.engine) == []

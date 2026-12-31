"""Integration tests: how often one request of the public door goes to its database. Real Postgres
and the pinned Ory stack; the counts are of what reaches the driver."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from asyncpg.transaction import Transaction

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.documents import RevisionIn
from nora.domain.resource_registry import room_address
from tests.integration.public_door_world import ROOM, UNIT, World, door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]

DOCUMENTS = "/v1/files/documents"
#: How often a page of documents reads who somebody is: who asks, and the documents' authors.
#: Before the read and again after it: who is known, every id they had, who holds the private
#: chat, and in two reads each whom of them a room names and whether they may use that chat.
PAGE = 2 + 2 * (3 + 2 * 2)


async def _document(world: World, room: str, n: int) -> str:
    """One more, which the person of the world asked for in `room`."""
    key = uuid4()
    await world.process.parts.documents.create(
        document_id=key, platform="signal", conversation_id=room, created_by=world.person,
        revision=RevisionIn(title=f"Plan {n}", spec={"version": 1}, text=f"Plan {n}",
                            sha256=f"{n:064x}", media=(), written_by="tag:1"))
    return str(key)


class _Trips:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.transactions = 0

    async def of(self, world: World, path: str) -> _Trips:
        """What one request takes once the door has answered another like it."""
        assert (await world.get(path, headers=world.headers))[0] == 200
        self.statements.clear()
        self.transactions = 0
        assert (await world.get(path, headers=world.headers))[0] == 200
        return self

    def naming(self, table: str) -> int:
        return sum(f"FROM {table}" in s or f"JOIN {table}" in s for s in self.statements)


@pytest.fixture
def trips(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Trips]:
    seen, start = _Trips(), Transaction.start

    def _statement(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.statements.append(statement)

    async def _started(self: Any) -> None:
        seen.transactions += 1
        await start(self)

    monkeypatch.setattr(Transaction, "start", _started)
    sa.event.listen(sa.Engine, "before_cursor_execute", _statement)
    yield seen
    sa.event.remove(sa.Engine, "before_cursor_execute", _statement)


async def test_each_check_of_a_person_is_one_statement_and_begins_no_transaction(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, trips: _Trips,
) -> None:
    async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
        own = await trips.of(world, "/v1/management/sessions")
        # Who asks, checked before the read and again after it.
        assert (own.naming("managed_person"), own.transactions) == (2, 0), own.statements

        page = await trips.of(world, DOCUMENTS)
        assert page.naming("managed_person") == PAGE, page.statements
        assert page.transactions == 1, "only the page itself is read in one"

        for n in range(4):
            await _document(world, ROOM[1], n)
        several = await trips.of(world, DOCUMENTS)
        assert several.naming("managed_person") == PAGE, "no more for more documents"


@pytest.mark.parametrize("more", [1, 4])
async def test_a_page_of_documents_asks_no_more_for_more_rooms(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, trips: _Trips, more: int,
) -> None:
    named, nameless = ([f"{kind}-{n}" for n in range(more)] for kind in ("named", "nameless"))
    config = door_config(example_config, tmp_path, ory)
    with (tmp_path / "policy.toml").open("a", encoding="utf-8") as policy:
        policy.writelines(
            f'[[conversations]]\nplatform = "signal"\nid = "{room}"\nlabel = "{room}"\n'
            f'unit = "{UNIT}"\npersons = []\n' for room in (*named, *nameless))
    async with door_world(config, clean_pg_url) as world:
        managed = world.process.parts.shared.managed
        changed = await managed.statements.change(add=tuple(Statement(
            Identity(world.person), action, room_address("signal", room), Effect.ALLOW, authored())
            for rooms, action in ((named, Action.VIEW), (nameless, Action.SPEAK))
            for room in rooms), operation_id="generated-more-rooms")
        assert changed.status.value == "complete"
        assert (await managed.authority.publish()).status.value == "complete"
        made = [await _document(world, room, n) for n, room in enumerate((*named, *nameless))]

        page = await trips.of(world, DOCUMENTS)
        # And before the read and after it, whether they may still use the rooms that name nobody.
        assert page.naming("managed_person") == PAGE + 2 * 2, page.statements
        found = (await world.get(DOCUMENTS, headers=world.headers))[1]["payload"]["items"]
        assert {item["id"] for item in found} == {*made, str(world.document)}

"""Integration tests: how often one request of the public door goes to its database. Real Postgres
and the pinned Ory stack; the counts are of what reaches the driver."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from asyncpg.transaction import Transaction

from tests.integration.public_door_world import World, door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]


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

        page = await trips.of(world, "/v1/files/documents")
        # Who asks, the right to the rooms before and after the read, and the documents' authors.
        assert page.naming("managed_person") == 4, page.statements
        assert page.transactions == 1, "only the page itself is read in one"

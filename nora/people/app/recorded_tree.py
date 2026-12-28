"""The groups, servers and rooms on record as the policy this process answers from."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

from nora.domain.access_contract import Statement
from nora.domain.ports import ChannelDirectory
from nora.domain.registry_rows import RegistryRecord
from nora.domain.resource_registry import DiscoveredRooms
from nora.people.app.registry_policy import policy_from_rows
from nora.people.domain.statement_record import StatementRecord
from nora.policy import Policy


class PolicyHolder(Protocol):
    """Where every part of this process reads the policy, so one swap reaches them all, and each
    can have it look at the record again."""

    def swap(self, value: Policy) -> None: ...

    def follow(self, record: Callable[[], Awaitable[object]]) -> None: ...


class RecordedTree:
    """Reads the record again once it holds another revision than what was read last."""

    def __init__(
        self, record: RegistryRecord, statements: StatementRecord, held: PolicyHolder, *,
        channels: ChannelDirectory | None, discovery: DiscoveredRooms | None,
    ) -> None:
        self.record, self._statements, self._held = record, statements, held
        self._channels, self._discovery = channels, discovery
        self._reading = asyncio.Lock()
        self._revision: str | None = None
        self._listed: tuple[Statement, ...] | None = None
        held.follow(self.refresh)

    async def refresh(self, *, anew: bool = False) -> str | None:
        """Have what is on record, and answer its revision. `anew` also looks at the statements,
        which say who is listed in a room and move no revision."""
        # The revision is read before the rows. A change in between makes this one look old at the
        # next call, and never the other way round.
        now = await self.record.registry_revision()
        if now == self._revision and not anew:
            return now
        async with self._reading:
            statements = await self._statements.all_statements()
            if now != self._revision or statements != self._listed:
                self._held.swap(policy_from_rows(
                    await self.record.read(), statements,
                    channels=self._channels, discovery=self._discovery))
                self._revision, self._listed = now, statements
            return now

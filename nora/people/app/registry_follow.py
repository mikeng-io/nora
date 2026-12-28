"""The registry's rows follow `policy.toml` while that says which groups, servers and rooms there
are, so that an entry of the audit log can point at one. Nothing answers from these rows: what may
be done where is asked of the file."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Collection
from dataclasses import replace
from types import MappingProxyType

from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.registry_rows import (
    FILE_KINDS,
    FOLLOWED,
    RegistryRecord,
    RegistryRefusedError,
    RegistryRows,
    RegistryTransaction,
    RoomRow,
)
from nora.domain.resource_registry import DiscoveredRooms
from nora.people.app.registry_from_file import rows_followed
from nora.policy import Policy

log = logging.getLogger("nora.people.registry_follow")

_TIMEOUT_SECONDS = 10.0
#: After a database that was away, so that the reload it hangs on is not held up each time.
_AGAIN_SECONDS = 30.0


async def settle(
    held: RegistryTransaction, wanted: RegistryRows, unlisted: Collection[str] = (),
) -> RegistryRows:
    """`wanted`, and beside it what stands and is no longer in it, marked as removed. A room that
    goes by another of its ids stays the same room. Rooms of an `unlisted` server are not
    called removed: what is in it is not known now."""
    names = {(row.platform, row.native_id): row for row in wanted.addresses}
    keys = {room.key for room in wanted.rooms}
    known = {room.key for room in held.standing.rooms}
    for old in sorted(known - keys):
        ids = sorted((row for row in held.standing.addresses if row.room_key == old),
                     key=lambda row: not row.is_main)
        now = [names[id_] for row in ids if (id_ := (row.platform, row.native_id)) in names]
        new = next((row.room_key for row in now
                    if row.room_key and row.room_key not in known), None)
        if new is not None:
            held.rename_room(old, new)
            known.add(new)
        elif ids and (ids[0].platform, ids[0].native_id) in names:
            await held.let_room_go(old)
    standing = held.standing
    units, spaces = {row.key for row in wanted.units}, {row.key: row for row in wanted.spaces}
    gone_spaces = [replace(row, state="removed", waiting=None)
                   for row in standing.spaces if row.key not in spaces]
    labels = {(room.unit_key, room.label) for room in wanted.rooms if room.label}
    rooms: list[RoomRow] = []
    for room in sorted(standing.rooms, key=lambda row: row.key):
        if room.key in keys:
            continue
        # A server takes its rooms along to another unit, also those that are gone.
        room = replace(room, unit_key=spaces[room.space_key].unit_key) if (
            room.space_key in spaces) else room
        # The next home or voice room may be named already, while a removal waits for the listing.
        room = replace(room, is_home=False, is_voice=False)
        if room.space_key not in unlisted:
            room = replace(room, state="removed", waiting=None)
        if (room.unit_key, room.label) in labels:
            room = replace(room, label=None)
        labels.add((room.unit_key, room.label or ""))
        rooms.append(room)
    left = {room.key for room in rooms}
    return replace(
        wanted,
        units=wanted.units | {replace(row, state="removed", is_primary=False)
                              for row in standing.units if row.key not in units},
        spaces=wanted.spaces | set(gone_spaces), rooms=wanted.rooms | set(rooms),
        addresses=wanted.addresses | {
            row for row in standing.addresses
            if row.room_key in left and (row.platform, row.native_id) not in names})


class RegistryFollower:
    """Writes what the file says where the rows say something else. It never raises, and Nora runs
    without the rows."""

    def __init__(
        self, record: RegistryRecord, policy: Callable[[], Policy],
        discovery: DiscoveredRooms | None, *, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._record, self._policy, self._discovery = record, policy, discovery
        self._clock = clock
        self._followed: tuple[RegistryRows, frozenset[str]] | None = None
        self._not_before = float("-inf")

    async def __call__(self) -> None:
        if self._clock() < self._not_before:
            return
        try:
            said = self._said()
            if said == self._followed:
                return
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                await self._follow(*said)
            self._followed = said
        except Exception as exc:  # noqa: BLE001 — its text may quote a row
            log.error("the rows of groups and rooms do not follow policy.toml: %s; trying again",
                      type(exc).__name__)
            self._not_before = self._clock() + _AGAIN_SECONDS

    def _said(self) -> tuple[RegistryRows, frozenset[str]]:
        policy = self._policy()
        registry = policy.registry
        guilds = {guild for _, guild, _ in registry.spaces()}
        guilds |= {guild for _, guild in registry.given_spaces()}
        observed = [] if self._discovery is None else [
            row for guild in sorted(guilds) for row in self._discovery.observed(guild)]
        rows = rows_followed(policy, observed)
        return rows, frozenset(space.key for space in registry.unlisted_spaces)

    async def _follow(self, wanted: RegistryRows, unlisted: Collection[str]) -> None:
        try:
            await self._write(wanted, unlisted)
        except RegistryRefusedError as exc:
            # A name or a setting that a table does not take must not cost everybody their group.
            log.error("policy.toml says something the tables do not take, so they hold its groups, "
                      "servers and rooms without names and settings: %s", exc.reasons[0])
            await self._write(_bare(wanted), unlisted)

    async def _write(self, wanted: RegistryRows, unlisted: Collection[str]) -> None:
        async with self._record.changing() as held:
            if held.changed_by not in (None, *FILE_KINDS):
                log.error("the rows of groups and rooms were changed by %s and not by the file; "
                          "they are left as they are", held.changed_by)
                return
            if not wanted.units and held.standing.instance is None:
                return  # nothing is set up yet
            rows = await settle(held, wanted, unlisted)
            if rows != held.standing or held.lets_rooms_go:
                await held.write_registry(rows, OperationRecord(
                    operation_id=f"registry-file:{uuid.uuid4()}", kind=FOLLOWED,
                    state=OperationJournalState.COMPLETE, steps=MappingProxyType({}),
                    outcome="complete", snapshot=MappingProxyType({
                        "units": len(wanted.units), "spaces": len(wanted.spaces),
                        "rooms": len(wanted.rooms)})))


def _bare(rows: RegistryRows) -> RegistryRows:
    """What an entry needs to point at them, and nothing a rule of the tables could refuse."""
    return RegistryRows(
        rows.instance, frozenset(replace(row, name=None) for row in rows.units),
        frozenset(replace(row, label=None) for row in rows.spaces),
        frozenset(replace(row, label=None, note=None, is_home=False, is_voice=False)
                  for row in rows.rooms),
        frozenset(row for row in rows.addresses if row.use == "room"))

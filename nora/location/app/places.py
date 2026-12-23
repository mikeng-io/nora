"""Saved places for one signed-in person: reading those of the circles they share now, saving one,
and renaming or removing their own. A place outside the caller's circles does not exist for them:
the list, the item and an operation answer as if it were not there."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Any

from nora.domain.api import (
    InvalidCursorError,
    OperationAnswer,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.location.app.positions import LocationUnit, PositionReads
from nora.location.domain.positions import AdmittedPerson, RoomKey
from nora.location.domain.saved_places import (
    PlaceAsk,
    PlaceChange,
    PlaceCommitUncertainError,
    PlaceReach,
    PlaceReason,
    PlaceRecord,
    PlaceScope,
    PlaceStore,
    PlacesView,
    Resident,
    ShownPlace,
    StoredPlace,
    place_reach,
)

log = logging.getLogger("nora.location.places")

_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "presence.places"
_ORDER = "id"
#: How long another read, or a stream's check, waits for the circles, which the collector holds.
PATIENCE_SECONDS = 2.0

Answer = OperationAnswer[PlaceRecord]


def _now() -> datetime:
    return datetime.now(UTC)


class _AccessMovedError(Exception):
    """More may be seen after the read than before it, so the read is not the whole answer."""


def _after(cursor: str | None) -> str:
    if cursor is None:
        return ""
    place = decode_cursor(cursor)
    if set(place) != {"id"} or not isinstance(place["id"], str):
        raise InvalidCursorError("invalid cursor")
    return place["id"]


class PlaceReads:
    """Reads the saved places of the circles a viewer shares, asking access again before release."""

    def __init__(
        self, *, store: PlaceStore, positions: PositionReads, location_unit: LocationUnit,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._positions = positions
        self._location_unit = location_unit
        self._clock = clock

    async def reach(self, viewer: str) -> PlaceReach:
        """Where `viewer` may see places now; raises when that cannot be read."""
        return (await self._admitted(viewer))[0]

    async def rooms_that_share(
        self, viewer: str, rooms: Collection[RoomKey],
    ) -> dict[RoomKey, bool | None]:
        """Whether `viewer` may save a place into each room now; None where that is not known. The
        circles are asked only when location is enabled in one of them."""
        enabled = [room for room in rooms if self._location_unit(*room)]
        shares: dict[RoomKey, bool | None] = dict.fromkeys(rooms, False)
        if not enabled:
            return shares
        try:
            reach = await asyncio.wait_for(self.reach(viewer), PATIENCE_SECONDS)
        except Exception as exc:  # noqa: BLE001 — unknown, never no; names no room
            log.warning("rooms that share location unread: %s", type(exc).__name__)
            return shares | dict.fromkeys(enabled, None)
        return shares | {room: len(reach.circles_of(room)) == 1 for room in enabled}

    async def _admitted(self, viewer: str) -> tuple[PlaceReach, dict[str, AdmittedPerson]]:
        admitted = await self._positions.snapshot_access(viewer)
        return place_reach(viewer, admitted, self._location_unit), admitted

    async def _shown(self, viewer: str) -> tuple[ShownPlace, ...]:
        before, admitted = await self._admitted(viewer)
        if not before.scopes:
            return ()
        rows = await self._store.places(before.scopes)
        names, targets = await self._positions.resolve_targets(sorted(admitted), admitted)
        ids = {target.person_id: target.identity_ids for target in targets}
        # Only the provider's places are matched with where people live.
        homes = await self._store.homes_of({
            scope: tuple(Resident(p, ids[p]) for p in sorted(people) if p in ids)
            for scope, people in before.people.items()
            if any(row.scope == scope and row.saved_by is None for row in rows)})
        after = await self.reach(viewer)
        if not after.scopes <= before.scopes:
            raise _AccessMovedError
        owners = {known: person for person, family in ids.items() for known in family}
        shown: dict[str, ShownPlace] = {}
        # Each unit keeps a copy of a provider's place; one stands for all.
        for row in sorted(rows, key=lambda row: (row.id, row.unit)):
            if row.scope in after.scopes and row.id not in shown:
                shown[row.id] = _show(row, after, homes, owners, names)
        return tuple(shown.values())

    async def list(
        self, viewer: str, *, cursor: str | None, limit: int,
    ) -> Read[Page[ShownPlace]]:
        """A page of the places `viewer` may see, by id."""
        after = _after(cursor)
        try:
            # ponytail: every place of the viewer's circles is read; a circle keeps a few dozen.
            rest = [place for place in await self._shown(viewer) if place.place.id > after]
        except Exception as exc:  # noqa: BLE001 — fail closed; names no place and nobody
            return self._unavailable(exc)
        items = tuple(rest[:limit])
        more = encode_cursor({"id": items[-1].place.id}) if len(rest) > limit else None
        return Read(outcome=ReadOutcome.OK, payload=Page(items, _ORDER, more),
                    observed_at=self._clock(), source=_SOURCE, scope=_SCOPE)

    async def item(self, viewer: str, place_id: str) -> Read[ShownPlace]:
        """One place `viewer` may see; any other is nothing found, whether or not it exists."""
        try:
            found = next((p for p in await self._shown(viewer) if p.place.id == place_id), None)
        except Exception as exc:  # noqa: BLE001 — fail closed; names no place and nobody
            return self._unavailable(exc)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=found, observed_at=self._clock(), source=_SOURCE, scope=_SCOPE)

    def _unavailable(self, exc: Exception) -> Read[Any]:
        log.error("%s read failed: error=%s", _SOURCE, type(exc).__name__)
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=self._clock(),
                    source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)


def _show(
    row: StoredPlace, reach: PlaceReach,
    homes: Mapping[tuple[PlaceScope, str], frozenset[str]], owners: Mapping[str, str],
    names: Mapping[str, str],
) -> ShownPlace:
    seen = reach.people[row.scope]
    residents = homes.get((row.scope, row.place_id), frozenset()) & seen
    saver = owners.get(row.saved_by) if row.saved_by is not None else None
    return ShownPlace(
        place=row, kind="home" if residents else "saved",
        people=tuple((person, names[person]) for person in sorted(residents)),
        saved_by=(saver, names[saver]) if saver is not None and saver in seen else None,
        room=reach.room_of(row.scope),
        revision=row.revision if saver is not None and saver == reach.viewer else None,
    )


class PlaceOperations:
    """Saves a place into a circle of the actor's, and renames or removes one they saved."""

    def __init__(
        self, *, store: PlaceStore, reads: PlaceReads, positions: PositionReads,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._reads = reads
        self._positions = positions
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, record: PlaceRecord | None) -> Answer:
        failed = record is None
        return OperationAnswer(
            outcome=outcome, payload=record, observed_at=self._clock(), source=_SOURCE,
            scope=_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    async def apply(self, actor: str, ask: PlaceAsk) -> Answer:
        """Apply `ask` once for `actor`; the same identity again answers its first record."""
        digest = ask.digest()
        try:
            record = await self._store.operation(actor, ask.id)
            if record is None:
                record = await self._apply(actor, ask, digest)
        except PlaceCommitUncertainError as exc:
            log.error("place operation commit uncertain: kind=%s error=%s", ask.kind,
                      type(exc.__cause__ or exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, None)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging what was asked
            log.error("place operation failed: kind=%s error=%s", ask.kind, type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, None)
        if record.digest != digest:
            # A conflict changes nothing and is never recorded over the first record.
            record = self._refused(actor, ask, digest, "operation_conflict")
        return self._answer(OperationOutcome(record.outcome), record)

    async def _apply(self, actor: str, ask: PlaceAsk, digest: str) -> PlaceRecord:
        # Asked once, right before the effect: what follows is one transaction.
        reach = await self._reads.reach(actor)
        change = PlaceChange(actor=actor, ask=ask, digest=digest,
                             own_ids=await self._own_ids(actor), reach=reach.people)
        if ask.kind != "save_place":
            return await self._store.alter(change)
        room = next((r for r in reach.rooms if room_handle(room_key(*r)) == ask.room), None)
        circles = () if room is None else reach.circles_of(room)
        if len(circles) != 1:
            reason: PlaceReason = "circle_unclear" if circles else "no_such_room"
            return await self._store.reject(self._refused(actor, ask, digest, reason))
        return await self._store.save(change, circles[0])

    async def _own_ids(self, actor: str) -> frozenset[str]:
        own = AdmittedPerson(actor, frozenset(), frozenset(), frozenset())
        _, targets = await self._positions.resolve_targets([actor], {actor: own})
        return frozenset(known for target in targets for known in target.identity_ids)

    def _refused(
        self, actor: str, ask: PlaceAsk, digest: str, reason: PlaceReason,
    ) -> PlaceRecord:
        return PlaceRecord(actor=actor, id=ask.id, kind=ask.kind, digest=digest,
                           outcome="rejected", reason=reason, subject=ask.subject,
                           recorded_at=self._clock())

    async def get_operation(self, actor: str, operation_id: str) -> Read[PlaceRecord]:
        """The actor's own record, and nothing found for anybody else's."""
        observed = self._clock()
        try:
            record = await self._store.operation(actor, operation_id)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("place operation read failed: error=%s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed,
                        source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,), complete=False)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if record is None else ReadOutcome.OK,
                    payload=record, observed_at=observed, source=_SOURCE, scope=_SCOPE)


class PlaceChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience`. Circles are read from the collector, so one
    that is away takes the places from an open map and never ends its whole connection."""

    def __init__(self, reads: PlaceReads, *, patience: float = PATIENCE_SECONDS) -> None:
        self._reads = reads
        self._patience = patience

    async def reach(self, person_id: str) -> PlacesView:
        try:
            reach = await asyncio.wait_for(self._reads.reach(person_id), self._patience)
            return PlacesView(reach.scopes)
        except Exception as exc:  # noqa: BLE001 — unread is unseen; names no person
            log.info("places audience unanswered: %s", type(exc).__name__)
            return PlacesView(frozenset())

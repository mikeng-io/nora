"""Route declaration for `system` `health` as people read it: whether each part of Nora that is
switched on works, from what she recorded herself (docs/design/web/status.md).

Neither read asks a bridge, a collector or another process anything. The private door's own
`health` route measures instead, for the operator."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar

from pydantic import AwareDatetime, BaseModel, Field

from nora.app.source_health import MESSAGES, MODEL, STEADY_READING_INTERVAL_MS
from nora.domain.activity import POLL_SECONDS as ACTIVITY_POLL_SECONDS
from nora.domain.api import (
    PEOPLE,
    PEOPLE_AND_MCP,
    Caller,
    ContractName,
    InvalidCursorError,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.managed import Outcome, OutcomeStatus
from nora.domain.source_health import (
    STATUS_SCOPE,
    TOLD_TO_EVERYONE,
    FaultReason,
    HealthTrack,
    PartNow,
    PartPast,
    PartState,
    RecordedPart,
)
from nora.domain.values import now_utc
from nora.platform.bridged import bridge_platforms
from nora.web.v1 import CollectionRoute, SubCollectionRoute, open_to_mcp

if TYPE_CHECKING:
    from nora.config import Config

T = TypeVar("T")
log = logging.getLogger("nora.app.status_api")

_SOURCE = "system.health"
_INSTALLATION_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_PLATFORM = "platform."
#: More than a few readings missed, and never less than an ordinary restart takes.
_READINGS_MISSED = 4
_SHORTEST_SILENCE_MS = 300_000
#: How often a Nora who waits for nothing is asked to sweep, which is when she reads a platform.
_SWEEP_SECONDS = 3600
#: The longest a location circle that failed waits before it is read again
#: (`nora.presence.collector.MAX_BACKOFF_SECONDS`).
_POSITIONS_BACKOFF_MS = 3_600_000
#: Over five a day for 90 days, in about 60 KB. A part that flaps more is told of since later.
MAX_STRETCHES = 500
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: Runs a read that is told whether the caller manages something here, and asks again before
#: releasing what a manager is shown (`nora.people.read_by_management`).
ByManagement = Callable[
    [Caller, Callable[[bool], Awaitable[Any]]], Awaitable[tuple[Outcome, Any | None]]]


async def refused_to_manage(
    caller: Caller, by_management: ByManagement,
) -> OperationOutcome | None:
    """How an operation of `caller` ends where they do not manage what `by_management` asks, or
    where that cannot be told; None when they do."""
    async def _said(theirs: bool) -> bool:
        return theirs

    try:
        outcome, theirs = await by_management(caller, _said)
    except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
        log.error("who manages is unavailable: %s", type(exc).__name__)
        return OperationOutcome.UNAVAILABLE
    if outcome.status is not OutcomeStatus.COMPLETE:
        return OperationOutcome.UNAVAILABLE
    return None if theirs else OperationOutcome.DENIED


async def managed_read(
    request: ReadRequest, source: str, read: Callable[[], Awaitable[Any]], *,
    by_management: ByManagement, clock: Callable[[], datetime], log: logging.Logger,
) -> Read[Any]:
    """What `read` gives, for whoever manages what `by_management` asks. To anybody else it is as
    if there were nothing, and so is what `read` finds nothing of."""
    return await read_of_held(request, source, lambda _: read(), by_management=by_management,
                              clock=clock, log=log)


async def read_of_held(
    request: ReadRequest, source: str, read: Callable[[Any], Awaitable[Any]], *,
    by_management: Callable[..., Awaitable[tuple[Outcome, Any | None]]],
    clock: Callable[[], datetime], log: logging.Logger,
) -> Read[Any]:
    """As `managed_read`, where `read` is told what the caller manages of what is asked."""
    observed_at, scope = clock(), Scope(kind=ScopeKind.SELF)

    async def _read(theirs: Any) -> Any:
        return await read(theirs) if theirs else None

    def answer(outcome: ReadOutcome, payload: Any = None) -> Read[Any]:
        told = outcome is not ReadOutcome.UNAVAILABLE
        return Read(outcome=outcome, payload=payload, observed_at=observed_at, source=source,
                    scope=scope, complete=told, failed_sources=() if told else (source,))

    try:
        outcome, found = await by_management(request.caller, _read)
    except InvalidCursorError:
        raise
    except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
        log.error("%s read unavailable: %s", source, type(exc).__name__)
        return answer(ReadOutcome.UNAVAILABLE)
    if outcome.status is not OutcomeStatus.COMPLETE:
        return answer(ReadOutcome.UNAVAILABLE)
    if found is None:
        return answer(ReadOutcome.NOTHING_FOUND)
    return answer(ReadOutcome.OK, found)


class HealthHistory(Protocol):
    """The record's reads; either raises when the store cannot be read."""

    async def present(
        self, parts: Sequence[RecordedPart], *, now_ms: int, state_only: Collection[str] = (),
    ) -> dict[str, PartNow]: ...

    async def past(
        self, part: RecordedPart, *, since_ms: int, now_ms: int, limit: int) -> PartPast: ...


@dataclass(frozen=True)
class RecordedHealth:
    """The parts that are switched on and the record that tells of them."""

    parts: tuple[RecordedPart, ...]
    history: HealthHistory

    async def platforms_well(self) -> frozenset[str]:
        """The platforms whose newest reading is good and not too old. Raises when the record
        cannot be read."""
        parts = tuple(part for part in self.parts if part.id.startswith(_PLATFORM))
        found = await self.history.present(
            parts, now_ms=_ms(now_utc()), state_only=[part.id for part in parts])
        return frozenset(
            part.id.removeprefix(_PLATFORM) for part in parts if found[part.id].state == "ok")

    async def stands_since(
        self, parts: Sequence[RecordedPart], at: datetime,
    ) -> dict[str, tuple[PartNow, datetime | None]]:
        """How each part is, and since when it is so: from the last time it was otherwise or its
        first record, and None where neither tells."""
        now_ms = _ms(at)
        states = await self.history.present(parts, now_ms=now_ms)
        return {part.id: (states[part.id], await self._since(part, states[part.id], now_ms))
                for part in parts}

    async def _since(self, part: RecordedPart, now: PartNow, now_ms: int) -> datetime | None:
        if now.state == "unknown":
            return None
        past = await self.history.past(part, since_ms=0, now_ms=now_ms, limit=1)
        if past.stretches:
            newest = past.stretches[0]
            return _at(newest.from_ms if newest.until_ms is None else newest.until_ms)
        return _at(past.since_ms) if past.since_ms == now.recorded_since_ms else None


def _silence(pace_seconds: float) -> int:
    return max(_SHORTEST_SILENCE_MS, int(pace_seconds * 1000) * _READINGS_MISSED)


def activity_sources(cfg: Config) -> tuple[str, ...]:
    """Where what people do online is read: Discord wherever its platform is on, Steam where
    `[online]` is."""
    return tuple(name for name, read in (
        ("discord", cfg.platforms.discord.enabled), ("steam", cfg.online.enabled)) if read)


def recorded_parts(cfg: Config) -> tuple[RecordedPart, ...]:
    """The parts of this installation that are switched on and leave a record, by id."""
    enabled = {name: platform for name, platform in cfg.platforms if platform.enabled}
    silence = _silence(STEADY_READING_INTERVAL_MS / 1000)
    parts = []
    for name, platform in enabled.items():
        kept = _silence(_SWEEP_SECONDS) if getattr(platform, "webhook", False) else silence
        parts.append(RecordedPart(f"{_PLATFORM}{name}", (HealthTrack(name),), kept, kept,
                                  everyone="state_and_since", needs_account=True))
    parts.append(RecordedPart("model", (HealthTrack(MODEL, STATUS_SCOPE),), silence, silence,
                              everyone="state_and_since"))
    if bridge_platforms(cfg.platforms):
        parts.append(RecordedPart(
            "messages", (HealthTrack(MESSAGES, STATUS_SCOPE),), silence, silence,
            everyone="state_and_since"))
    presence = cfg.presence
    if presence.enabled:
        silence = _silence(max(presence.cadence_seconds, presence.cadence_still_seconds))
        parts.append(RecordedPart(
            "positions",
            tuple(HealthTrack("presence", circle) for circle in presence.managed_circle_ids),
            silence, silence + _POSITIONS_BACKOFF_MS, everyone="state"))
    if cfg.social.poll.enabled and cfg.social.instagram.enabled:
        silence = _silence(cfg.social.poll.tick_seconds)
        parts.append(RecordedPart(
            "social", (HealthTrack("social.instagram", STATUS_SCOPE),), silence, silence,
            everyone="state"))
    # Not for everyone: a fault shows only while somebody linked an account there, and so tells of
    # them.
    activity = activity_sources(cfg)
    if activity:
        silence = _silence(ACTIVITY_POLL_SECONDS)
        parts.append(RecordedPart(
            "activity", tuple(HealthTrack(f"activity.{name}", STATUS_SCOPE) for name in activity),
            silence, silence))
    return tuple(sorted(parts, key=lambda part: part.id))


@open_to_mcp("id", "state", "reason", "since")
class RecordedHealthPart(BaseModel):
    """One part of Nora as she last recorded it. No account, person, room or error text. A caller
    who holds no management action is shown its `id` and `state`, of some parts `since`, and of
    `model` why she has none or nothing is known of it yet; the rest is null."""

    id: str = Field(
        description="`platform.<name>`, `messages` (whether they are taken up and worked on, "
        "not whether her model answers), `model` (whether it answers her), `positions`, "
        "`activity` or `social` (whether she can read Instagram). A part that is switched off is "
        "not there, and neither is `messages` where no chat platform has a bridge of its own.")
    state: PartState = Field(
        description="`unknown` when its last sign of life is too old, or it has no record.")
    reason: FaultReason | None = Field(
        description="Of `model` alone: `no_model`, nobody has chosen one, and it is "
        "`unavailable`; `not_asked`, no call of hers was answered or failed since she "
        "started or was given another key, and it is `unknown`, which is no fault. Null where the "
        "record does not say.")
    since: datetime | None = Field(
        description="When this state began. Null while the part is `ok`, without a record, and "
        "when it began more than a day ago: `interruptions` then tells a manager since when.")
    last_event_at: datetime | None = Field(description="Not recorded yet: always null.")
    first_recorded_at: datetime | None = Field(
        description="The part's first record. Nothing is claimed of the time before it.")


class InterruptionItem(BaseModel):
    """A stretch in which a part was not well, or not known."""

    state: Literal["degraded", "unavailable", "unknown"]
    reason: FaultReason | None = Field(description="Null where the record does not say.")
    since: datetime = Field(
        description="Never before `covers.since`, where it may have begun earlier.")
    until: datetime | None = Field(description="Null while it is still going.")


class InterruptionsQuery(BaseModel):
    """From when on; 90 days ago without it, and never further back than that."""

    since: AwareDatetime | None = None


#: Where people are and what they do online: how those stand is of no use outside, and is of them.
_OF_PEOPLE = frozenset({"positions", "activity"})


def _ms(at: datetime) -> int:
    return (at - _EPOCH) // timedelta(milliseconds=1)


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else _EPOCH + timedelta(milliseconds=ms)


def _item(part: RecordedPart, now: PartNow, *, manages: bool) -> RecordedHealthPart:
    if not manages:
        now = PartNow(now.state, now.reason if now.reason in TOLD_TO_EVERYONE else None,
                      since_ms=now.since_ms)
    return RecordedHealthPart(
        id=part.id, state=now.state, reason=now.reason, since=_at(now.since_ms),
        last_event_at=None, first_recorded_at=_at(now.recorded_since_ms),
    )


def recorded_health_route(
    *, health: RecordedHealth, by_management: ByManagement,
    clock: Callable[[], datetime] = now_utc,
) -> CollectionRoute[RecordedHealthPart]:
    """Declare `system` `health`, with each part's `interruptions`: one answer for whoever holds a
    management action and a lesser one for everyone else (docs/design/web/status.md#who-sees-what),
    which any MCP client has too, without the parts that are about people."""

    def _shown(manages: bool) -> tuple[RecordedPart, ...]:
        return tuple(part for part in health.parts if manages or part.everyone != "nothing")

    async def _present(
        parts: tuple[RecordedPart, ...], manages: bool, at: datetime,
    ) -> dict[str, PartNow]:
        state_only = () if manages else tuple(p.id for p in parts if p.everyone == "state")
        return await health.history.present(parts, now_ms=_ms(at), state_only=state_only)

    def _told(request: ReadRequest, manages: bool) -> tuple[RecordedPart, ...]:
        return tuple(part for part in _shown(manages)
                     if not (request.caller.outside and part.id in _OF_PEOPLE))

    def _asked(request: ReadRequest, manages: bool) -> RecordedPart | None:
        return next((part for part in _told(request, manages) if part.id == request.item_id), None)

    async def _released(
        request: ReadRequest, observed_at: datetime, read: Callable[[bool], Awaitable[Read[T]]],
    ) -> Read[T]:
        try:
            if request.caller.outside:  # Whatever the person manages, it is told the less.
                return await read(False)
            outcome, found = await by_management(request.caller, read)
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("health read unavailable: %s", type(exc).__name__)
            return _unavailable(observed_at)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable(observed_at)
        released: Read[T] = found
        return released

    def _unavailable(observed_at: datetime) -> Read[Any]:
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False)

    def _nothing(observed_at: datetime, scope: Scope = _INSTALLATION_SCOPE) -> Read[Any]:
        return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                    source=_SOURCE, scope=scope)

    def _ok(observed_at: datetime, payload: T) -> Read[T]:
        return Read(outcome=ReadOutcome.OK, payload=payload, observed_at=observed_at,
                    source=_SOURCE, scope=_INSTALLATION_SCOPE)

    async def _list(request: ReadRequest) -> Read[Page[RecordedHealthPart]]:
        observed_at = clock()

        async def _read(manages: bool) -> Read[Page[RecordedHealthPart]]:
            parts = _told(request, manages)
            found = await _present(parts, manages, observed_at)
            # A platform nobody has set up is no part of Status (connections.md «How one stands»).
            return _ok(observed_at, Page(items=tuple(
                _item(part, found[part.id], manages=manages)
                for part in parts if not found[part.id].absent), order="id"))

        return await _released(request, observed_at, _read)

    async def _get(request: ReadRequest) -> Read[RecordedHealthPart]:
        observed_at = clock()

        async def _read(manages: bool) -> Read[RecordedHealthPart]:
            if (part := _asked(request, manages)) is None:
                return _nothing(observed_at)
            found = await _present((part,), manages, observed_at)
            if found[part.id].absent:
                return _nothing(observed_at)
            return _ok(observed_at, _item(part, found[part.id], manages=manages))

        return await _released(request, observed_at, _read)

    async def _interruptions(request: ReadRequest) -> Read[Page[InterruptionItem]]:
        observed_at = clock()
        since = request.params.since

        async def _read(manages: bool) -> Read[Page[InterruptionItem]]:
            if not manages:
                return _nothing(observed_at, _SELF_SCOPE)
            if (part := _asked(request, manages)) is None:
                return _nothing(observed_at)
            past = await health.history.past(
                part, since_ms=0 if since is None else _ms(since), now_ms=_ms(observed_at),
                limit=MAX_STRETCHES)
            if past.absent:
                return _nothing(observed_at)
            items = tuple(InterruptionItem.model_validate({
                "state": stretch.state, "reason": stretch.reason,
                "since": _at(stretch.from_ms), "until": _at(stretch.until_ms),
            }) for stretch in past.stretches)
            # What did not fit moved `covers` instead, so nothing inside it is ever missing.
            return _ok(observed_at, Page(items=items, order="newest", covers=(
                _EPOCH + timedelta(milliseconds=past.since_ms),
                _EPOCH + timedelta(milliseconds=past.until_ms))))

        return await _released(request, observed_at, _read)

    return CollectionRoute(
        contract=ContractName.SYSTEM, collection="health", stable_name="health",
        summary="List how each part of Nora that is switched on is doing.",
        item_name="part of Nora",
        item_type=RecordedHealthPart, callers=PEOPLE_AND_MCP,
        list_handler=_list, item_handler=_get,
        description="Each part of Nora that is switched on, from her own record, for everyone "
        "signed in; `interruptions` and every field only for whoever holds a management action "
        "anywhere in the installation.",
        sub_collection=SubCollectionRoute(
            name="interruptions", stable_name="health_interruptions",
            item_type=InterruptionItem, list_handler=_interruptions,
            query_type=InterruptionsQuery, covers=True, callers=PEOPLE,
        ),
    )

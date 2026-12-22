"""Changes to a group's music: each asks once whether the actor is in the unit, recognises a
repeat of its identity, and is applied and recorded in one change of the unit's list.

A report keeps only its playing's latest record: only who began the playing may report, a report
that is not newer changes nothing, and to anyone else the playing has ended.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    operation_digest,
)
from nora.music.domain.model import (
    NEXT_MAX,
    Held,
    OperationKind,
    OperationRecord,
    Reason,
    ReportMark,
)
from nora.music.domain.ports import ListChange, MemberUnits, MusicCommitUncertainError, MusicStore
from nora.music.domain.rules import Song

log = logging.getLogger("nora.music.operations")

_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "music.operations"


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Ask:
    """One operation as the door read it; each kind names only the fields it uses."""

    id: str
    kind: OperationKind
    unit: str
    song: str | None = None
    entry: str | None = None
    device: str | None = None
    playing: str | None = None
    number: int | None = None
    at: float | None = None

    def digest(self) -> str:
        """What one actor's repeat of this identity must match."""
        effect: dict[str, Any] = {"kind": self.kind, "unit": self.unit}
        for name in ("song", "entry", "device", "playing", "number", "at"):
            if (value := getattr(self, name)) is not None:
                effect[name] = value
        return operation_digest(effect)


@dataclass(frozen=True, slots=True)
class Done:
    """How an operation ended, and the list as it stands for a caller who may see it."""

    record: OperationRecord
    held: Held | None = None


class MusicOperations:
    """Applies a person's changes to their unit's music and reads their records back."""

    def __init__(
        self, *, store: MusicStore, member_units: MemberUnits,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._store = store
        self._member_units = member_units
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, done: Done | None) -> OperationAnswer[Done]:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome, payload=done, observed_at=self._clock(), source=_SOURCE,
            scope=_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed,
        )

    def _rejected(
        self, actor: str, ask: Ask, reason: Reason, held: Held | None,
    ) -> OperationAnswer[Done]:
        record = OperationRecord(
            actor=actor, id=ask.id, kind=ask.kind, unit=ask.unit, digest=ask.digest(),
            outcome="rejected", reason=reason, revision=held.music.turn if held else 0,
            recorded_at=self._clock(),
        )
        return self._answer(OperationOutcome.REJECTED, Done(record, held))

    async def apply(self, actor: str, ask: Ask) -> OperationAnswer[Done]:
        """Applies `ask` once for `actor`; to somebody outside the unit there is no such list."""
        try:
            if ask.unit not in await self._member_units(actor):
                return self._rejected(actor, ask, "no_such_list", None)
            async with self._store.change(ask.unit) as change:
                answer = await self._within(change, actor, ask)
        except MusicCommitUncertainError as exc:
            log.error("music operation commit uncertain: kind=%s error=%s", ask.kind,
                      type(exc.__cause__ or exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, None)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging what was asked
            log.error("music operation failed: kind=%s error=%s", ask.kind, type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, None)
        return answer

    async def _within(self, change: ListChange, actor: str, ask: Ask) -> OperationAnswer[Done]:
        existing = await change.recorded(actor, ask.id)
        if existing is not None:
            if existing.digest != ask.digest():
                return self._rejected(actor, ask, "operation_conflict", change.held)
            return self._answer(OperationOutcome(existing.outcome), Done(existing, change.held))
        if ask.kind == "report":
            return await self._report(change, actor, ask)
        now = self._clock()
        after, reason = await self._decide(change, actor, ask, now)
        record = OperationRecord(
            actor=actor, id=ask.id, kind=ask.kind, unit=ask.unit, digest=ask.digest(),
            outcome="rejected" if reason else "complete", reason=reason,
            revision=after.music.turn, recorded_at=now,
        )
        if reason is None:
            await change.write(after, record)
        else:
            await change.record(record)
        return self._answer(OperationOutcome(record.outcome), Done(record, change.held))

    async def _decide(
        self, change: ListChange, actor: str, ask: Ask, now: datetime,
    ) -> tuple[Held, Reason | None]:
        held = change.held
        music, playing = held.music, held.playing
        match ask.kind:
            case "add":
                song = await change.song(ask.song or "")
                if song is None or song.unplayable:
                    return held, "no_such_song"
                if len(music.next) >= NEXT_MAX:
                    return held, "list_full"
                music = music.add(Song(str(uuid4()), song.found(), actor), now)
            case "go_past":
                music = music.go_past(ask.entry or "", now)
            case "pause" | "resume":
                # Named by its playing when done on the device that plays; a remote names none.
                device = None
                if ask.playing is not None:
                    current = held.playing == ask.playing and music.player
                    device = music.player.device if current and music.player else ""
                change_to = music.pause if ask.kind == "pause" else music.resume
                music = change_to(now, device)
            case "put_next":
                music = music.put_next(ask.entry or "")
            case "remove":
                music = music.remove(ask.entry or "")
            case "play_on":
                music, playing = music.play_on(ask.device or "", actor, now), ask.id
            case "stop_on":
                music = music.stop_on(ask.device or "", now)
                playing = playing if music.player else None
        return Held(music, playing, held.report), None

    async def _report(self, change: ListChange, actor: str, ask: Ask) -> OperationAnswer[Done]:
        held = change.held
        player = held.music.player
        if held.playing != ask.playing or player is None or player.person != actor:
            return self._rejected(actor, ask, "ended_playing", held)
        if held.report is not None and (ask.number or 0) <= held.report.number:
            return self._rejected(actor, ask, "stale_report", held)
        now = self._clock()
        # It changes nothing others see, so the list keeps the revision it is stored under.
        music = replace(held.music.report(player.device, ask.entry or "", ask.at or 0.0, now),
                        turn=held.music.turn)
        mark = ReportMark(actor=actor, id=ask.id, number=ask.number or 0, digest=ask.digest(),
                          recorded_at=now)
        await change.report(Held(music, held.playing, mark), mark,
                            heard_again=held.music.quiet(now))
        record = OperationRecord(
            actor=actor, id=ask.id, kind="report", unit=ask.unit, digest=mark.digest,
            outcome="complete", reason=None, revision=held.music.turn, recorded_at=now,
        )
        return self._answer(OperationOutcome.COMPLETE, Done(record, change.held))

    async def get_operation(self, actor: str, operation_id: str) -> Read[Done]:
        """The actor's own record, while they are still in its unit; else nothing found."""
        observed = self._clock()
        try:
            record = await self._store.operation(actor, operation_id)
            if record is not None and record.unit not in await self._member_units(actor):
                record = None
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("music operation read failed: error=%s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed,
                        source=_SOURCE, scope=_SCOPE, failed_sources=(_SOURCE,),
                        complete=False)
        if record is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed,
                        source=_SOURCE, scope=_SCOPE)
        return Read(outcome=ReadOutcome.OK, payload=Done(record), observed_at=observed,
                    source=_SOURCE, scope=_SCOPE)

"""A group's music in Postgres. A change holds its unit's list row FOR UPDATE, so two changes to
one list are serialised by the database; what the change sets going and its notices commit with
it. Work is claimed with an owner and an expiry and never held in a transaction while it is done.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.api import ContractName
from nora.domain.changes import Change
from nora.infra.sql.blob_refs import held_elsewhere
from nora.infra.sql.changes import publish
from nora.infra.sql.item_registration import of_units_on
from nora.infra.sql.schema_group_music import (
    MUSIC_LISTS,
    MUSIC_OPERATIONS,
    MUSIC_SONGS,
    MUSIC_SOUNDS,
    MUSIC_WORK,
)
from nora.music.domain.model import (
    AHEAD,
    FoundTrack,
    Held,
    OperationRecord,
    Position,
    ReportMark,
    Sound,
    StoredSong,
    Work,
    effects,
    from_state,
    to_state,
    tracks,
)
from nora.music.domain.ports import MusicCommitUncertainError

_L, _O, _S, _N, _W = (MUSIC_LISTS.c, MUSIC_OPERATIONS.c, MUSIC_SONGS.c, MUSIC_SOUNDS.c,
                      MUSIC_WORK.c)
_EMPTY: dict[str, Any] = {"now": None, "next": [], "player": None}
_CLOCK = sa.func.clock_timestamp()


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _mark(row: Any) -> ReportMark | None:
    if row.report_id is None:
        return None
    return ReportMark(actor=row.report_actor, id=str(row.report_id), number=row.report_number,
                      digest=row.report_digest, recorded_at=_utc(row.report_recorded_at))


def _held(row: Any) -> Held:
    position = Position(at=float(row.at), as_of=row.as_of and _utc(row.as_of),
                        heard=row.heard and _utc(row.heard))
    return from_state(int(row.revision), row.state, position, _mark(row))


def _song(row: Any) -> StoredSong:
    return StoredSong(
        id=str(row.id), unit=row.unit, locator=row.locator, title=row.title, by=row.by_name,
        seconds=row.seconds, played_at=row.played_at and _utc(row.played_at),
        last_added_by=row.last_added_by, unplayable=row.unplayable,
        failed_at=row.failed_at and _utc(row.failed_at),
    )


def _record(row: Any) -> OperationRecord:
    return OperationRecord(
        actor=row.actor, id=str(row.id), kind=row.kind, unit=row.unit, digest=row.digest,
        outcome=row.outcome, reason=row.reason, revision=int(row.revision),
        recorded_at=_utc(row.recorded_at),
    )


def _report_record(unit: str, revision: int, mark: ReportMark) -> OperationRecord:
    return OperationRecord(
        actor=mark.actor, id=mark.id, kind="report", unit=unit, digest=mark.digest,
        outcome="complete", reason=None, revision=revision, recorded_at=mark.recorded_at,
    )


def _work(row: Any) -> Work:
    return Work(kind=row.kind, subject=row.subject, unit=row.unit, detail=row.detail,
                attempts=row.attempts, owner=row.owner,
                failing_since=row.failing_since and _utc(row.failing_since))


def _notice(unit: str, *collections: str) -> Change:
    return Change(ContractName.MUSIC, tuple(sorted(collections)), (unit,))


async def _find_record(
    conn: AsyncConnection, actor: str, operation_id: str,
) -> OperationRecord | None:
    parsed = _uuid(operation_id)
    if parsed is None:
        return None
    row = (await conn.execute(
        sa.select(MUSIC_OPERATIONS).where(_O.actor == actor, _O.id == parsed))).first()
    if row is not None:
        return _record(row)
    # A report is kept only as its playing's latest, on its list's row, which no index names.
    listed = (await conn.execute(sa.select(MUSIC_LISTS).where(
        _L.report_actor == actor, _L.report_id == parsed))).first()
    if listed is None or (mark := _mark(listed)) is None:
        return None
    return _report_record(listed.unit, int(listed.revision), mark)


async def _remember(conn: AsyncConnection, unit: str, track: FoundTrack) -> StoredSong:
    stmt = pg_insert(MUSIC_SONGS).values(
        id=uuid4(), unit=unit, locator=track.locator, title=track.title, by_name=track.by,
        seconds=track.seconds,
    ).on_conflict_do_update(index_elements=["unit", "locator"], set_={"found_at": _CLOCK})
    return _song((await conn.execute(stmt.returning(MUSIC_SONGS))).one())


async def _forget_unheard(conn: AsyncConnection, unit: str) -> None:
    """Drops what a search found a day ago and nobody added: it would tell what was looked for."""
    row = (await conn.execute(sa.select(MUSIC_LISTS).where(_L.unit == unit)
                              .with_for_update())).first()
    listed = [UUID(s) for s in tracks(_held(row).music)] if row is not None else []
    await conn.execute(sa.delete(MUSIC_SONGS).where(
        _S.unit == unit, _S.played_at.is_(None), sa.not_(_S.unplayable), _S.id.not_in(listed),
        _S.found_at < _CLOCK - sa.func.make_interval(0, 0, 0, 1)))


def _due_work(kind: str, subject: str, unit: str, detail: str | None = None) -> Any:
    return pg_insert(MUSIC_WORK).values(kind=kind, subject=subject, unit=unit, detail=detail)


class _Change:
    """Satisfies `nora.music.domain.ports.ListChange`."""

    def __init__(self, conn: AsyncConnection, unit: str, held: Held) -> None:
        self._conn = conn
        self._unit = unit
        self.held = held

    async def recorded(self, actor: str, operation_id: str) -> OperationRecord | None:
        return await _find_record(self._conn, actor, operation_id)

    async def song(self, song_id: str) -> StoredSong | None:
        parsed = _uuid(song_id)
        if parsed is None:
            return None
        row = (await self._conn.execute(
            sa.select(MUSIC_SONGS).where(_S.id == parsed, _S.unit == self._unit))).first()
        return None if row is None else _song(row)

    async def remember(self, track: FoundTrack) -> StoredSong:
        return await _remember(self._conn, self._unit, track)

    async def unplayable(self, song_id: str) -> None:
        parsed = _uuid(song_id)
        if parsed is not None:
            await self._conn.execute(sa.update(MUSIC_SONGS).where(
                _S.id == parsed, _S.unit == self._unit).values(unplayable=True))

    async def failed(self, song_id: str) -> None:
        await self._conn.execute(sa.update(MUSIC_SONGS).where(
            _S.id == UUID(song_id), _S.unit == self._unit).values(failed_at=_CLOCK))

    async def write(
        self, after: Held, record: OperationRecord | None, *, heard: bool = True,
    ) -> None:
        before, conn = self.held, self._conn
        changed = after.music.turn != before.music.turn or after.playing != before.playing
        if changed:
            state, pos = to_state(after)
            values: dict[str, Any] = {"revision": after.music.turn, "state": state,
                                      "at": pos.at, "as_of": pos.as_of, "heard": pos.heard}
            if after.playing != before.playing:
                values.update(report_actor=None, report_id=None, report_number=None,
                              report_digest=None, report_recorded_at=None)
            await conn.execute(sa.update(MUSIC_LISTS).where(_L.unit == self._unit)
                               .values(**values))
        effect = effects(before.music, after.music)
        for song in effect.played if heard else ():
            await conn.execute(sa.update(MUSIC_SONGS).where(
                _S.id == UUID(song.found.track), sa.not_(_S.unplayable),
            ).values(played_at=_CLOCK, last_added_by=song.added_by))
        await self._release(effect.released)
        for song_id in effect.wanted:
            await self._want(song_id)
        if effect.current is not None:
            # It may have failed while it was further down, and be waiting for minutes.
            await conn.execute(sa.update(MUSIC_WORK).where(
                _W.kind == "sound", _W.subject == effect.current, _W.owner.is_(None),
            ).values(not_before=_CLOCK))
        if effect.seed is None:
            await conn.execute(sa.delete(MUSIC_WORK).where(
                _W.kind == "pick", _W.subject == self._unit))
        else:
            stmt = pg_insert(MUSIC_WORK).values(kind="pick", subject=self._unit,
                                                unit=self._unit, detail=effect.seed)
            await conn.execute(stmt.on_conflict_do_update(
                index_elements=["kind", "subject"],
                set_={"detail": stmt.excluded.detail, "attempts": 0, "not_before": _CLOCK,
                      "owner": None, "expires": None},
                where=MUSIC_WORK.c.detail.is_distinct_from(stmt.excluded.detail),
            ))
        if record is not None:
            await self.record(record)
        touched = (("lists",) if changed else ()) + (("songs",) if effect.played and heard else ())
        if touched:
            await publish(conn, _notice(self._unit, *touched))
        self.held = after

    async def _release(self, songs: frozenset[str]) -> None:
        if not songs:
            return
        # Added again, it starts afresh. Work in hand is left: it lets go of what it made itself.
        await self._conn.execute(sa.delete(MUSIC_WORK).where(
            _W.kind == "sound", _W.subject.in_(sorted(songs)), _W.owner.is_(None)))
        gone = await self._conn.execute(sa.delete(MUSIC_SOUNDS).where(
            _N.song.in_([UUID(s) for s in songs])).returning(_N.blob_key))
        for key in {row.blob_key for row in gone}:
            await self._conn.execute(
                _due_work("drop", key, self._unit).on_conflict_do_nothing())

    async def _want(self, song_id: str) -> None:
        parsed = UUID(song_id)
        held = sa.select(sa.literal(1)).where(_N.song == parsed).exists()
        never = sa.select(sa.literal(1)).where(_S.id == parsed, _S.unplayable).exists()
        if (await self._conn.execute(sa.select(held | never))).scalar_one():
            return
        await self._conn.execute(
            _due_work("sound", song_id, self._unit).on_conflict_do_nothing())

    async def record(self, record: OperationRecord) -> None:
        await self._conn.execute(pg_insert(MUSIC_OPERATIONS).values(
            actor=record.actor, id=UUID(record.id), kind=record.kind, unit=record.unit,
            digest=record.digest, outcome=record.outcome, reason=record.reason,
            revision=record.revision, recorded_at=record.recorded_at,
        ).on_conflict_do_nothing(index_elements=["actor", "id"]))

    async def report(self, after: Held, mark: ReportMark, *, heard_again: bool) -> None:
        _, pos = to_state(after)
        await self._conn.execute(sa.update(MUSIC_LISTS).where(_L.unit == self._unit).values(
            at=pos.at, as_of=pos.as_of, heard=pos.heard, report_actor=mark.actor,
            report_id=UUID(mark.id), report_number=mark.number, report_digest=mark.digest,
            report_recorded_at=mark.recorded_at,
        ))
        if heard_again:
            await publish(self._conn, _notice(self._unit, "lists"))
        self.held = Held(after.music, after.playing, mark)


class SqlMusicStore:
    """Satisfies `nora.music.domain.ports.MusicStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def change(self, unit: str) -> AsyncGenerator[_Change, None]:
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            committed = False
            try:
                await conn.execute(pg_insert(MUSIC_LISTS).values(unit=unit, state=_EMPTY)
                                   .on_conflict_do_nothing(index_elements=["unit"]))
                row = (await conn.execute(sa.select(MUSIC_LISTS).where(_L.unit == unit)
                                          .with_for_update())).one()
                yield _Change(conn, unit, _held(row))
                try:
                    await trans.commit()
                except Exception as exc:
                    raise MusicCommitUncertainError("music commit outcome unknown") from exc
                committed = True
            finally:
                if not committed and trans.is_active:
                    await trans.rollback()

    async def held(self, unit: str) -> Held | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(MUSIC_LISTS).where(_L.unit == unit))).first()
        return None if row is None else _held(row)

    async def operation(self, actor: str, operation_id: str) -> OperationRecord | None:
        async with self._engine.connect() as conn:
            return await _find_record(conn, actor, operation_id)

    async def song(self, song_id: str) -> StoredSong | None:
        parsed = _uuid(song_id)
        if parsed is None:
            return None
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(MUSIC_SONGS).where(_S.id == parsed))).first()
        return None if row is None else _song(row)

    async def history(
        self, unit: str, *, after: tuple[datetime, str] | None, limit: int,
    ) -> tuple[StoredSong, ...]:
        query = sa.select(MUSIC_SONGS).where(_S.unit == unit, _S.played_at.isnot(None))
        if after is not None:
            query = query.where(sa.tuple_(_S.played_at, _S.id) < (after[0], UUID(after[1])))
        query = query.order_by(_S.played_at.desc(), _S.id.desc()).limit(limit)
        async with self._engine.connect() as conn:
            return tuple(_song(row) for row in await conn.execute(query))

    async def remember(self, unit: str, tracks: Sequence[FoundTrack]) -> tuple[StoredSong, ...]:
        async with self._engine.begin() as conn:
            await _forget_unheard(conn, unit)
            return tuple([await _remember(conn, unit, track) for track in tracks])

    async def sound(self, song_id: str) -> Sound | None:
        parsed = _uuid(song_id)
        if parsed is None:
            return None
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(MUSIC_SOUNDS).where(_N.song == parsed))).first()
        if row is None:
            return None
        return Sound(key=row.blob_key, sha256=row.sha256, size=int(row.size),
                     levels=bytes(row.levels), sounds_from=row.sounds_from,
                     sounds_to=row.sounds_to)

    async def lately_played(self, unit: str, limit: int) -> tuple[str, ...]:
        query = (sa.select(_S.locator).where(_S.unit == unit, _S.played_at.isnot(None))
                 .order_by(_S.played_at.desc()).limit(limit))
        async with self._engine.connect() as conn:
            return tuple((await conn.execute(query)).scalars())

    async def claim(self, owner: str, lease_seconds: float) -> Work | None:
        free = sa.or_(_W.owner.is_(None), _W.expires < _CLOCK)
        due = (sa.select(_W.kind, _W.subject).where(
                   _W.not_before <= _CLOCK, free, of_units_on(self._engine, _W.unit))
               .order_by(_W.not_before).limit(1).with_for_update(skip_locked=True)
               # Worked out once: as a plain subquery it may run again for each row, and take all.
               .cte("due").prefix_with("MATERIALIZED"))
        lease = sa.func.make_interval(0, 0, 0, 0, 0, 0, lease_seconds)
        stmt = (sa.update(MUSIC_WORK)
                .where(_W.kind == due.c.kind, _W.subject == due.c.subject)
                .values(owner=owner, expires=_CLOCK + lease, attempts=_W.attempts + 1)
                .returning(MUSIC_WORK))
        async with self._engine.begin() as conn:
            row = (await conn.execute(stmt)).first()
        return None if row is None else _work(row)

    def _held_by(self, work: Work) -> sa.ColumnElement[bool]:
        return sa.and_(_W.kind == work.kind, _W.subject == work.subject, _W.owner == work.owner)

    async def finish(self, work: Work) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(MUSIC_WORK).where(self._held_by(work)))

    async def later(self, work: Work, delay_seconds: float) -> None:
        wait = sa.func.make_interval(0, 0, 0, 0, 0, 0, delay_seconds)
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(MUSIC_WORK).where(self._held_by(work)).values(
                owner=None, expires=None, not_before=_CLOCK + wait,
                failing_since=sa.func.coalesce(_W.failing_since, _CLOCK)))

    async def keep_sound(self, work: Work, sound: Sound) -> bool:
        unit = work.unit or ""
        async with self._engine.begin() as conn:
            row = (await conn.execute(sa.select(MUSIC_LISTS).where(_L.unit == unit)
                                      .with_for_update())).first()
            gone = await conn.execute(sa.delete(MUSIC_WORK).where(self._held_by(work)))
            if gone.rowcount == 0:
                return False
            if row is None or work.subject not in tracks(_held(row).music):
                # Released while it was fetched: its bytes go the way of a released sound.
                await conn.execute(_due_work("drop", sound.key, unit).on_conflict_do_nothing())
                return True
            await conn.execute(pg_insert(MUSIC_SOUNDS).values(
                song=UUID(work.subject), blob_key=sound.key, sha256=sound.sha256,
                size=sound.size, levels=sound.levels, sounds_from=sound.sounds_from,
                sounds_to=sound.sounds_to,
            ).on_conflict_do_nothing(index_elements=["song"]))
            await publish(conn, _notice(unit, "songs"))
        return True

    async def look_ahead(self, unit: str, songs: Sequence[str]) -> None:
        async with self._engine.begin() as conn:
            for song in songs:
                await conn.execute(
                    _due_work("sound", song, unit, AHEAD).on_conflict_do_nothing())

    async def made_since(self, moment: datetime) -> bool:
        async with self._engine.connect() as conn:
            made = await conn.execute(sa.select(sa.literal(1)).where(_N.made_at > moment).limit(1))
            return made.first() is not None

    async def key_in_use(self, key: str) -> bool:
        async with self._engine.connect() as conn:
            return bool(await held_elsewhere(conn, [key]))

"""The files people sent, read from the message record in Postgres: searched within the rooms of a
clearance, which is asked again about each message that was found. It takes no lock."""

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.gallery_notices import text_array
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.sent_media import (
    BLOB,
    CARRIED,
    LISTED,
    POSITION,
    is_a_file,
    is_readable,
    newest_edit,
    readable_messages,
)
from nora.media.domain.attachments import (
    FileKey,
    FilePage,
    FilePlace,
    FileScope,
    Room,
    SentFile,
)
from nora.media.domain.carried import still_carried

T = TypeVar("T")

_M = MESSAGES.c
#: How a message is registered: under this, and a digest.
_ITEM = "item:"
#: From its sixth use on a connection Postgres would plan for any reader, and read every message.
OWN_PLAN = sa.text("SET LOCAL plan_cache_mode = force_custom_plan")


_ORDER = (_M.ts.desc(), _M.graph_id, POSITION)


def _files(kind: sa.ColumnElement[bool], *which: sa.ColumnElement[bool]) -> sa.Select[Any]:
    """One row for each file of `kind` of these messages, and for each that is unreadable."""
    readable = is_readable()
    return sa.select(
        _M.id, _M.graph_id, _M.unit, _M.platform, _M.conversation_id, _M.conversation_type, _M.ts,
        _M.person_id, _M.origin_room, _M.lineage, BLOB, POSITION,
        sa.func.jsonb_array_length(LISTED).label("held"),
        readable.label("readable"), _M.raw_json.label("original"), newest_edit().label("edit"),
    ).select_from(MESSAGES.join(CARRIED, sa.true())).where(
        *readable_messages(), sa.or_(kind, ~readable), *which)


def admitted(
    scope: FileScope, kind: sa.ColumnElement[bool], limit: int, *which: sa.ColumnElement[bool],
) -> sa.Select[Any]:
    """The first `limit` rows of `kind` that `scope` admits, in the order of a page."""
    # The first of each room, each along its own index, then the first of those.
    rooms = sorted({(r.platform, r.conversation_id, r.unit, kind_of)
                    for kind_of, held in (("group", scope.groups()), ("dm", scope.chats()))
                    for r in held})
    room = sa.func.unnest(*(text_array([r[i] for r in rooms]) for i in range(4))).table_valued(
        "platform", "conversation_id", "unit", "kind").render_derived(name="room")
    first = _files(
        kind, _M.conversation_type == room.c.kind, _M.platform == room.c.platform,
        _M.conversation_id == room.c.conversation_id, _M.unit == room.c.unit,
        *((_M.graph_id != sa.all_(text_array(sorted(scope.closed))),) if scope.closed else ()),
        *which,
    ).order_by(*_ORDER).limit(limit).lateral()
    found = sa.select(first).select_from(room.join(first, sa.true())).subquery("found")
    return sa.select(found).order_by(
        found.c.ts.desc(), found.c.graph_id, found.c.position).limit(limit)


def after_place(after: FilePlace) -> tuple[sa.ColumnElement[bool], ...]:
    """What comes after the last row of a page."""
    return (_M.ts <= after.sent_ms, sa.or_(
        _M.ts < after.sent_ms,
        sa.tuple_(_M.graph_id, POSITION) > sa.tuple_(
            sa.literal(_ITEM + after.key.message), sa.literal(after.key.position))))


def the_file(key: FileKey) -> tuple[sa.ColumnElement[bool], ...]:
    return _M.graph_id == _ITEM + key.message, sa.literal(key.position) == POSITION


def of_these(messages: Collection[str]) -> sa.ColumnElement[bool]:
    """The files of these messages, each named as in a `FileKey`."""
    return _M.graph_id == sa.any_(text_array(sorted(_ITEM + one for one in messages)))


def _key(row: Any) -> FileKey:
    return FileKey(row.graph_id.removeprefix(_ITEM), row.position)


def place_of(row: Any) -> FilePlace:
    return FilePlace(row.unit, row.ts, _key(row))


def told_file(scope: FileScope, row: Any) -> tuple[SentFile | None, bool]:
    """The file of one row, or None when it is not to be shown; and whether that is settled."""
    if not scope.permits(row.unit, row.lineage, origin=row.origin_room, record=row.graph_id):
        return None, True
    if not row.readable:
        return None, False
    if row.edit is not None:
        kept = still_carried(row.platform, row.original, row.edit,
                             held=row.held, position=row.position)
        if not kept:
            return None, kept is not None
    blob, group = row.blob, row.conversation_type == "group"
    name = blob.get("filename")
    try:
        return SentFile(
            key=_key(row), row=row.id, sent_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
            sender=row.person_id,
            room=Room(row.platform, row.conversation_id, row.unit) if group else None,
            sha256=blob["sha256"], media_type=str(blob.get("media_type") or ""),
            size=int(blob.get("size") or 0), name=name if isinstance(name, str) else None,
        ), True
    except (OverflowError, TypeError, ValueError, OSError):  # A size or a clock that is none.
        return None, False


class ToldPage(Generic[T]):
    """The first `limit` rows after a place, taken from a walk that is read until it `goes_on` no
    more. One that `tell` leaves out for good is passed over, so that neither the length of a page
    nor its cursor says that it is there; one that cannot be settled has its place."""

    def __init__(
        self, tell: Callable[[Any], tuple[T | None, bool]], *, after: FilePlace | None, limit: int,
    ) -> None:
        self._tell, self._limit = tell, limit
        self._told: list[T | None] = []
        self._last, self._full, self._settled = after, False, True
        #: Where the walk stands, and whether there may be more to read from there.
        self.at, self.goes_on = after, True

    def take(self, rows: Sequence[Any]) -> None:
        """What was read from `at`: one more than the limit, or fewer at the end."""
        self.goes_on = len(rows) > self._limit
        for row in rows:
            one, known = self._tell(row)
            if one is None and known:
                continue
            if len(self._told) == self._limit:
                self._full, self.goes_on = True, False
                return
            self._told.append(one)
            self._last, self._settled = place_of(row), self._settled and known
        if rows:
            self.at = place_of(rows[-1])

    @property
    def told(self) -> tuple[tuple[T, ...], FilePlace | None, bool]:
        """The page, where the next one starts and whether all of it is settled."""
        return (tuple(one for one in self._told if one is not None),
                self._last if self._full else None, self._settled)


class SqlAttachments:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def page(self, scope: FileScope, *, after: FilePlace | None, limit: int) -> FilePage:
        page = ToldPage(functools.partial(told_file, scope), after=after, limit=limit)
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            while page.goes_on:
                page.take((await conn.execute(admitted(
                    scope, is_a_file(), limit + 1,
                    *(after_place(page.at) if page.at else ())))).all())
        return FilePage(*page.told)

    async def file(self, scope: FileScope, key: FileKey) -> SentFile | None:
        async with self._engine.connect() as conn:
            await conn.execute(OWN_PLAN)
            row = (await conn.execute(admitted(
                scope, is_a_file(), 1, *the_file(key)))).one_or_none()
        return None if row is None else told_file(scope, row)[0]

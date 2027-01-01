"""Asks every reader of the graph two things, in whatever world a test has made.

*Do rows that are kept back change anything?* Before a read each row of the graph is copied into
a room that nobody is in. Whatever the test says of the answer must hold beside them.

*Did SQL lose a row that may be told?* What a reader finds is asked twice: as it is, and with the
rule of rooms in SQL switched off, so that Clearance alone decides. Both answers must be one.
"""

from __future__ import annotations

import sys
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.graph_time_schema import row_key
from nora.infra.sql.schema import METADATA
from nora.memory.adapters import (
    query_engine,
    query_engine_find,
    query_engine_holdings,
    query_engine_readable,
)
from nora.memory.adapters.query_engine_rows import ROUTED

_CLOSED = "signal:a-room-of-nobody-here"
_SWITCH = "nora.every_room"
_OFF = sa.func.coalesce(sa.func.current_setting(_SWITCH, True), "") == "on"

#: What a row names of other rows: a copy names their copies, so that it hangs on none that is open.
_BY_NUMBER = ("message_id", "first_id", "last_id", "target_message_id", "delivered_message_id")
_BY_ID = ("act_id", "claim_id", "intention_id", "witness_id", "handoff_note_id", "replaces")
_UNIQUE = """
    SELECT t.relname, array_agg(a.attname ORDER BY a.attnum), array_agg(y.typname ORDER BY a.attnum)
    FROM pg_index i JOIN pg_class t ON t.oid = i.indrelid
    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(i.indkey)
    JOIN pg_type y ON y.oid = a.atttypid
    WHERE i.indisunique AND t.relnamespace = 'public'::regnamespace
    GROUP BY t.relname, i.indexrelid"""
_REGISTERED = """
    INSERT INTO registry SELECT (jsonb_populate_record(NULL::registry, to_jsonb(r)
        || jsonb_build_object('id', r.id || '~'))).* FROM registry r
    WHERE r.id NOT LIKE '%~' AND r.kind <> 'entity'
        AND NOT EXISTS (SELECT FROM registry h WHERE h.id = r.id || '~' AND h.unit = r.unit)
    ON CONFLICT DO NOTHING"""


def _copy(table: sa.Table, unique: list[dict[str, str]], *, led_to: bool = False) -> str:
    """Copies each row of `table` into the closed room; with `led_to` it leads to open rows."""
    key, tail = row_key(table).name, "+~" if led_to else "~"
    new = {key: f"r.{key} || '{tail}'", "origin_room": f"'{_CLOSED}'",
           "lineage": f"jsonb_build_array(jsonb_build_array('message', '{_CLOSED}', NULL))"}
    if table is GRAPH_SEARCH:
        new["lineage_room"] = f"nora_graph_lineage_room({new['lineage']})"
    if "conversation_id" in table.c:
        platform, _, room = _CLOSED.partition(":")
        new |= {"platform": f"'{platform}'", "conversation_id": f"'{room}'"}
    new |= {name: f"r.{name} + 10000000" for name in _BY_NUMBER if name in table.c}
    new |= {name: f"r.{name} || '~'" for name in _BY_ID if name in table.c}
    if table.name == "graph_deed" and led_to:
        del new["intention_id"]
    if table.name == "edge":
        for end in ("src_id",) if led_to else ("src_id", "dst_id"):
            new[end] = (f"CASE WHEN EXISTS (SELECT FROM registry g WHERE g.unit = r.unit AND "
                        f"g.id = r.{end} || '~') THEN r.{end} || '~' ELSE r.{end} END")
    for columns in unique:
        free = {name: kind for name, kind in columns.items() if name != "unit"
                and kind in ("text", "varchar", "int4", "int8", "uuid")}
        if free and not {n for n, value in new.items() if value.startswith("r.")} & columns.keys():
            name, kind = free.popitem()
            new[name] = "gen_random_uuid()" if kind == "uuid" else (
                f"r.{name} + 10000000" if "int" in kind else f"r.{name} || '~'")
    # A talk holds only what was said in its room, but a note may rest on what was said in others.
    some = ("EXISTS (SELECT FROM claim c WHERE c.unit = r.unit AND c.id = r.src_id) AND "
            if led_to and table.name == "edge" else "")
    planes = ", ".join(f"'{name}', {value}" for name, value in new.items())
    return (f"INSERT INTO {table.name} SELECT (jsonb_populate_record(NULL::{table.name}, "  # noqa: S608
            f"to_jsonb(r) || jsonb_build_object({planes}))).* FROM {table.name} r "
            f"WHERE {some}r.{key} NOT LIKE '%~' AND NOT EXISTS (SELECT FROM {table.name} h "
            f"WHERE h.{key} = r.{key} || '{tail}') ON CONFLICT DO NOTHING")


_copies: list[str] = []


async def copy_into_a_closed_room(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        if not _copies:
            unique: dict[str, list[dict[str, str]]] = defaultdict(list)
            for table, columns, kinds in await conn.execute(sa.text(_UNIQUE)):
                unique[table].append(dict(zip(columns, kinds, strict=True)))
            _copies.extend(_copy(METADATA.tables[name], unique[name])
                           for name in (*ROUTED, GRAPH_SEARCH.name) if name != "entity")
            _copies.extend(_copy(METADATA.tables[name], unique[name], led_to=True)
                           for name in ("edge", "graph_deed"))
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for statement in (_REGISTERED, *_copies):
            await conn.execute(sa.text(statement))


#: Readers that select nothing closed, each with its reason. What is asked for by known ids has no
#: rule in SQL that could lose one.
NOTHING_CLOSED = {
    "pass_anchors._earlier_verdicts": "the verdicts of the ids that the pass was given",
    "query_engine_session.anchor_keys": "the open intentions of the rooms that are named",
    "review_anchors.review_anchors": "a review reads for the unit, and nobody is shown it",
    "review_anchors._review_page": "a review reads for the unit, and nobody is shown it",
}


class Watched:
    """What the readers of one test were asked."""

    def __init__(self) -> None:
        #: By reader, how many candidates it met that may not be told where it reads.
        self.closed: Counter[str] = Counter()
        self.by_id: set[str] = set()

    def met(self, reader: str) -> None:
        """That the test asked this reader, and that there was something to keep back."""
        asked = self.by_id | self.closed.keys()
        assert reader in asked, f"{reader} is not asked in this test, but {sorted(asked)}"
        assert reader in NOTHING_CLOSED.keys() | self.by_id or self.closed[reader], (
            f"{reader} met nothing in this test that is kept back")

    def watch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        find, rule = query_engine_find.find, query_engine_readable.in_open_rooms
        by_room, snapshot = query_engine_readable.readable_by_room, query_engine._read_snapshot

        @asynccontextmanager
        async def beside_copies(
            engine: AsyncEngine, transaction: AsyncConnection | None = None, **how: Any,
        ) -> AsyncIterator[AsyncConnection]:
            if transaction is None:
                await copy_into_a_closed_room(engine)
            async with snapshot(engine, transaction, **how) as conn:
                yield conn

        async def twice(read: Any, rows: Any, places: int | None, **how: Any) -> Any:
            frame = sys._getframe(1)
            reader = f"{frame.f_globals['__name__'].rpartition('.')[2]}.{frame.f_code.co_name}"
            found = await find(read, rows, places, **how)
            if isinstance(rows, tuple):
                self.by_id.add(reader)
            if found.status == "unavailable" or isinstance(rows, tuple):
                return found
            missed = read._links_missed
            await self._switch(read, "on")
            try:
                every = await find(read, rows, places, **how)
                self.closed[reader] += await self._refused(read, rows)
            finally:
                read._links_missed = missed
                await self._switch(read, "")
            assert [row.graph_id for row in every.values] == [
                row.graph_id for row in found.values], f"{reader} lost a row that may be told"
            assert (every.status, every.stop) == (found.status, found.stop), reader
            return found

        def each_room(table: sa.Table, unit: Any, rooms: Any, roomless: bool) -> Any:
            room, there = table.c.origin_room, query_engine_readable._there(table, unit)
            return [*by_room(table, unit, rooms, roomless),
                    (*there, _OFF, room.is_not(None) & room.not_in(list(rooms)))]

        monkeypatch.setattr(query_engine, "_read_snapshot", beside_copies)
        monkeypatch.setattr(query_engine_readable, "in_open_rooms",
                            lambda *asked, **more: sa.or_(rule(*asked, **more), _OFF))
        for name, module in list(sys.modules.items()):
            if name.startswith("nora.memory.adapters.") and module is not query_engine_find:
                for known, seen in (("find", (find, twice)), ("readable_by_room",
                                                              (by_room, each_room))):
                    if getattr(module, known, None) is seen[0]:
                        monkeypatch.setattr(module, known, seen[1])
        query_engine_holdings._candidates.cache_clear()

    async def _switch(self, read: Any, to: str) -> None:
        await read._conn.execute(sa.select(sa.func.set_config(_SWITCH, to, True)))

    async def _refused(self, read: Any, rows: Any) -> int:
        many = 1_000
        met = (await read._conn.execute(rows.limit(many), {query_engine_find.TAKEN.key: many})
               if isinstance(rows, sa.SelectBase) else await rows(0, many))
        met = [(one[0], query_engine_find._held_by(one)) for one in met]
        open_ = {row.graph_id for row, _ in await read._open(
            tuple({key for key, _ in met}), "structure")}
        links = await read._carried(tuple({link for _, held in met for link in held}))
        return sum(key not in open_ or not links.issuperset(held) for key, held in met)


@contextmanager
def watched(monkeypatch: pytest.MonkeyPatch) -> Iterator[Watched]:
    what = Watched()
    what.watch(monkeypatch)
    try:
        yield what
    finally:  # Its text says that the rule can be switched off.
        query_engine_holdings._candidates.cache_clear()

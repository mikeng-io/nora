"""Asks every reader of the graph again, in whatever world a test has made. Its whole answer is the
same with and without copies of each row that are kept back (`KEPT_BACK`), and with SQL's rule of
rooms switched off. Where rows cannot be opened, have no content, or nobody can say who may be told
them, it fails or says that something is missing. And every table its statement goes through is
named by the candidate, or stands in `THROUGH` with the reason why not."""

from __future__ import annotations

import asyncio
import inspect
import sys
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from copy import copy
from dataclasses import replace
from types import MappingProxyType
from typing import Any, NamedTuple

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import visitors

from nora.domain.clearance import Clearance
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.graph_time_schema import row_key
from nora.infra.sql.schema import METADATA
from nora.memory.adapters import (
    query_engine,
    query_engine_find,
    query_engine_holdings,
    query_engine_readable,
)
from nora.memory.adapters.query_engine_rows import ROUTED, GraphReadError
from nora.memory.adapters.query_engine_session import SqlGraphRead

_CLOSED, _TOLD_OF = "signal:a-room-of-nobody-here", "signal:a-room-that-is-told-of"
_CHAT, _ELSEWHERE = "signal:a-chat-of-somebody-else", "a-unit-of-others"
_SWITCH = "nora.every_room"
_OFF = sa.func.coalesce(sa.func.current_setting(_SWITCH, True), "") == "on"


class Kind(NamedTuple):
    """One way in which a row is kept back."""

    tail: str
    #: Where the copy is from, or where its own row is from; and what it rests on besides.
    room: str | None = None
    sources: str = "[[\"message\", null, \"{room}\"]]"
    planes: Mapping[str, str] = MappingProxyType({})
    only: tuple[str, ...] = ()


KEPT_BACK = {
    "said in a room that is closed": Kind("~r", _CLOSED),
    # Where the unit tells across its rooms, and no more is known of it than that it is from one.
    "kept in a room whose words alone are told": Kind(
        "~t", _TOLD_OF, '{{"row": [["message", null, "{room}"]]}}'),
    "said in somebody else's private chat": Kind(
        "~c", _CHAT, planes={"conversation_type": "'dm'"}),
    "of another unit, and of the same name there": Kind("", planes={"unit": f"'{_ELSEWHERE}'"}),
    "hidden": Kind("~h", planes={"state": "'hidden'", "hidden_at": "1"},
                   only=("claim", "messages", GRAPH_SEARCH.name)),
    "forgotten": Kind("~f"),
    # Nobody could look who that is, but it is closed whoever they are.
    "closed, and of an acquaintance besides": Kind(
        "~a", _CLOSED, '[["acquaintance", "somebody", null], ["message", null, "{room}"]]'),
}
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


def _own(table: sa.Table, row: str = "r") -> str:
    """Whether a row is the test's, and no copy."""
    return f"{row}.{row_key(table).name} NOT LIKE '%~%' AND {row}.unit <> '{_ELSEWHERE}'"


def _copied(kind: Kind, end: str) -> str:
    """Whether the row that `end` names has a copy of this `kind`."""
    return (f"EXISTS (SELECT FROM registry g WHERE g.unit = r.unit AND g.id = {end} "
            f"AND g.kind <> 'entity' AND (cardinality(ARRAY{list(kind.only)!r}::text[]) = 0 "
            f"OR g.table_name = ANY(ARRAY{list(kind.only)!r}::text[])))")


def _copy(
    table: sa.Table, unique: list[dict[str, str]], number: int, kind: Kind, *, led_to: bool = False,
) -> str:
    """Copies each row of `table` in one way; with `led_to` it leads to rows that are open."""
    key, tail = row_key(table).name, f"+{kind.tail}" if led_to else kind.tail
    new = {key: f"r.{key} || '{tail}'"}
    if kind.room is not None:
        platform, _, room = kind.room.partition(":")
        new |= {"origin_room": f"'{kind.room}'",
                "lineage": f"'{kind.sources.format(room=kind.room)}'::jsonb"}
        if table is GRAPH_SEARCH:
            new["lineage_room"] = f"nora_graph_lineage_room({new['lineage']})"
        if "conversation_id" in table.c:
            new |= {"platform": f"'{platform}'", "conversation_id": f"'{room}'"}
    new |= {name: value for name, value in kind.planes.items() if name in table.c
            and not (name == "state" and table.name == "messages")}
    far = 10_000_000 * (number + 1)
    new |= {name: f"r.{name} + {far}" for name in _BY_NUMBER if name in table.c}
    new |= {name: f"r.{name} || '{kind.tail or '~u'}'" for name in _BY_ID if name in table.c
            and (kind.tail or name == "replaces")}
    if table.name == "graph_deed" and led_to:
        del new["intention_id"]
    if table.name == "edge" and kind.tail:
        for end in ("src_id",) if led_to else ("src_id", "dst_id"):
            new[end] = (f"CASE WHEN {_copied(kind, f'r.{end}')} THEN r.{end} || '{kind.tail}' "
                        f"ELSE r.{end} END")
    for columns in unique:
        free = {name: kind_ for name, kind_ in columns.items() if name != "unit"
                and kind_ in ("text", "varchar", "int4", "int8", "uuid")}
        fixed = {name for name, value in new.items() if value.startswith("r.") or name == "unit"}
        if free and not fixed & columns.keys():
            name, type_ = free.popitem()
            new[name] = "gen_random_uuid()" if type_ == "uuid" else (
                f"r.{name} + {far}" if "int" in type_ else f"r.{name} || '{kind.tail or '~u'}'")
    some = [_own(table)]
    if led_to and table.name == "edge" and kind.room is not None:
        # A talk holds only what was said in its room, but a note may rest on what was elsewhere.
        some.append("EXISTS (SELECT FROM claim c WHERE c.unit = r.unit AND c.id = r.src_id)")
    if kind.only and table is GRAPH_SEARCH:
        some.append(f"r.table_name = ANY(ARRAY{list(kind.only)!r})")
    planes = ", ".join(f"'{name}', {value}" for name, value in new.items())
    return (f"INSERT INTO {table.name} SELECT (jsonb_populate_record(NULL::{table}, "  # noqa: S608
            f"to_jsonb(r) || jsonb_build_object({planes}))).* FROM {table.name} r "
            f"WHERE {' AND '.join(some)} ON CONFLICT DO NOTHING")


def _registered(kind: Kind, tail: str) -> str:
    """Who is known to a unit, its rooms and people, are the same with copies and without."""
    unit = kind.planes.get("unit", "r.unit")
    ends = f"{_copied(kind, 'r.id')} AND " if kind.tail else ""
    return (f"INSERT INTO registry SELECT (jsonb_populate_record(NULL::registry, "  # noqa: S608
            f"to_jsonb(r) || jsonb_build_object('id', r.id || '{tail}', 'unit', {unit}))).* "
            f"FROM registry r WHERE {ends}{_own(REGISTRY)} ON CONFLICT DO NOTHING")


_FORGET = """
    INSERT INTO forget_request
    SELECT (jsonb_populate_record(NULL::forget_request, jsonb_build_object(
        'id', 987654321 + row_number() OVER (), 'graph_id', 'forgotten~f' || r.unit,
        'unit', r.unit, 'state', 'live', 'exposure', 'operator', 'basis', 'observed',
        'identities', jsonb_build_array(), 'lineage', jsonb_build_object(), 'asserted_at', now(),
        'writer', 'a-test', 'author', 'somebody', 'delete_now', false, 'kind', 'item',
        'blocked', jsonb_build_array(),
        'targets', jsonb_agg(r.id)))).*
    FROM registry r WHERE r.id LIKE '%~f' GROUP BY r.unit"""
_copies: list[str] = []
_TABLES = (*ROUTED, GRAPH_SEARCH.name)


async def _keep_back(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        if not _copies:
            unique: dict[str, list[dict[str, str]]] = defaultdict(list)
            for table, columns, kinds in await conn.execute(sa.text(_UNIQUE)):
                unique[table].append(dict(zip(columns, kinds, strict=True)))
            for number, kind in enumerate(KEPT_BACK.values()):
                led = ("edge", "graph_deed") if kind.tail and not kind.only else ()
                _copies.extend((_registered(kind, kind.tail),
                                *((_registered(kind, f"+{kind.tail}"),) if led else ())))
                _copies.extend(_copy(METADATA.tables[name], unique[name], number, kind)
                               for name in kind.only or _TABLES if name != "entity")
                _copies.extend(_copy(METADATA.tables[name], unique[name], number, kind, led_to=True)
                               for name in led)
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for statement in (*_copies, _FORGET):
            await conn.execute(sa.text(statement))


async def _take_away(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for name in (*_TABLES, "registry"):
            table = METADATA.tables[name]
            await conn.execute(sa.text(f"DELETE FROM {name} r WHERE NOT ({_own(table)})"))  # noqa: S608


#: Readers that select nothing closed, each with its reason. What is asked for by known ids has no
#: rule in SQL that could lose one.
NOTHING_CLOSED = {
    "pass_anchors._earlier_verdicts": "the verdicts of the ids that the pass was given",
    "review_anchors.review_anchors": "a review reads for the unit, and nobody is shown it",
    "review_anchors._review_page": "a review reads for the unit, and nobody is shown it",
}
_GIVEN = "what of it is meant was admitted before, and is given by its id"
_KEEPS = "what keeps a matter open is asked wider than who may see it, and judged where it is shown"
_LESSON = "code's own work on the unit, shown to nobody: what was forgotten is left out of it"
#: The tables that a statement goes through and its candidates do not name, each with its reason.
THROUGH: dict[str, dict[str, str]] = {
    "query_engine_member.anchor_candidates": dict.fromkeys(("edge", "intention"), _KEEPS),
    "pass_anchors._matters": dict.fromkeys(("edge", "intention", "forget_request"), _KEEPS),
    "query_engine_holdings.note_ids": {"claim": "the line is opened with both its ends"},
    "query_engine_matches.claim_seeds": {"entity": _GIVEN},
    "query_engine_matches.time_matches": dict.fromkeys(
        ("presence_stays", "presence_trips", "rollup_colocation", "rollup_outing"),
        "the same row by its own table, for the days it lasted"),
    "query_engine_member.newest_media": {"messages": "a picture is closed with its message"},
    "query_engine_skills.grounded_skills": {
        "edge": "the rows that the skill cites are named, each by every version of it"},
    "review_anchors.review_anchors": dict.fromkeys(("edge", "forget_request"), _LESSON),
    "review_anchors._review_page": dict.fromkeys(
        ("claim", "edge", "forget_request", "intention"), _LESSON),
    "subject_claims._evidence": dict.fromkeys(
        ("message_delete", "message_edit"), "goes with its message, and only leaves words out"),
}


class Watched:
    """What the readers of one test were asked."""

    def __init__(self, readers: tuple[str, ...]) -> None:
        self._readers = readers
        #: By reader, how many candidates it met that may not be told where it reads.
        self.closed: Counter[str] = Counter()
        self.by_id: set[str] = set()
        self.compared: set[str] = set()
        #: By connection, one that sees the same world without the copies.
        self._without: dict[Any, AsyncConnection] = {}
        self._one_at_a_time, self._comparing = asyncio.Lock(), False
        #: Told at the end, for a reader may take a fault for a read that failed.
        self._wrong: list[str] = []

    def right(self) -> None:
        assert not self._wrong, "\n".join(dict.fromkeys(self._wrong))

    def met(self, reader: str) -> None:
        """That the test asked this reader, and that there was something to keep back."""
        asked = self.by_id | self.closed.keys() | self.compared
        assert reader in asked, f"{reader} is not asked in this test, but {sorted(asked)}"
        assert reader in self.compared, f"{reader} was asked in one world only"
        assert reader in NOTHING_CLOSED.keys() | self.by_id or self.closed[reader], (
            f"{reader} met nothing in this test that is kept back")

    def watch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        find, rule = query_engine_find.find, query_engine_readable.in_open_rooms
        by_room, snapshot = query_engine_readable.readable_by_room, query_engine._read_snapshot

        @asynccontextmanager
        async def beside_copies(
            engine: AsyncEngine, transaction: AsyncConnection | None = None, **how: Any,
        ) -> AsyncIterator[AsyncConnection]:
            if transaction is not None or self._without:
                async with snapshot(engine, transaction, **how) as conn:
                    yield conn
                return
            async with engine.connect() as raw:
                plain = await raw.execution_options(isolation_level="REPEATABLE READ")
                async with plain.begin():
                    await plain.execute(sa.select(sa.func.pg_current_snapshot()))
                    try:
                        await _keep_back(engine)
                    except sa.exc.SQLAlchemyError as exc:
                        pytest.fail(f"no copies could be made: {exc}")
                    try:
                        async with snapshot(engine, transaction, **how) as conn:
                            self._without[conn] = plain
                            yield conn
                    finally:
                        self._without.clear()
                        await _take_away(engine)

        async def twice(read: Any, rows: Any, places: int | None, **how: Any) -> Any:
            frame = sys._getframe(1)
            reader = f"{frame.f_globals['__name__'].rpartition('.')[2]}.{frame.f_code.co_name}"
            found = await find(read, rows, places, **how)
            if isinstance(rows, tuple):
                self.by_id.add(reader)
            ended = _ended(found)
            if self._comparing or ended.status == "unavailable" or isinstance(rows, tuple):
                return found
            if isinstance(rows, sa.SelectBase):
                await self._names(read, reader, rows)
            kept = dict(read.__dict__)
            await self._switch(read, "on")
            try:
                every = _ended(await find(read, rows, places, **how))
                self.closed[reader] += await self._refused(read, rows)
            finally:
                await self._switch(read, "")
                read.__dict__.update(kept)
            if (_ids(every), every.status, every.stop) != (_ids(ended), ended.status, ended.stop):
                self._wrong.append(f"{reader} lost a row that may be told:\n{every}\n{ended}")
            return found

        def each_room(table: sa.Table, unit: Any, rooms: Any, roomless: bool) -> Any:
            room, there = table.c.origin_room, query_engine_readable._there(table, unit)
            return [*by_room(table, unit, rooms, roomless),
                    (*there, _OFF, room.is_not(None) & room.not_in(list(rooms)))]

        monkeypatch.setattr(query_engine, "_read_snapshot", beside_copies)
        monkeypatch.setattr(query_engine_readable, "in_open_rooms",
                            lambda *asked, **more: sa.or_(rule(*asked, **more), _OFF))
        instead = {"find": (find, twice), "readable_by_room": (by_room, each_room)}
        for reader in self._readers:
            module, name = reader.split(".")
            held = sys.modules[f"nora.memory.adapters.{module}"]
            owner = held if getattr(getattr(held, name, None), "__module__", "") == (
                held.__name__) else next(
                one for one in vars(held).values() if isinstance(one, type)
                and one.__module__ == held.__name__ and name in vars(one))
            real = vars(owner)[name]
            if owner is held:
                instead[name] = real, self._in_both_worlds(reader, real)
            monkeypatch.setattr(owner, name, self._in_both_worlds(reader, real))
        for name, module in list(sys.modules.items()):
            if name.startswith(("nora.memory.", "tests.")) and module is not query_engine_find:
                for known, (was, now) in instead.items():
                    if getattr(module, known, None) is was:
                        monkeypatch.setattr(module, known, now)
        query_engine_holdings._candidates.cache_clear()

    def _in_both_worlds(self, reader: str, real: Callable[..., Any]) -> Callable[..., Any]:
        """`real`, asked besides with what is kept back and without, for one and the same answer."""
        if inspect.isasyncgenfunction(real):
            async def rows(*args: Any, **how: Any) -> AsyncIterator[Any]:
                async def every(*args: Any, **how: Any) -> list[Any]:
                    return [row async for row in real(*args, **how)]

                await self._compare(reader, every, args, how)
                async for row in real(*args, **how):
                    yield row

            return rows

        async def asked(*args: Any, **how: Any) -> Any:
            await self._compare(reader, real, args, how)
            return await real(*args, **how)

        return asked

    async def _compare(
        self, reader: str, real: Callable[..., Any], args: tuple[Any, ...], how: dict[str, Any],
    ) -> None:
        read = args[0] if isinstance(args[0], SqlGraphRead) else getattr(args[0], "_read", None)
        plain = self._without.get(getattr(read, "_conn", None))
        if self._comparing or plain is None:
            return
        async with self._one_at_a_time:
            self._comparing = True
            try:
                beside = await _answer(real, args, how, read, read._conn)
                alone = await _answer(real, args, how, read, plain)
                for lost in ("every row", "its content", "who may see it"):
                    asked, said = await _answer_without(lost, real, args, how, read)
                    # What only the read says counts where somebody asks it: for no page does one.
                    told = not hasattr(read, "scope") or reader.startswith("subject_claims.")
                    if asked and not (_says_so(said) or (told and said[1])):
                        self._wrong.append(f"{reader} says not that {lost} was unread: {said}")
            finally:
                self._comparing = False
        if beside != alone:
            self._wrong.append(f"{reader} answers otherwise beside what is kept back:\n"
                               f"  beside {beside}\n  alone  {alone}")
        self.compared.add(reader)

    async def _switch(self, read: Any, to: str) -> None:
        await read._conn.execute(sa.select(sa.func.set_config(_SWITCH, to, True)))

    async def _names(self, read: Any, reader: str, rows: Any) -> None:
        """Each candidate names what it was reached by, or it is said why it need not."""
        many = {query_engine_find.TAKEN.key: 50}
        met = (await read._conn.execute(rows.limit(50), many)).all()
        own = set(await read._conn.scalars(sa.select(REGISTRY.c.table_name).where(
            REGISTRY.c.unit == read.unit, REGISTRY.c.id.in_([one[0] for one in met])))) | {
            column.table.name for part in getattr(rows, "selects", (rows,))
            for column in part.selected_columns[0].proxy_set
            if isinstance(getattr(column, "table", None), sa.Table)}
        met_on_the_way = {table.name for table in visitors.iterate(rows)
                          if isinstance(table, sa.Table) and table.name in ROUTED}
        said = rows.selected_columns
        named = ({"edge"} if "link" in said else set()) | (
            met_on_the_way - {"edge"} if "rests_on" in said else set())
        unnamed = met_on_the_way - own - named - THROUGH.get(reader, {}).keys()
        if met and unnamed:
            self._wrong.append(
                f"{reader} goes through {sorted(unnamed)}, and no candidate says by which row")

    async def _refused(self, read: Any, rows: Any) -> int:
        many = 1_000
        met = (await read._conn.execute(rows.limit(many), {query_engine_find.TAKEN.key: many})
               if isinstance(rows, sa.SelectBase) else await rows(0, many))
        met = [(one[0], query_engine_find._held_by(one)) for one in met]
        links, rows = await read._open_by(tuple({link for _, held in met for link in held}),
                                          tuple({key for key, _ in met}), "structure")
        open_ = {row.graph_id for row, _ in rows}
        return sum(key not in open_ or not links.issuperset(held) for key, held in met)


def _ended(found: Any) -> Any:
    return getattr(found, "_ended", found)


def _ids(ended: Any) -> list[str]:
    return [getattr(one, "row", one).graph_id for one in ended.values]


def give(read: Any, clearance: Clearance) -> None:
    """Lets an open read ask for readers with another clearance."""
    read._clearance = clearance
    if read._audience is not None:
        read._audience = replace(
            read._audience, scope=replace(read._audience.scope, clearance=clearance))
    if hasattr(read, "scope"):
        read.scope = replace(read.scope, clearance=clearance)


async def _answer(
    real: Callable[..., Any], args: tuple[Any, ...], how: dict[str, Any], read: Any, conn: Any,
) -> Any:
    """What `real` answers on `conn`, or how it fails; nothing stays behind in what it asks."""
    # Its readers are of a unit that tells across its rooms, and nobody knows its acquaintances.
    kept = [(one, dict(one.__dict__)) for one in {id(one): one for one in (args[0], read)}.values()]
    try:
        for one, held in kept:
            one.__dict__.update({name: copy(value) for name, value in held.items()
                                 if isinstance(value, set | dict | list)})
        read._conn, read._reuse = conn, None
        if kept[-1][1]["_reuse"] is not None:
            read.reuse_retrieval_work()
        read.room_sightings = copy(read.room_sightings)
        read.room_sightings._conn = conn
        read.room_sightings.unread, read.room_sightings.not_told = set(), set()
        if (clearance := read._clearance) is not None:
            give(read, replace(clearance, told=clearance.told | {_TOLD_OF},
                               before=replace(clearance.before, unread=True)))
        try:
            said = await real(*args, **how)
        except Exception as exc:  # noqa: BLE001 - how it fails is part of what it says
            said = type(exc), str(exc)
        return _ended(said), read.left_out
    finally:
        for one, held in kept:
            one.__dict__.clear()
            one.__dict__.update(held)


async def _answer_without(
    lost: str, real: Callable[..., Any], args: tuple[Any, ...], how: dict[str, Any], read: Any,
) -> tuple[bool, Any]:
    """What `real` answers where opening rows fails, and whether it opened any."""
    asked = []

    async def fails(ids: tuple[str, ...], projection: str) -> Any:
        if not ids or (lost == "its content" and projection == "structure"):
            return await type(read)._open(read, ids, projection)
        asked.append(ids)
        if lost == "who may see it":
            read._unsure |= set(ids)
            return []
        raise GraphReadError("made_to_fail")

    async def fails_too(links: tuple[str, ...], ids: tuple[str, ...], projection: str) -> Any:
        if lost == "its content" and projection == "structure":
            return await type(read)._open_by(read, links, ids, projection)
        return set(links), await fails(ids, projection)

    kept = dict(read.__dict__)
    read._open, read._open_by = fails, fails_too
    try:
        said = await _answer(real, args, how, read, read._conn)
        return bool(asked), said
    finally:
        read.__dict__.clear()
        read.__dict__.update(kept)


def _says_so(answer: Any) -> bool:
    said, _ = answer
    return any(isinstance(part, type) or getattr(part, "status", "ok") != "ok"
               or getattr(part, "reasons", ()) or getattr(part, "partial", ())
               for part in (said if isinstance(said, tuple) else (said,)))


@contextmanager
def watched(monkeypatch: pytest.MonkeyPatch, readers: tuple[str, ...] = ()) -> Iterator[Watched]:
    what = Watched(readers)
    what.watch(monkeypatch)
    try:
        yield what
    finally:  # Its text says that the rule can be switched off.
        query_engine_holdings._candidates.cache_clear()

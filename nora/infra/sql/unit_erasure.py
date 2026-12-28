# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""Erase a unit and everything held of it, beside the running Nora: found in one read, deleted in
small transactions, each of which stands. Stopped anywhere, the next run goes on from what is left.
What belongs to the unit is declared in `unit_tables`."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from itertools import batched
from types import MappingProxyType
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.managed import OperationJournalState, OperationRecord
from nora.domain.registry_rows import FILE_KINDS
from nora.infra.sql.blob_refs import BLOB_KEY_COLUMNS, NAMES_A_KEY_WHERE
from nora.infra.sql.history import CAPTURE_SETTING, HISTORY_TABLES
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.schema_registry import UNIT_ERASURE
from nora.infra.sql.unit_places import BoundIn, Erasing, Stretch, find_places, names_one
from nora.infra.sql.unit_tables import (
    BY_HASH,
    ECHOES,
    ERASED,
    LOOSENED,
    MADE,
    WHOLE,
    Held,
    written_after,
)

__all__ = ["KIND", "ErasingElsewhereError", "SqlUnitErasure"]

#: The operation that says who erased which unit's key, and when.
KIND = "erase_unit"
_LOCK = "nora.unit_erasure"
#: Rows found by one read, and deleted by one transaction.
_FOUND, _BATCH = 50_000, 1_000
#: How often all tables are gone through before what still comes is called a fault.
_ROUNDS = 4
_TABLES = (*LOOSENED, *ERASED)
_SHA = r"\m([0-9a-f]{64})\M"
#: Where a row names bytes. What was made from them names them too, and goes with them.
_BLOBS = tuple(sorted(one for one in BLOB_KEY_COLUMNS if one[0] not in BY_HASH))


# Before a row goes, Postgres looks in every table that may point at it. These are the large ones it
# would have to read whole for each row, since no index of theirs begins with that key.
_UNSERVED = """
    SELECT DISTINCT p.relname, a.attname FROM pg_constraint c
    JOIN pg_class p ON p.oid = c.conrelid AND p.relpages > 100
    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
    JOIN pg_class parent ON parent.oid = c.confrelid AND parent.relname = ANY(:tables)
    WHERE c.contype = 'f' AND NOT EXISTS (
        SELECT 1 FROM pg_index i, generate_series(0, i.indnkeyatts - 1) k
        WHERE i.indrelid = c.conrelid AND i.indisvalid
          AND (i.indkey::int2[])[0:k] <@ c.conkey AND a.attnum = ANY((i.indkey::int2[])[0:k])
          AND (i.indpred IS NULL
               OR pg_get_expr(i.indpred, i.indrelid) = format('(%I IS NOT NULL)', a.attname)))
    ORDER BY 1, 2"""
_HELPS = "erasing_"

#: Whole settings files that stay, everybody's. A policy.toml of an earlier start goes.
_SETTINGS = {
    "revision_blob": (
        "SELECT sha256 AS id, content AS said FROM revision_blob WHERE sha256 IN (SELECT "
        "content_sha256 FROM config_revision WHERE file IN ('config.toml', 'identity.toml'))"),
    "managed_operation": (
        "SELECT o.id, s.value AS said FROM managed_operation o, jsonb_each_text("
        "CASE jsonb_typeof(o.snapshot->'sources') WHEN 'object' THEN o.snapshot->'sources' "
        "ELSE '{}' END) s"),
}


class ErasingElsewhereError(RuntimeError):
    """Another process is erasing a unit now."""


class SqlUnitErasure:
    def __init__(self, engine: AsyncEngine, bound_in: BoundIn, in_file: str = "") -> None:
        self._engine = engine
        # What a text of policy.toml binds, and the text of the file as it is.
        self._bound_in, self._in_file = bound_in, in_file

    @asynccontextmanager
    async def run_alone(self) -> AsyncIterator[None]:
        """One erasing at a time in the whole installation."""
        async with self._apart() as conn:
            key = sa.func.hashtextextended(_LOCK, 0)
            if not await conn.scalar(sa.select(sa.func.pg_try_advisory_lock(key))):
                raise ErasingElsewhereError
            try:
                yield
            finally:
                await conn.execute(sa.select(sa.func.pg_advisory_unlock(key)))

    async def names_of(self, unit: str) -> Erasing:
        """What names the unit: as an unfinished run kept it, else as the rows say it now."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(UNIT_ERASURE).where(
                UNIT_ERASURE.c.slug == unit))).one_or_none()
            before = None if row is None else Erasing(
                unit, tuple(row.names), tuple(row.rooms), tuple(row.chats), tuple(row.guilds),
                tuple(row.keys), tuple(row.handles), tuple(row.hashes), True,
                tuple(Stretch(tuple(one["place"]), one["since"], one["until"], one["own"])
                      for one in row.stretches), tuple(row.doubled), echoes=dict(row.echoes),
                spelled={tuple(place): tuple(named) for place, named in row.spelled})
            now = await find_places(conn, unit, self._bound_in, self._in_file, before)
            if before is None:
                return now
            taken = int(await conn.scalar(sa.text(
                "SELECT count(*) FROM (SELECT id, unit_id FROM room UNION ALL "
                "SELECT id, unit_id FROM space) place WHERE id::text = ANY(:keys) "
                "AND unit_id::text <> ALL(:keys)",
                ).bindparams(_texts("keys")), {"keys": list(before.keys)}) or 0)
            # A place that was the unit's alone then, and another's records are in it now.
            taken += sum(one[0] == "room" and f"{one[1]}:{one[2]}" in before.rooms
                         for one in now.shared)

        # A run that was stopped long ago may meet a room that came since.
        both: dict[str, Any] = {
            name: tuple(sorted({*getattr(before, name), *getattr(now, name)}))
            for name in ("names", "rooms", "chats", "guilds", "keys", "handles", "doubled")}
        return replace(before, **both, stretches=(*before.stretches, *now.stretches),
                       spelled={**now.spelled, **before.spelled}, revisions=now.revisions,
                       split=now.split,
                       in_force=now.in_force, taken=taken)

    async def may_erase(self) -> bool:
        """Whether this login owns the tables; no other gets past what refuses a deletion."""
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.text(
                "SELECT pg_get_userbyid(relowner) = current_user FROM pg_class "
                "WHERE oid = 'unit_erasure'::regclass")))

    async def is_primary(self, unit: str) -> bool:
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.text(
                "SELECT u.is_primary FROM unit u JOIN resource r USING (id) WHERE r.slug = :unit"),
                {"unit": unit}))

    async def places_in(self, unit: str) -> int:
        """How many rooms and servers nobody has taken out of the unit. A room whose channel is
        gone or whose server was taken away is out of it too."""
        async with self._engine.connect() as conn:
            return int(await conn.scalar(sa.text("""
                WITH there AS (SELECT id FROM resource WHERE state NOT IN ('removed', 'retired')),
                of_it AS (SELECT id FROM resource WHERE kind = 'unit' AND slug = :unit)
                SELECT (SELECT count(*) FROM space s WHERE s.unit_id IN (SELECT id FROM of_it)
                        AND s.id IN (SELECT id FROM there))
                     + (SELECT count(*) FROM room r WHERE r.unit_id IN (SELECT id FROM of_it)
                        AND r.id IN (SELECT id FROM there)
                        AND (r.space_id IS NULL OR r.space_id IN (SELECT id FROM there)))"""),
                {"unit": unit}) or 0)

    async def count(self, erasing: Erasing) -> dict[str, tuple[int, int]]:
        """Per table, the rows and earlier versions that an erasing deletes or changes; only those
        with any. What was made from the unit's own bytes is among them."""
        found = await self._counts(
            erasing, lambda held: held.rows(), lambda held: held.earlier())
        if alone := sorted(await self.files_alone(erasing)):
            async with self._engine.connect() as conn:
                for table in BY_HASH:
                    rows, versions = [int(await conn.scalar(sa.text(
                        f"SELECT count(*) FROM {of}").bindparams(_texts("hashes")),
                        {"hashes": alone}) or 0) if of else 0 for of in _made_of(table)]
                    if rows or versions:
                        found[table] = (rows, versions)
        return found

    async def unclear(self, erasing: Erasing) -> dict[str, int]:
        """Per table, the rows and earlier versions of which nobody can tell whether they are the
        unit's. They are left as they are."""
        # Without a place that another had too, only what says so itself is unclear.
        asked = _TABLES if erasing.stretches or erasing.doubled else tuple(
            table for table, held in ERASED.items() if held.nobody != "false")
        found = await self._counts(
            erasing, lambda held: held.unsure(), lambda held: held.unsure_earlier(), asked)
        return {table: rows + versions for table, (rows, versions) in found.items()}

    async def _counts(
        self, erasing: Erasing, live: Callable[[Held], str], earlier: Callable[[Held], str],
        tables: Iterable[str] = _TABLES,
    ) -> dict[str, tuple[int, int]]:
        found: dict[str, tuple[int, int]] = {}
        async with self._engine.connect() as conn:
            for table in tables:
                # One rule may find what another finds too, and each what no other does.
                rows = await _scalar(conn, f"SELECT count(*) FROM {table} t WHERE " + " OR ".join(
                    f"({live(held)})" for held in _held(table)), erasing)
                versions = 0
                if table in HISTORY_TABLES:
                    versions = await _scalar(
                        conn, "SELECT count(*) FROM row_history h WHERE h.table_name = "
                        f"'{table}' AND (" + " OR ".join(
                            f"({earlier(held)})" for held in _held(table)) + ")", erasing)
                if rows or versions:
                    found[table] = (rows, versions)
        return found

    async def _echoes(self, erasing: Erasing) -> dict[str, int]:
        """Per table, the rows of other units that may repeat what was said in this one's rooms."""
        async with self._engine.connect() as conn:
            found = {table: await _scalar(
                conn, f"SELECT count(*) FROM {table} t WHERE {written_after(place)}", erasing)
                for table, place in ECHOES.items()} if erasing.stretches else {}
            # The settings as they were at each start, and as accounts were taken over from them.
            wanted = {erasing.unit, *erasing.rooms, *erasing.chats, *erasing.guilds}
            for table, texts in _SETTINGS.items():
                found[table] = len({row.id for row in await conn.execute(sa.text(texts))
                                    if names_one(row.said, wanted)})
        return {table: rows for table, rows in found.items() if rows}

    async def cited_elsewhere(self, erasing: Erasing) -> int:
        """How many rows of what other units know rest on something said in the unit's rooms."""
        async with self._engine.connect() as conn:
            return sum([await _scalar(
                conn, f"SELECT count(*) FROM {table} t WHERE t.unit <> :unit AND EXISTS ("
                "SELECT 1 FROM jsonb_path_query(t.lineage, '$.**') v "
                "WHERE v #>> '{}' = ANY(:rooms))", erasing) for table in ("claim", "intention")])

    async def with_echoes(self, erasing: Erasing) -> Erasing:
        """The same with which rows of other units may repeat something, asked while the rows that
        tell it are there."""
        return erasing if erasing.begun else replace(erasing, echoes=await self._echoes(erasing))

    async def begin(self, erasing: Erasing) -> Erasing:
        """Keep what names the unit and which bytes its rows name, before any of them goes."""
        erasing = await self.with_echoes(erasing)
        hashes = set(erasing.hashes) | await self._hashes_of(erasing)
        kept: dict[str, Any] = {name: list(getattr(erasing, name)) for name in (
            "names", "rooms", "chats", "guilds", "keys", "handles", "doubled")}
        kept |= {"hashes": sorted(hashes), "echoes": dict(erasing.echoes),
                 "stretches": [asdict(one) for one in erasing.stretches],
                 "spelled": [[list(place), list(named)]
                             for place, named in erasing.spelled.items()]}
        async with self._engine.begin() as conn:
            await conn.execute(pg.insert(UNIT_ERASURE).values(slug=erasing.unit, **kept)
                               .on_conflict_do_update(index_elements=["slug"], set_=kept))
        return await self.names_of(erasing.unit)

    async def _hashes_of(self, erasing: Erasing) -> set[str]:
        """The bytes that the unit's rows name, now or in an earlier version."""
        found: set[str] = set()
        async with self._engine.connect() as conn:
            for table, column in _BLOBS:
                if (held := ERASED.get(table)) is None:
                    continue
                where = NAMES_A_KEY_WHERE.get((table, column), "true")
                found |= await _hashes(
                    conn, f"t.{column}::text", f"{table} t WHERE ({where}) AND ({held.rows()})",
                    erasing)
                if table in HISTORY_TABLES:
                    earlier = re.sub(r"\bt\.(\w+)", r"(h.image->>'\1')", where)
                    found |= await _hashes(
                        conn, f"(h.image->>'{column}')", "row_history h WHERE h.table_name = "
                        f"'{table}' AND ({earlier}) AND ({held.earlier()})", erasing)
            small = await conn.scalars(sa.text(
                "SELECT small_sha256 FROM small_copy WHERE original_sha256 = ANY(:found) "
                "AND small_sha256 IS NOT NULL").bindparams(_texts("found")),
                {"found": sorted(found)})
            return found | set(small)

    async def quicken(self) -> int:
        """Build the indexes that a deletion here needs and Nora does not, without stopping a
        writer. They stay for the next run when this one is stopped, and go with `settle`."""
        async with self._apart() as conn:
            await self._drop(conn, "AND NOT i.indisvalid")
            missing = (await conn.execute(
                sa.text(_UNSERVED).bindparams(_texts("tables")), {"tables": list(ERASED)})).all()
            for table, column in missing:
                await conn.execute(sa.text(
                    f'CREATE INDEX CONCURRENTLY "{_HELPS}{table}_{column}" ON {table} ({column})'))
        return len(missing)

    async def settle(self) -> None:
        """Take those indexes away again."""
        async with self._apart() as conn:
            await self._drop(conn)

    @asynccontextmanager
    async def _apart(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.connect() as conn:
            yield await conn.execution_options(isolation_level="AUTOCOMMIT")

    async def _drop(self, conn: AsyncConnection, which: str = "") -> None:
        for name in (await conn.scalars(sa.text(
                "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                f"WHERE starts_with(c.relname, '{_HELPS}') {which}"))).all():
            await conn.execute(sa.text(f'DROP INDEX CONCURRENTLY "{name}"'))

    async def loosen(self, erasing: Erasing, told: Callable[[str, int], None]) -> int:
        """Take the unit out of every row that is not its alone. This comes before anything goes,
        so that a rule of a table that refuses it stops the run while all is there."""
        gone = 0
        for table, ways in LOOSENED.items():
            for one in ways:
                if one.alone != "false":
                    gone += await self._work_off(table, Held(one.alone).rows(), erasing, told)
                gone += await self._work_off(
                    table, one.where.rows(), erasing, told, change=one.change)
                if table in HISTORY_TABLES:
                    gone += await self._versions(table, one.where.earlier(), erasing, told)
        return gone

    async def erase_rows(self, erasing: Erasing, told: Callable[[str, int], None]) -> bool:
        """Delete every row of the unit. False when rows of it still came at the end."""
        for _ in range(_ROUNDS):
            gone = await self.loosen(erasing, told)
            for table in ERASED:
                gone += await self._erase_table(table, erasing, told)
            if not gone:
                return True
        return False

    async def _erase_table(
        self, table: str, erasing: Erasing, told: Callable[[str, int], None],
    ) -> int:
        held, gone = ERASED[table], 0
        # The versions first: some are known only by the row they belong to.
        if table in HISTORY_TABLES:
            gone += await self._versions(table, held.earlier(), erasing, told)
        return gone + await self._work_off(table, held.rows(), erasing, told)

    async def _versions(
        self, table: str, where: str, erasing: Erasing, told: Callable[[str, int], None],
    ) -> int:
        gone = 0
        while found := await self._read(
                "SELECT h.id FROM row_history h WHERE h.table_name = "
                f"'{table}' AND ({where}) LIMIT {_FOUND}", erasing):
            for ids in batched(found, _BATCH):
                async with self._erasing(erasing) as conn:
                    done = (await conn.execute(sa.text(
                        "DELETE FROM row_history WHERE id = ANY(:ids)").bindparams(
                            sa.bindparam("ids", type_=pg.ARRAY(sa.BigInteger))),
                        {"ids": list(ids)})).rowcount
                    await _counted(conn, erasing, done)
                gone += done
                told("row_history", done)
        return gone

    async def _work_off(
        self, table: str, where: str, erasing: Erasing, told: Callable[[str, int], None], *,
        change: str | None = None,
    ) -> int:
        gone = 0
        act = f"DELETE FROM {table} t" if change is None else f"UPDATE {table} t SET {change}"
        most = "" if table in WHOLE else f"LIMIT {_FOUND}"
        while found := await self._read(
                f"SELECT t.ctid::text FROM {table} t WHERE {where} {most}", erasing):
            before = gone
            # A row written since it was found has another place, and the next read finds it.
            for places in batched(found, len(found) if table in WHOLE else _BATCH):
                async with self._erasing(erasing, kept=change is not None) as conn:
                    if table == "presence_fixes":
                        await _lead_over(conn, erasing.unit, places)
                    done = (await conn.execute(
                        _text(f"{act} WHERE t.ctid = ANY(CAST(:places AS text[])::tid[]) "
                              f"AND ({where})", _texts("places")),
                        _only(erasing, where) | {"places": list(places)})).rowcount
                    await _counted(conn, erasing, 0 if table in MADE else done)
                gone += done
                told(table, done)
            if gone == before:
                break
        return gone

    async def _read(self, query: str, erasing: Erasing) -> list[Any]:
        async with self._engine.connect() as conn:
            return list(await conn.scalars(_text(query), _only(erasing, query)))

    @asynccontextmanager
    async def _erasing(
        self, erasing: Erasing, *, kept: bool = False,
    ) -> AsyncIterator[AsyncConnection]:
        # What is append-only may go in it, of this unit alone. Only a row that stays leaves a
        # version of itself.
        async with self._engine.begin() as conn:
            await conn.execute(sa.text(
                "SELECT set_config('nora.erasing_unit', :unit, true), "
                "set_config('lock_timeout', '10s', true), set_config(:capture, :how, true)"),
                {"unit": erasing.unit, "capture": CAPTURE_SETTING, "how": "on" if kept else "off"})
            yield conn

    async def drop_made(self, alone: Collection[str], erasing: Erasing) -> int:
        """Delete what was made from bytes that are the unit's `alone`."""
        gone = 0
        for some in batched(sorted(alone), 100):
            async with self._erasing(erasing) as conn:
                done = await _drop_made(conn, some)
                await _counted(conn, erasing, done)
            gone += done
        return gone

    async def files_alone(self, erasing: Erasing) -> set[str]:
        """Of the bytes that the unit's rows name or named, those that no other row names. Before
        the erasing and after it the answer is the same, and nothing is held for it."""
        own = set(erasing.hashes) | await self._hashes_of(erasing)
        others: set[str] = set()
        async with self._engine.connect() as conn:
            for table, column in _BLOBS:
                where = NAMES_A_KEY_WHERE.get((table, column), "true")
                if held := ERASED.get(table):
                    where = f"({where}) AND NOT coalesce({held.rows()}, false)"
                others |= await _hashes(
                    conn, f"t.{column}::text", f"{table} t WHERE t.{column} IS NOT NULL "
                    f"AND ({where})", erasing)
            # The small picture stays with a large one that stays.
            others |= set(await conn.scalars(sa.text(
                "SELECT small_sha256 FROM small_copy WHERE small_sha256 = ANY(:own) "
                "AND NOT original_sha256 = ANY(:free)").bindparams(_texts("own"), _texts("free")),
                {"own": sorted(own), "free": sorted(own - others)}))
        return own - others

    async def files_held(self, erasing: Erasing) -> tuple[int, int, int]:
        """Of the bytes its rows name: how many files are its own, how large those are at least,
        and how many another's row names too."""
        own, alone = await self._hashes_of(erasing), await self.files_alone(erasing)
        async with self._engine.connect() as conn:
            size = await conn.scalar(sa.text(
                "SELECT sum(size) FROM (SELECT max(size) AS size FROM ("
                "SELECT sha256, size FROM media_item UNION ALL "
                "SELECT sha256, size FROM media_objects) s "
                "WHERE sha256 = ANY(:own) GROUP BY sha256) one").bindparams(_texts("own")),
                {"own": sorted(alone)})
        return len(alone), int(size or 0), len((set(erasing.hashes) | own) - alone)

    async def finish(
        self, erasing: Erasing, operation_id: str, stays: Mapping[str, int] | None = None,
    ) -> int:
        """Record that it was done and what `stays` untold, and forget what named the unit. Tells
        how many rows went."""
        async with self._engine.begin() as conn:
            row = (await conn.execute(sa.delete(UNIT_ERASURE).where(
                UNIT_ERASURE.c.slug == erasing.unit,
            ).returning(UNIT_ERASURE.c.erased, UNIT_ERASURE.c.begun_at))).one()
            await record_once(conn, OperationRecord(
                operation_id, KIND, OperationJournalState.COMPLETE, MappingProxyType({}),
                outcome="complete", snapshot=MappingProxyType({
                    "erased": erasing.unit, "rows": row.erased,
                    "begun_at": row.begun_at.isoformat(), "stays": dict(stays or {})})))
            # So does every change of the registry, and each process of hers reads it again by that.
            # Where the rows still follow policy.toml they would do so no longer after this.
            await conn.execute(sa.text(
                "UPDATE resource SET operation_id = (SELECT id FROM managed_operation "
                "WHERE operation_id = :id) WHERE kind = 'instance' AND operation_id NOT IN ("
                "SELECT id FROM managed_operation WHERE kind = ANY(:file))").bindparams(
                    _texts("file")), {"id": operation_id, "file": list(FILE_KINDS)})
            return int(row.erased)

    async def erased_before(self, unit: str) -> dict[str, int]:
        """What stayed when a unit of this key was erased the last time."""
        async with self._engine.connect() as conn:
            stays = await conn.scalar(sa.text(
                "SELECT snapshot->'stays' FROM managed_operation WHERE kind = :kind "
                "AND snapshot->>'erased' = :unit ORDER BY created_at DESC LIMIT 1"),
                {"kind": KIND, "unit": unit})
        return dict(stays or {})


def _held(table: str) -> list[Held]:
    return [held for held in (
        ERASED.get(table), *(one.where for one in LOOSENED.get(table, ()))) if held]


def _texts(name: str) -> sa.BindParameter[Any]:
    return sa.bindparam(name, type_=pg.ARRAY(sa.Text))


_ARRAYS = {name: pg.ARRAY(sa.Text) for name in (
    "names", "rooms", "chats", "guilds", "keys", "handles", "revisions", "shared", "own_names",
    "their_names")} | {name: pg.ARRAY(sa.BigInteger) for name in (
        "own_since", "own_until", "their_since", "their_until")}


def _text(query: str, *more: sa.BindParameter[Any]) -> sa.TextClause:
    said = [sa.bindparam(name, type_=kind) for name, kind in _ARRAYS.items()
            if re.search(rf"(?<!:):{name}\b", query)]
    return sa.text(query).bindparams(*said, *more)


def _values(erasing: Erasing) -> dict[str, Any]:
    values: dict[str, Any] = {name: list(getattr(erasing, name)) for name in (
        "names", "rooms", "chats", "guilds", "keys", "handles", "revisions")}
    called = [(name, one) for one in erasing.stretches for name in erasing.spelled[one.place]]
    for whose, own in (("own", True), ("their", False)):
        some = [(name, one) for name, one in called if one.own is own]
        values |= {f"{whose}_names": [name for name, _ in some],
                   f"{whose}_since": [one.since for _, one in some],
                   f"{whose}_until": [one.until for _, one in some]}
    return values | {"unit": erasing.unit,
                     "shared": sorted({name for name, _ in called} | set(erasing.doubled))}


def _only(erasing: Erasing, query: str) -> dict[str, Any]:
    return {name: value for name, value in _values(erasing).items()
            if re.search(rf"(?<!:):{name}\b", query)}


async def _scalar(conn: AsyncConnection, query: str, erasing: Erasing) -> int:
    return int(await conn.scalar(_text(query), _only(erasing, query)) or 0)


async def _hashes(conn: AsyncConnection, said: str, of: str, erasing: Erasing) -> set[str]:
    query = (f"SELECT DISTINCT m[1] FROM (SELECT {said} AS said FROM {of}) s, "
             f"regexp_matches(s.said, '{_SHA}', 'g') m")
    return set(await conn.scalars(_text(query), _only(erasing, query)))


def _made_of(table: str) -> tuple[str, str]:
    """Which rows of a table were made from the bytes `:hashes`, and which earlier versions."""
    column = BY_HASH[table]
    return (f"{table} t WHERE t.{column} = ANY(:hashes)",
            f"row_history h WHERE h.table_name = '{table}' AND h.image->>'{column}' = ANY(:hashes)"
            if table in HISTORY_TABLES else "")


async def _drop_made(conn: AsyncConnection, hashes: Iterable[str]) -> int:
    """Delete the rows made from these bytes, and their earlier versions."""
    gone, params = 0, {"hashes": sorted(hashes)}
    for table, column in BY_HASH.items():
        rows, versions = _made_of(table)
        # Somebody may have sent the same bytes again since that was asked.
        for of, named in ((versions, f"h.image->>'{column}'"), (rows, f"t.{column}")):
            if of:
                gone += (await conn.execute(sa.text(
                    f"DELETE FROM {of} AND NOT EXISTS (SELECT 1 FROM media_item i "
                    f"WHERE i.sha256 = {named})").bindparams(_texts("hashes")), params)).rowcount
    return gone


async def _counted(conn: AsyncConnection, erasing: Erasing, rows: int) -> None:
    await conn.execute(sa.update(UNIT_ERASURE).where(UNIT_ERASURE.c.slug == erasing.unit).values(
        erased=UNIT_ERASURE.c.erased + rows))


async def _lead_over(conn: AsyncConnection, unit: str, places: Collection[str]) -> None:
    """Units hold a copy each of a person's position, and the open stay names the first one."""
    await conn.execute(sa.text("""
        WITH going AS (
            SELECT f.id, (SELECT min(o.id) FROM presence_fixes o
                          WHERE o.circle_id = f.circle_id AND o.person_id = f.person_id
                            AND o.ts = f.ts AND o.unit IS DISTINCT FROM :unit) AS other
            FROM presence_fixes f WHERE f.ctid = ANY(CAST(:places AS text[])::tid[]))
        UPDATE rollup_fold_state s SET window_fix_ids = ARRAY(
            SELECT coalesce(g.other, w.id) FROM unnest(s.window_fix_ids) WITH ORDINALITY w(id, at)
            LEFT JOIN going g ON g.id = w.id
            WHERE g.id IS NULL OR g.other IS NOT NULL ORDER BY w.at)
        WHERE s.window_fix_ids && ARRAY(SELECT id FROM going)""").bindparams(_texts("places")),
        {"unit": unit, "places": list(places)})

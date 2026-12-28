# ruff: noqa: S608 — every table and column name comes from the declarations, never from input
"""Erase a unit and everything held of it, beside the running Nora: found in one read, deleted in
small transactions, each of which stands. Stopped anywhere, the next run goes on from what is left.
What belongs to the unit is declared in `unit_tables`."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Collection, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from itertools import batched
from types import MappingProxyType
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.computer import computer_scope, computer_unit_scope
from nora.domain.identity import room_handle
from nora.domain.managed import OperationJournalState, OperationRecord, room_scope_id
from nora.domain.observations import object_handle
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.domain.rollup import room_key
from nora.infra.sql.blob_refs import BLOB_KEY_COLUMNS, held_elsewhere
from nora.infra.sql.history import CAPTURE_SETTING, HISTORY_TABLES
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.schema_registry import UNIT_ERASURE
from nora.infra.sql.unit_tables import BY_HASH, ERASED, LOOSENED, WHOLE

__all__ = ["KIND", "Erasing", "ErasingElsewhereError", "SqlUnitErasure"]

#: The operation that says who erased which unit's key, and when.
KIND = "erase_unit"
_LOCK = "nora.unit_erasure"
#: Rows found by one read, and deleted by one transaction.
_FOUND, _BATCH = 50_000, 1_000
#: How often all tables are gone through before what still comes is called a fault.
_ROUNDS = 4
_SHA = r"\m([0-9a-f]{64})\M"
_BLOBS = tuple(sorted(
    (table, column) for table, column in {*BLOB_KEY_COLUMNS, ("media_item", "sha256")}
    if table in ERASED))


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


class ErasingElsewhereError(RuntimeError):
    """Another process is erasing a unit now."""


@dataclass(frozen=True, slots=True)
class Erasing:
    """All that names one unit, and the bytes that its rows named."""

    unit: str
    # Its key and those of its rooms and servers, in every spelling a row may have.
    names: tuple[str, ...]
    rooms: tuple[str, ...]
    chats: tuple[str, ...]
    guilds: tuple[str, ...]
    hashes: tuple[str, ...] = ()
    # A run began and has not finished.
    begun: bool = False
    # Rooms another unit has rows of too, so that what says no unit there is left alone.
    shared: tuple[str, ...] = field(default=(), compare=False)
    # How many of its places another unit was given since a run began.
    taken: int = 0


class SqlUnitErasure:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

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
                UNIT_ERASURE.c.unit == unit))).one_or_none()
            now = await _named(conn, unit)
            if row is None:
                return now
            taken = len(await _shared(conn, unit, row.chats)) + int(await conn.scalar(sa.text(
                "SELECT (SELECT count(*) FROM room WHERE unit_key <> :unit AND key = ANY(:names)) "
                "+ (SELECT count(*) FROM space WHERE unit_key <> :unit AND key = ANY(:names))",
                ).bindparams(_texts("names")), {"unit": unit, "names": row.names}) or 0)

        # A run that was stopped long ago may meet a room that came since.
        def both(before: Iterable[str], since: Iterable[str]) -> tuple[str, ...]:
            return tuple(sorted({*before, *since}))

        return Erasing(
            unit, both(row.names, now.names), both(row.rooms, now.rooms),
            both(row.chats, now.chats), both(row.guilds, now.guilds), tuple(row.hashes),
            True, now.shared, taken)

    async def may_erase(self) -> bool:
        """Whether this login owns the tables; no other gets past what refuses a deletion."""
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.text(
                "SELECT relowner = current_user::regrole FROM pg_class "
                "WHERE oid = 'unit_erasure'::regclass")))

    async def is_primary(self, unit: str) -> bool:
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.text(
                "SELECT is_primary FROM unit WHERE key = :unit"), {"unit": unit}))

    async def places_in(self, unit: str) -> int:
        """How many rooms and servers nobody has taken out of the unit."""
        async with self._engine.connect() as conn:
            return int(await conn.scalar(sa.text(
                "SELECT count(*) FROM resource r WHERE r.state <> 'removed' AND ("
                "r.kind = 'room' AND r.key IN (SELECT key FROM room WHERE unit_key = :unit) OR "
                "r.kind = 'space' AND r.key IN (SELECT key FROM space WHERE unit_key = :unit))"),
                {"unit": unit}) or 0)

    async def settings_naming(self, unit: str) -> tuple[str, ...]:
        """The settings kept in the database whose value is the unit."""
        async with self._engine.connect() as conn:
            return tuple(await conn.scalars(sa.text(
                "SELECT name FROM setting WHERE text_value = :unit ORDER BY name"),
                {"unit": unit}))

    async def count(self, erasing: Erasing) -> dict[str, tuple[int, int]]:
        """Per table, the unit's rows and their earlier versions; only those with any. A shared
        row that names the unit counts too."""
        found: dict[str, tuple[int, int]] = {}
        async with self._engine.connect() as conn:
            for table in dict.fromkeys((*ERASED, *LOOSENED)):
                # A row that would be erased is among those that would be loosened.
                rows = max([await _scalar(
                    conn, f"SELECT count(*) FROM {table} t WHERE {held.rows()}", erasing)
                    for held in _held(table)])
                versions = 0
                if table in HISTORY_TABLES:
                    versions = max([await _scalar(
                        conn, "SELECT count(*) FROM row_history h WHERE h.table_name = "
                        f"'{table}' AND ({held.earlier()})", erasing) for held in _held(table)])
                if rows or versions:
                    found[table] = (rows, versions)
        return found

    async def cited_elsewhere(self, erasing: Erasing) -> int:
        """How many rows of what other units know rest on something said in the unit's rooms."""
        async with self._engine.connect() as conn:
            return sum([await _scalar(
                conn, f"SELECT count(*) FROM {table} t WHERE t.unit <> :unit AND EXISTS ("
                "SELECT 1 FROM jsonb_path_query(t.lineage, '$.**') v "
                "WHERE v #>> '{}' = ANY(:rooms))", erasing) for table in ("claim", "intention")])

    async def begin(self, erasing: Erasing) -> Erasing:
        """Keep what names the unit and which bytes its rows name, before any of them goes."""
        hashes = set(erasing.hashes) | await self._hashes_of(erasing)
        async with self._engine.begin() as conn:
            kept = {"names": list(erasing.names), "rooms": list(erasing.rooms),
                    "chats": list(erasing.chats), "guilds": list(erasing.guilds),
                    "hashes": sorted(hashes)}
            await conn.execute(pg.insert(UNIT_ERASURE).values(unit=erasing.unit, **kept)
                               .on_conflict_do_update(index_elements=["unit"], set_=kept))
        return await self.names_of(erasing.unit)

    async def _hashes_of(self, erasing: Erasing) -> set[str]:
        """The bytes that the unit's rows name, now or in an earlier version."""
        found: set[str] = set()
        async with self._engine.connect() as conn:
            for table, column in _BLOBS:
                held = ERASED[table]
                found |= await _hashes(
                    conn, f"t.{column}::text", f"{table} t WHERE {held.rows()}", erasing)
                if table in HISTORY_TABLES:
                    found |= await _hashes(
                        conn, f"(h.image->>'{column}')", "row_history h WHERE h.table_name = "
                        f"'{table}' AND ({held.earlier()})", erasing)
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

    async def erase_rows(self, erasing: Erasing, told: Callable[[str, int], None]) -> bool:
        """Delete every row of the unit. False when rows of it still came at the end."""
        for _ in range(_ROUNDS):
            gone = 0
            for table in ERASED:
                gone += await self._erase_table(table, erasing, told)
            for table, loosened in LOOSENED.items():
                gone += await self._work_off(
                    table, loosened.where.rows(), erasing, told, change=loosened.change)
                if table in HISTORY_TABLES:
                    gone += await self._versions(table, loosened.where.earlier(), erasing, told)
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
                    await _counted(conn, erasing, done)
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

    async def drop_made(self, hashes: Collection[str], erasing: Erasing) -> int:
        """Delete what was made from bytes that nobody else's row names any more."""
        gone = 0
        for some in batched(sorted(hashes), 100):
            async with self._erasing(erasing) as conn:
                # What only describes the bytes names them too, so it is asked without that.
                async with conn.begin_nested() as tried:
                    await _drop_made(conn, some)
                    alone = await _alone(conn, some)
                    await tried.rollback()
                done = await _drop_made(conn, alone)
                await _counted(conn, erasing, done)
            gone += done
        return gone

    async def files_held(self, erasing: Erasing) -> tuple[int, int, int]:
        """Of the bytes its rows name: how many files are its own, how large those are at least,
        and how many another's row names too."""
        own = set(erasing.hashes) | await self._hashes_of(erasing)
        others: set[str] = set()
        async with self._engine.connect() as conn:
            for table, column in _BLOBS:
                others |= await _hashes(
                    conn, f"t.{column}::text", f"{table} t WHERE "
                    f"NOT coalesce({ERASED[table].rows()}, false)", erasing)
            size = await conn.scalar(sa.text(
                "SELECT sum(size) FROM (SELECT max(size) AS size FROM ("
                "SELECT sha256, size FROM media_item UNION ALL "
                "SELECT sha256, size FROM media_objects) s "
                "WHERE sha256 = ANY(:own) GROUP BY sha256) one").bindparams(_texts("own")),
                {"own": sorted(own - others)})
        return len(own - others), int(size or 0), len(own & others)

    async def alone_in(self, hashes: Iterable[str]) -> set[str]:
        """Which of these bytes no row names any more."""
        async with self._engine.connect() as conn:
            return await _alone(conn, hashes)

    async def finish(self, erasing: Erasing, operation_id: str) -> int:
        """Record that it was done, and forget what named the unit. Tells how many rows went."""
        async with self._engine.begin() as conn:
            row = (await conn.execute(sa.delete(UNIT_ERASURE).where(
                UNIT_ERASURE.c.unit == erasing.unit,
            ).returning(UNIT_ERASURE.c.erased, UNIT_ERASURE.c.begun_at))).one()
            await record_once(conn, OperationRecord(
                operation_id, KIND, OperationJournalState.COMPLETE, MappingProxyType({}),
                outcome="complete", snapshot=MappingProxyType({
                    "erased": erasing.unit, "rows": row.erased,
                    "begun_at": row.begun_at.isoformat()})))
            return int(row.erased)


def _held(table: str) -> list[Any]:
    loosened = LOOSENED.get(table)
    return [held for held in (ERASED.get(table), loosened and loosened.where) if held]


def _texts(name: str) -> sa.BindParameter[Any]:
    return sa.bindparam(name, type_=pg.ARRAY(sa.Text))


def _text(query: str, *more: sa.BindParameter[Any]) -> sa.TextClause:
    said = [_texts(name) for name in ("names", "rooms", "chats", "guilds")
            if re.search(rf":{name}\b", query)]
    return sa.text(query).bindparams(*said, *more)


def _values(erasing: Erasing) -> dict[str, Any]:
    quoted = "|".join(re.escape(name) for name in (erasing.unit, *erasing.chats, *erasing.guilds))
    return {
        "unit": erasing.unit, "names": list(erasing.names), "rooms": list(erasing.rooms),
        "chats": list(erasing.chats), "guilds": list(erasing.guilds),
        "written": f"[\"']({quoted})[\"']|units\\.{re.escape(erasing.unit)}\\M"}


def _only(erasing: Erasing, query: str) -> dict[str, Any]:
    return {name: value for name, value in _values(erasing).items()
            if re.search(rf"(?<!:):{name}\b", query)}


async def _scalar(conn: AsyncConnection, query: str, erasing: Erasing) -> int:
    return int(await conn.scalar(_text(query), _only(erasing, query)) or 0)


async def _hashes(conn: AsyncConnection, said: str, of: str, erasing: Erasing) -> set[str]:
    query = (f"SELECT DISTINCT m[1] FROM (SELECT {said} AS said FROM {of}) s, "
             f"regexp_matches(s.said, '{_SHA}', 'g') m")
    return set(await conn.scalars(_text(query), _only(erasing, query)))


async def _alone(conn: AsyncConnection, hashes: Iterable[str]) -> set[str]:
    asked = set(hashes)
    return asked - await held_elsewhere(conn, asked)


async def _drop_made(conn: AsyncConnection, hashes: Iterable[str]) -> int:
    """Delete the rows made from these bytes, and their earlier versions."""
    gone, params = 0, {"hashes": sorted(hashes)}
    for table, column in BY_HASH.items():
        if table in HISTORY_TABLES:
            gone += (await conn.execute(sa.text(
                f"DELETE FROM row_history h WHERE h.table_name = '{table}' AND "
                f"h.image->>'{column}' = ANY(:hashes)").bindparams(_texts("hashes")),
                params)).rowcount
        gone += (await conn.execute(sa.text(
            f"DELETE FROM {table} WHERE {column} = ANY(:hashes)").bindparams(_texts("hashes")),
            params)).rowcount
    return gone


async def _counted(conn: AsyncConnection, erasing: Erasing, rows: int) -> None:
    await conn.execute(sa.update(UNIT_ERASURE).where(UNIT_ERASURE.c.unit == erasing.unit).values(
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


async def _shared(conn: AsyncConnection, unit: str, chats: Iterable[str]) -> set[str]:
    # A person's private chat is theirs, and a room that was another unit's keeps what was that's.
    return set(await conn.scalars(sa.text("""
        SELECT c FROM unnest(:asked) c WHERE EXISTS (
            SELECT 1 FROM messages m WHERE m.conversation_id = c
              AND (m.unit <> :unit OR m.conversation_type <> 'group'))
        OR EXISTS (SELECT 1 FROM platform_observation o
                   WHERE o.conversation_id = c AND o.unit <> :unit)
        OR EXISTS (SELECT 1 FROM tag_trace g WHERE g.conversation_id = c AND g.unit <> :unit)
        OR EXISTS (SELECT 1 FROM platform_address a JOIN room r ON r.key = a.room_key
                   WHERE a.native_id = c AND r.unit_key <> :unit)
        """).bindparams(_texts("asked")), {"unit": unit, "asked": sorted(set(chats))}))


async def _named(conn: AsyncConnection, unit: str) -> Erasing:
    """Everything that names the unit, from the registry and from the rows of its rooms."""
    params = {"unit": unit}
    keys = set(await conn.scalars(sa.text(
        "SELECT key FROM room WHERE unit_key = :unit UNION "
        "SELECT key FROM space WHERE unit_key = :unit"), params))
    chats = {tuple(row) for row in await conn.execute(sa.text(
        "SELECT a.platform::text, a.native_id FROM platform_address a "
        "LEFT JOIN room r ON r.key = a.room_key LEFT JOIN space s ON s.key = a.space_key "
        "WHERE coalesce(r.unit_key, s.unit_key) = :unit UNION "
        "SELECT platform, conversation_id FROM messages "
        "WHERE unit = :unit AND conversation_type = 'group' UNION "
        "SELECT platform, conversation_id FROM platform_observation WHERE unit = :unit"), params)}
    servers = {tuple(row) for row in await conn.execute(sa.text(
        "SELECT platform::text, native_id FROM space WHERE unit_key = :unit"), params)}
    shared = await _shared(conn, unit, {chat for _, chat in chats})
    own = sorted((platform, chat) for platform, chat in chats if chat not in shared)
    names = {unit, unit_address(unit).key, object_handle("unit", unit_address(unit).key),
             computer_unit_scope(unit), *keys}
    names |= {object_handle(kind, key) for key in keys for kind in ("room", "space")}
    for platform, chat in own:
        key = room_key(platform, chat)
        names |= {key, chat, room_address(platform, chat).key, room_scope_id(platform, chat),
                  room_handle(key), computer_scope(platform, chat)}
    for platform, guild in servers:
        address = space_address(platform, guild)
        names |= {address.key, guild, object_handle("space", address.key)}
    return Erasing(
        unit, tuple(sorted(names)), tuple(room_key(*one) for one in own),
        tuple(sorted({chat for _, chat in own})), tuple(sorted({guild for _, guild in servers})),
        shared=tuple(sorted(shared)))

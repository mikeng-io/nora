"""Fold the changed suffix of a room into registered exchange aggregates.

Exchange text retains stored media handles such as `[image a3f2c1]`.
The member citations remain available through the scoped graph reader.
"""

from collections.abc import Awaitable, Callable
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.blocks import plain_speaker_label
from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_EXCHANGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import epoch_ms
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.memory import (
    MAX_EXCHANGE_MESSAGES,
    MAX_EXCHANGE_TEXT_BYTES,
    clip_exchange_text,
    exchanges,
)

Room = tuple[str, str, str]
Position = tuple[int, int]


def _exchange_text(rows: list[sa.RowMapping]) -> str:
    line_bytes = MAX_EXCHANGE_TEXT_BYTES // len(rows) - 1
    lines = []
    for row in rows:
        name = plain_speaker_label(row["sender_name"] or "Unknown")
        prefix = f"{clip_exchange_text(name, 80)}: "
        body = row["line"] or ""
        available = line_bytes - len(prefix.encode("utf-8"))
        # Quote body text that could be read as another speaker.
        flat = " ".join(body.splitlines())
        if flat != body or ":" in flat or "\uff1a" in flat:
            flat = flat.replace('"', '”')
            body = f'"{clip_exchange_text(flat, available - 2)}"'
        else:
            body = clip_exchange_text(flat, available)
        lines.append(prefix + body)
    return "\n".join(lines)


class SqlExchanges:
    @staticmethod
    async def lock(conn: AsyncConnection, room: Room) -> None:
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(sa.func.jsonb_build_array(*room).cast(sa.Text), 100213),
        )))

    async def lock_message(self, conn: AsyncConnection, message_id: int) -> int | None:
        m = MESSAGES.c
        room = (await conn.execute(sa.select(m.unit, m.platform, m.conversation_id).where(
            m.id == message_id, m.unit.is_not(None),
        ))).one_or_none()
        if room is None:
            return None
        await self.lock(conn, tuple(room))
        return await conn.scalar(sa.select(m.ts).where(m.id == message_id))

    async def refresh_message(
        self, conn: AsyncConnection, message_id: int, *, old_ts: int | None = None,
    ) -> None:
        m = MESSAGES.c
        row = (await conn.execute(sa.select(
            m.unit, m.platform, m.conversation_id, m.ts,
        ).where(m.id == message_id, m.unit.is_not(None)))).one_or_none()
        if row is not None:
            before = row.ts if old_ts is None else old_ts
            await self._refresh_room(
                conn, (row.unit, row.platform, row.conversation_id),
                changed=(min(row.ts, before), message_id),
                through=(max(row.ts, before), message_id),
            )

    async def refresh_removed(self, conn: AsyncConnection, rows: list[sa.RowMapping]) -> None:
        rooms: dict[Room, list[Position]] = {}
        for row in rows:
            if row["unit"] is not None:
                room = row["unit"], row["platform"], row["conversation_id"]
                rooms.setdefault(room, []).append((row["ts"], row["id"]))
        for room, points in sorted(rooms.items()):
            await self._refresh_room(conn, room, changed=min(points), through=max(points))

    async def rebuild_exchanges(
        self, conn: AsyncConnection, *, before_room: Callable[[], Awaitable[None]] | None = None,
        historical: bool = False,
    ) -> int:
        m = MESSAGES.c
        e = GRAPH_EXCHANGE.c
        rooms = (await conn.execute(sa.union(
            sa.select(m.unit, m.platform, m.conversation_id).where(m.unit.is_not(None)),
            sa.select(e.unit, e.platform, e.conversation_id).where(e.state == "live"),
        ).order_by("unit", "platform", "conversation_id"))).all()
        total = 0
        for unit, platform, conversation in rooms:
            if before_room is not None:
                await before_room()
            room = (unit, platform, conversation)
            await self.lock(conn, room)
            total += await self._refresh_room(conn, room, historical=historical)
        return total

    async def _refresh_room(
        self, conn: AsyncConnection, room: Room, *,
        changed: Position | None = None, through: Position | None = None, historical: bool = False,
    ) -> int:
        e = GRAPH_EXCHANGE.c
        key = (e.unit == room[0], e.platform == room[1], e.conversation_id == room[2])
        start = sa.tuple_(e.first_ts, e.first_id)
        beginning = None
        if changed is not None:
            # The predecessor can absorb a late arrival or the first message of a removed exchange.
            previous = (await conn.execute(sa.select(e.first_ts, e.first_id).where(
                *key, e.state == "live", start < changed,
            ).order_by(e.first_ts.desc(), e.first_id.desc()).limit(1))).one_or_none()
            if previous is not None:
                beginning = (previous.first_ts, previous.first_id)
        if through is None:
            rows = await self._messages(conn, room, beginning)
            fresh = {
                await self._write(conn, room, members, historical=historical)
                for members in exchanges((row["ts"], row) for row in rows)
            }
            cutoff = None
        else:
            fresh, cutoff = await self._refold(conn, room, beginning, through)
        span = [start >= beginning] if beginning is not None else []
        if cutoff is not None:
            span.append(start < cutoff)
        await self._retire(conn, room, *key, *span, e.graph_id.not_in(fresh))
        return len(fresh)

    async def _refold(
        self, conn: AsyncConnection, room: Room, beginning: Position | None, through: Position,
    ) -> tuple[set[str], Position | None]:
        e = GRAPH_EXCHANGE.c
        fresh: set[str] = set()
        while rows := await self._messages(conn, room, beginning, limit=MAX_EXCHANGE_MESSAGES + 1):
            members = next(exchanges((row["ts"], row) for row in rows))
            first = members[0]["ts"], members[0]["id"]
            if first > through:
                stored = await conn.scalar(sa.select(e.members).where(
                    e.unit == room[0], e.platform == room[1], e.conversation_id == room[2],
                    e.first_ts == first[0], e.first_id == first[1], e.state == "live",
                ))
                if stored == [row["graph_id"] for row in members]:
                    return fresh, first
            fresh.add(await self._write(conn, room, members))
            if len(rows) == len(members):
                break
            next_row = rows[len(members)]
            beginning = next_row["ts"], next_row["id"]
        return fresh, None

    @staticmethod
    async def _retire(
        conn: AsyncConnection, room: Room, *where: sa.ColumnElement[bool],
    ) -> None:
        e = GRAPH_EXCHANGE.c
        # Tombstones preserve the endpoints of prior citations and inferred links.
        retired = (await conn.scalars(sa.update(GRAPH_EXCHANGE).where(
            *where, e.state == "live",
        ).values(state="tombstoned", text="", members=[]).returning(e.graph_id))).all()
        if retired:
            r = REGISTRY.c
            await conn.execute(sa.update(REGISTRY).where(
                r.unit == room[0], r.id.in_(retired),
            ).values(state="tombstoned", content_hash=r.id, tombstoned_at=sa.func.now()))

    @staticmethod
    async def _messages(
        conn: AsyncConnection, room: Room, beginning: Position | None, *, limit: int | None = None,
    ) -> list[sa.RowMapping]:
        from nora.infra.sql.audit import _latest_edit

        m, d = MESSAGES.c, MESSAGE_DELETE.c
        latest = _latest_edit()
        since = () if beginning is None else (sa.tuple_(m.ts, m.id) >= beginning,)
        statement = sa.select(
            *m, sa.case((latest.c.ts.is_not(None), latest.c.body), else_=m.body).label("line"),
            latest.c.ts.label("edit_ts"),
            latest.c.lineage.label("edit_lineage"),
            latest.c.exposure.label("edit_exposure"),
            latest.c.excluded_identities.label("edit_exclusions"),
        ).select_from(MESSAGES.outerjoin(latest, sa.true())).where(
            m.unit == room[0], m.platform == room[1], m.conversation_id == room[2],
            m.graph_id.is_not(None), m.hidden_at.is_(None), graph_visible(MESSAGES),
            sa.or_(m.is_nora == 0, m.delivery_status == "sent"),
            ~sa.exists(sa.select(d.id).where(d.message_id == m.id, graph_visible(MESSAGE_DELETE))),
            *since,
        ).order_by(m.ts, m.id).limit(limit)
        return list((await conn.execute(statement)).mappings())

    @staticmethod
    async def _write(
        conn: AsyncConnection, room: Room, rows: list[sa.RowMapping], *, historical: bool = False,
    ) -> str:
        unit, platform, conversation = room
        first, last = rows[0], rows[-1]
        key = (*room, first["graph_id"])
        start, end = epoch_ms(first["ts"]), epoch_ms(last["ts"])
        if start is None or end is None:
            raise ValueError("exchange messages require an event time")
        asserted = epoch_ms(max(last["ts"], *(entry["edit_ts"] or 0 for entry in rows)))
        if asserted is None:
            raise ValueError("exchange assertions require an event time")
        people = {person for row in rows for person in row["identities"]}
        inputs = [dict(row) for row in rows]
        inputs.extend({
            "lineage": row["edit_lineage"], "exposure": row["edit_exposure"],
            "excluded_identities": row["edit_exclusions"],
        } for row in rows if row["edit_exposure"] is not None)
        origin = first["origin_room"]
        graph = SqlCognitiveGraph(conn.engine)
        planes = await graph.aggregate_planes(
            conn, GRAPH_EXCHANGE, unit=unit, key=key, occurred_at=end,
            asserted_at=asserted, identities=people, room=origin, inputs=inputs,
        )
        graph_id = cast(str, planes["graph_id"])
        row = {
            **planes, "valid_from": start, "valid_to": end,
            "platform": platform, "conversation_id": conversation,
            "first_ts": first["ts"], "first_id": first["id"],
            "last_ts": last["ts"], "last_id": last["id"],
            "members": [entry["graph_id"] for entry in rows],
            "text": _exchange_text(rows),
        }
        statement = insert(GRAPH_EXCHANGE).values(row)
        changes = {
            field: statement.excluded[field] for field in row if field not in ("unit", "graph_id")
        }
        await conn.execute(statement.on_conflict_do_update(
            index_elements=("unit", "graph_id"), set_=changes,
            where=sa.tuple_(*(GRAPH_EXCHANGE.c[field] for field in changes)).is_distinct_from(
                sa.tuple_(*changes.values()),
            ),
        ))
        targets = [("cites", member) for member in row["members"]]
        targets.extend(("about", pointer_id(unit, "identity", person)) for person in sorted(people))
        if origin:
            targets.append(("about", pointer_id(unit, "room", origin)))
        await _write_edges(conn, unit, graph_id, row, targets, historical=historical)
        return graph_id


async def _write_edges(
    conn: AsyncConnection, unit: str, exchange: str, row: dict[str, Any],
    targets: list[tuple[str, str]], *, historical: bool,
) -> None:
    e = EDGE.c
    ids = {aggregate_graph_id("exchange_edge", (exchange, kind, target), None): (kind, target)
           for kind, target in targets}
    await conn.execute(sa.update(EDGE).where(
        e.unit == unit, e.src_id == exchange, e.writer == "SqlExchanges",
        e.id.not_in(ids), e.state == "live",
    ).values(state="retired"))
    r = REGISTRY.c
    available = set(await conn.scalars(sa.select(r.id).where(
        r.unit == unit, r.id.in_(tuple(target for _, target in targets)),
    )))
    planes = {key: row[key] for key in (
        "origin_room", "identities", "excluded_identities", "exposure", "lineage",
        "occurred_at", "asserted_at",
    )}
    edges = [
        dict(planes, id=identity, unit=unit, kind="edge", basis="computed", state="live",
             type=kind, src_id=exchange, dst_id=target, writer="SqlExchanges")
        for identity, (kind, target) in ids.items() if target in available
    ]
    if not edges:
        return
    registry_rows = [
        {"id": edge["id"], "unit": unit, "kind": "edge", "table_name": "edge"} for edge in edges
    ]
    if historical:
        for entry in registry_rows:
            entry["registered_at"] = row["asserted_at"]
    await conn.execute(insert(REGISTRY).values(registry_rows).on_conflict_do_nothing())
    statement = insert(EDGE).values(edges)
    fields = (*planes, "state")
    await conn.execute(statement.on_conflict_do_update(
        index_elements=("id", "unit"), set_={key: statement.excluded[key] for key in fields},
        where=sa.tuple_(*(e[key] for key in fields)).is_distinct_from(
            sa.tuple_(*(statement.excluded[key] for key in fields)),
        ),
    ))

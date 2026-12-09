"""Fold the changed suffix of a room into registered exchange aggregates.

Exchange text retains stored media handles such as `[image a3f2c1]`.
The member citations remain available through the scoped graph reader.
"""

from collections.abc import Awaitable, Callable
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_registration import aggregate_graph_id
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_EXCHANGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import epoch_ms
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGES
from nora.memory import exchanges

Room = tuple[str, str, str]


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
            await self._refresh_room(
                conn, (row.unit, row.platform, row.conversation_id),
                changed=(min(row.ts, old_ts) if old_ts is not None else row.ts, message_id),
            )

    async def rebuild_exchanges(
        self, conn: AsyncConnection, *, before_room: Callable[[], Awaitable[None]] | None = None,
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
            total += await self._refresh_room(conn, room)
        return total

    async def _refresh_room(
        self, conn: AsyncConnection, room: Room, *, changed: tuple[int, int] | None = None,
    ) -> int:
        e = GRAPH_EXCHANGE.c
        key = (e.unit == room[0], e.platform == room[1], e.conversation_id == room[2])
        start = sa.tuple_(e.first_ts, e.first_id)
        previous = None
        if changed is not None:
            # The predecessor can absorb a late arrival or the first message of a removed exchange.
            previous = (await conn.execute(sa.select(e.first_ts, e.first_id).where(
                *key, e.state == "live", start < changed,
            ).order_by(e.first_ts.desc(), e.first_id.desc()).limit(1))).one_or_none()
        beginning = tuple(previous) if previous is not None else None
        suffix = () if beginning is None else (start >= beginning,)
        old = set(await conn.scalars(sa.select(e.graph_id).where(*key, e.state == "live", *suffix)))
        fresh = set()
        rows = await self._messages(conn, room, beginning)
        for members in exchanges((row["ts"], row) for row in rows):
            fresh.add(await self._write(conn, room, members))
        # Tombstones preserve the endpoints of prior citations and inferred links.
        if retired := old - fresh:
            await conn.execute(sa.update(GRAPH_EXCHANGE).where(
                e.unit == room[0], e.graph_id.in_(retired),
            ).values(state="tombstoned", text="", members=[]))
            r = REGISTRY.c
            await conn.execute(sa.update(REGISTRY).where(
                r.unit == room[0], r.id.in_(retired),
            ).values(state="tombstoned", content_hash=r.id, tombstoned_at=sa.func.now()))
        return len(fresh)

    @staticmethod
    async def _messages(
        conn: AsyncConnection, room: Room, beginning: tuple[int, ...] | None,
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
        ).order_by(m.ts, m.id)
        return list((await conn.execute(statement)).mappings())

    @staticmethod
    async def _write(conn: AsyncConnection, room: Room, rows: list[sa.RowMapping]) -> str:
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
            "text": "\n".join(
                f'{entry["sender_name"] or "Unknown"}: {entry["line"] or ""}' for entry in rows
            ),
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
        await _write_edges(conn, unit, graph_id, row, targets)
        return graph_id


async def _write_edges(
    conn: AsyncConnection, unit: str, exchange: str, row: dict[str, Any],
    targets: list[tuple[str, str]],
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
    await conn.execute(insert(REGISTRY).values([
        {"id": edge["id"], "unit": unit, "kind": "edge", "table_name": "edge"} for edge in edges
    ]).on_conflict_do_nothing())
    statement = insert(EDGE).values(edges)
    fields = (*planes, "state")
    await conn.execute(statement.on_conflict_do_update(
        index_elements=("id", "unit"), set_={key: statement.excluded[key] for key in fields},
        where=sa.tuple_(*(e[key] for key in fields)).is_distinct_from(
            sa.tuple_(*(statement.excluded[key] for key in fields)),
        ),
    ))

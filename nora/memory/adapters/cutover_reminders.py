"""Leave one open intention for each reminder production would still keep.

It runs on the target alone, after the withdrawals, and writes in one transaction with history on.
It runs once on a fresh restore, and refuses a database it has already settled.
Every change of an intention is a revision, so its earlier wording and schedule stay readable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.lineage import BODY, Lineage
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.migrations_runner import head_revision
from nora.infra.sql.reminders import _row_to_reminder
from nora.infra.sql.schema import REMINDERS, ROW_HISTORY
from nora.memory.adapters.cutover_import import check_head
from nora.memory.adapters.legacy_agenda import insert_agenda_intention
from nora.memory.domain.cutover_reminder import (
    Kept,
    OpenIntention,
    Place,
    ProductionReminder,
    ReminderQuestion,
    ReminderRulings,
    plan_reminders,
)
from nora.memory.domain.cutover_rules import GraphImportError
from nora.memory.domain.time_trigger import decode_time_trigger

_WRITER = "cutover_reminders"
_SILENT = {"delivery_mode": "when_it_comes_up", "trigger": None}


@dataclass(frozen=True, slots=True)
class ReminderReport:
    """Counts, and the cases still waiting for the operator. The proof fails while one waits."""

    kept: int
    revised: int
    created: int
    ended: int
    silenced: int
    proactive: int
    questions: tuple[ReminderQuestion, ...]
    unruled: tuple[ReminderQuestion, ...]


async def settle_reminders(
    engine: AsyncEngine, *, stop: datetime, places: Mapping[tuple[str, str], Place],
    person: Callable[[str], str], rulings: ReminderRulings | None = None,
) -> ReminderReport:
    """Keep, create, end or silence intentions after production's reminders at the stop.

    `places` maps each (platform, conversation) to its unit and room, `person` merges identities.
    """
    async with engine.begin() as conn:
        await check_head(conn, head_revision(), "target")
        if await conn.scalar(sa.select(sa.exists().where(INTENTION.c.writer == _WRITER))):
            raise GraphImportError("reminders_settled", "this database's reminders are settled")
        hidden = await _hidden_open(conn, person)
        plan = plan_reminders(
            await _reminders(conn, places, person), await _open_intentions(conn, person),
            withdrawn=[*hidden, *await _deleted_open(conn, person)], stop=stop,
            rulings=rulings or ReminderRulings(),
        )
        kept = revised = created = 0
        for item in plan.kept:
            if item.intention is None:
                await _create(conn, item)
                created += 1
            elif item.reminder.due_at <= stop or not await _starts_there(conn, item):
                await _revise(conn, item.place, item.intention, stop, {"trigger": item.trigger})
                revised += 1
            else:
                kept += 1
        for end in plan.ended:
            await conn.execute(sa.update(INTENTION).where(
                INTENTION.c.unit == end.place.unit, INTENTION.c.id == end.intention,
            ).values(state="ended", ending=end.ending, ended_at=end.at))
        for silent in plan.silenced:
            await _revise(conn, silent.place, silent.id, stop, _SILENT)
        # A hidden one keeps its schedule, and would speak again if it were ever shown.
        for gone in hidden:
            await conn.execute(sa.update(INTENTION).where(
                INTENTION.c.unit == gone.place.unit, INTENTION.c.id == gone.id,
            ).values(state="ended", ending="dropped", ended_at=stop))
    return ReminderReport(
        kept, revised, created, len(plan.ended) + len(hidden), len(plan.silenced), plan.proactive,
        plan.questions, plan.unruled,
    )


async def _reminders(
    conn: AsyncConnection, places: Mapping[tuple[str, str], Place], person: Callable[[str], str],
) -> list[ProductionReminder]:
    rows = (await conn.execute(sa.select(REMINDERS))).all()
    reminders = [_row_to_reminder(row) for row in rows]
    return [
        ProductionReminder(
            replace(row, requester_person_id=person(row.requester_person_id)),
            places.get((row.platform, row.conversation_id)),
        ) for row in reminders
    ]


async def _open_intentions(
    conn: AsyncConnection, person: Callable[[str], str],
) -> list[OpenIntention]:
    i = INTENTION.c
    return _as_open((await conn.execute(sa.select(
        i.id, i.unit, i.origin_room, i.owed_to, i.trigger,
    ).where(
        i.state == "open", i.delivery_mode == "choose_moment", visible_to_reads(INTENTION),
    ))).mappings(), person)


async def _hidden_open(
    conn: AsyncConnection, person: Callable[[str], str],
) -> list[OpenIntention]:
    """Open ones a read may no longer show."""
    i = INTENTION.c
    return _as_open((await conn.execute(sa.select(
        i.id, i.unit, i.origin_room, i.owed_to, i.trigger,
    ).where(
        i.state == "open", i.delivery_mode == "choose_moment", ~visible_to_reads(INTENTION),
    ))).mappings(), person)


async def _deleted_open(
    conn: AsyncConnection, person: Callable[[str], str],
) -> list[OpenIntention]:
    """Tombstones that were open: their schedule is only in their history."""
    i, h = INTENTION.c, ROW_HISTORY.c
    was = h.image
    deleted = sa.select(
        i.id, i.unit, i.origin_room, i.owed_to, was["trigger"].label("trigger"),
    ).join(ROW_HISTORY, sa.and_(
        h.table_name == INTENTION.name,
        h.row_key == sa.func.jsonb_build_object("id", i.id, "unit", i.unit),
    )).where(
        i.state == "tombstoned", was["state"].astext == "open",
        was["delivery_mode"].astext == "choose_moment",
    )
    return _as_open((await conn.execute(deleted)).mappings(), person)


def _as_open(rows: Iterable[Any], person: Callable[[str], str]) -> list[OpenIntention]:
    return [
        OpenIntention(
            row["id"], Place(row["unit"], row["origin_room"] or ""), person(row["owed_to"]),
            row["trigger"],
        ) for row in rows
    ]


async def _starts_there(conn: AsyncConnection, item: Kept) -> bool:
    i = INTENTION.c
    held = await conn.scalar(sa.select(i.trigger).where(
        i.unit == item.place.unit, i.id == item.intention,
    ))
    if item.reminder.series is None:
        return True
    return decode_time_trigger(held) == decode_time_trigger(item.trigger)


async def _create(conn: AsyncConnection, item: Kept) -> None:
    row = item.reminder
    owed = row.requester_person_id
    source = row.series.id if row.series else row.id
    graph_id = _derived("reminder", str(source))
    if not await insert_agenda_intention(conn, graph_id, {
        "unit": item.place.unit, "origin_room": item.place.room,
        "lineage": Lineage.of({BODY: ()}).to_json(), "identities": [owed],
        "owner": "nora", "owed_to": owed, "asserted_at": row.created_at,
        "done_when_form": "act_event", "done_when": {"own_delivery": True},
        "delivery_mode": "choose_moment", "trigger": item.trigger,
    }, text=row.text, writer=_WRITER):
        raise GraphImportError("reminders_settled", f"{graph_id} is there already")


async def _revise(
    conn: AsyncConnection, place: Place, intention_id: str, at: datetime,
    changes: Mapping[str, Any],
) -> None:
    """Replace the row by a revision that keeps its evidence and its other relations."""
    i, e = INTENTION.c, EDGE.c
    old = (await conn.execute(sa.select(INTENTION).where(
        i.unit == place.unit, i.id == intention_id,
    ).with_for_update())).mappings().one()
    new_id = _derived("revision", intention_id)
    await _register(conn, place.unit, "intention", new_id)
    await conn.execute(sa.insert(INTENTION).values({
        **old, "id": new_id, "replaces": intention_id, "asserted_at": at, "writer": _WRITER,
        **changes,
    }))
    await conn.execute(sa.update(INTENTION).where(
        i.unit == place.unit, i.id == intention_id,
    ).values(state="superseded"))
    edges = (await conn.execute(sa.select(EDGE).where(
        e.unit == place.unit, e.src_id == intention_id, e.state == "live",
    ).order_by(e.id))).mappings().all()
    for edge in edges:
        edge_id = _derived("edge", edge["id"]).replace("intention:", "edge:", 1)
        await _register(conn, place.unit, "edge", edge_id)
        await conn.execute(sa.insert(EDGE).values({
            **edge, "id": edge_id, "src_id": new_id, "asserted_at": at, "writer": _WRITER,
        }))


async def _register(conn: AsyncConnection, unit: str, kind: str, graph_id: str) -> None:
    await conn.execute(sa.insert(REGISTRY).values(
        id=graph_id, unit=unit, kind=kind, table_name=kind,
    ))


def _derived(role: str, key: str) -> str:
    return f"intention:{uuid5(NAMESPACE_URL, f'nora/cutover/{role}/{key}').hex}"

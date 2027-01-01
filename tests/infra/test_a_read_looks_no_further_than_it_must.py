"""How far a search for rows looks: as far as rows are missing, and not as far as there are any.
Generated rows, real Postgres; statements and opened rows are counted, and no time is taken."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa

from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_find import SPARE, TAKEN
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from tests.infra.test_graph_query_seed_window import _engine
from tests.infra.test_pass_anchors import pointers
from tests.infra.test_retrieval_scope import AT, OTHER, PERSON, READ, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

ABOUT = {PERSON: "person-here", OTHER: "person-other"}
_LIKE_IT = """
    INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table}, to_jsonb(r)
        || jsonb_build_object('{key}', r.{key} || '-' || n) || {more})).*
    FROM {table} r, generate_series(1, 2000) n WHERE r.{key} = :like"""
#: Every other one was said in a room that is closed here.
_AGED = """jsonb_build_object('asserted_at', r.asserted_at - n * interval '5 minutes',
    'occurred_at', r.occurred_at - n * interval '5 minutes', 'origin_room',
    CASE WHEN n % 2 = 1 THEN 'signal:nobody-here' ELSE r.origin_room END)"""


async def _notes_about_a_few(scenario: Any) -> tuple[str, ...]:
    """Notes that are all about the same two people, each of whom said very much since."""
    await pointers(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for base, (person, pointer) in enumerate(ABOUT.items(), 1):
            await scenario.item(f"said-{person}", person=person, at=AT - timedelta(minutes=1))
            await write_edge(
                scenario, f"said-{person}", pointer, "about",
                occurred_at=AT - timedelta(minutes=1), origin_room=f"signal:{READ.conversation_id}")
            for table, key, like, more in (
                ("registry", "id", f"said-{person}", "'{}'"),
                ("registry", "id", f"edge:about:said-{person}:{pointer}", "'{}'"),
                ("messages", "graph_id", f"said-{person}", _AGED + f""" || jsonb_build_object(
                    'id', {base}00000 + n, 'msg_id', r.graph_id || '-' || n)"""),
                ("edge", "id", f"edge:about:said-{person}:{pointer}", _AGED
                    + " || jsonb_build_object('src_id', r.src_id || '-' || n)"),
            ):
                await conn.execute(
                    sa.text(_LIKE_IT.format(table=table, key=key, more=more)), {"like": like})
    notes = tuple(f"note-{n}" for n in range(6))
    for n, note in enumerate(notes):
        await scenario.claim(note, asserted_at=AT - timedelta(days=9, hours=n), identities=[PERSON])
        for pointer in ABOUT.values():
            await write_edge(scenario, note, pointer, "about")
    async with scenario.engine.begin() as conn:
        await conn.exec_driver_sql("ANALYZE")
    return notes


async def test_what_came_after_notes_about_a_few_people_is_asked_for_once(scenario):
    notes, pages, opened = await _notes_about_a_few(scenario), list[int](), list[int]()

    def asked(_conn: Any, clause: Any, _many: Any, params: dict[str, Any], *_: Any) -> None:
        if TAKEN.key in params:
            pages.append(params[TAKEN.key])

    sa.event.listen(scenario.engine.sync_engine, "before_execute", asked)
    async with _engine(scenario).open_audience(
        READ, frozenset(), GraphReadTime(AT), GraphReadBudget(80, 80, 512, 80, 12),
    ) as read:
        real = read._open

        async def counted(ids: tuple[str, ...], *more: Any) -> Any:
            opened.append(len(ids))
            return await real(ids, *more)

        read._open = counted
        later = await later_evidence(read, notes, AT)
    assert later.stop is not None and later.stop.cause == "range_candidates"
    # Every place has an item of its own, though each comes by its speaker and by a link, and half
    # of them were said where these readers are not.
    assert len({row.graph_id for _, row in later.values}) == 80
    assert len(pages) == 1 and pages[0] < 200, pages
    assert sum(opened[1:]) <= 80 + 1 + SPARE, opened

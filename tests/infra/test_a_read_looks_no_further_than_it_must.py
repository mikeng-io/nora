"""How far a search for rows looks: as far as rows are missing, and not as far as there are any.
Generated rows, real Postgres; statements and opened rows are counted, and no time is taken."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory.adapters.query_engine_evidence import later_evidence
from nora.memory.adapters.query_engine_find import SPARE, TAKEN, apart, find
from nora.memory.adapters.query_engine_matches import claim_seeds
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, SeedWindow
from nora.memory.domain.retrieval import RetrievalUnavailableError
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


async def test_a_claim_that_is_kept_back_takes_no_turn(scenario):
    """Nobody can tell in SQL that it is closed, for it was written in a room that is open."""
    await pointers(scenario)
    for n in range(8):
        for who, pointer in ABOUT.items():
            await scenario.claim(f"{pointer}-{n}", part="fact", identities=[who],
                                 asserted_at=AT - timedelta(hours=n + 1))
            await write_edge(scenario, f"{pointer}-{n}", pointer, "about")
    time = GraphReadTime(AT, seed_window=SeedWindow(AT - timedelta(days=9), AT))

    async def seeds() -> tuple[str, ...]:
        async with _engine(scenario).open_audience(
            READ, frozenset(), time, GraphReadBudget(80, 80, 512, 80, 12),
        ) as read:
            return (await claim_seeds(read, tuple(ABOUT.values()), 6)).ids

    alone = await seeds()
    assert sorted(alone) == sorted(f"{who}-{n}" for who in ABOUT.values() for n in range(3))
    for n in range(4):
        await scenario.claim(f"closed-{n}", part="fact", identities=[PERSON], asserted_at=AT,
                             lineage=Lineage.of({ROW: [message("signal:nobody-here")]}).to_json())
        await write_edge(scenario, f"closed-{n}", ABOUT[PERSON], "about")
    assert await seeds() == alone


@pytest.mark.parametrize("left", [2.0, 0.8])
async def test_a_search_apart_ends_by_itself_and_what_was_read_before_stands(scenario, left):
    """Also where most of the time is gone: a statement that is cancelled takes its connection."""
    await scenario.claim("note")
    slow = sa.select(CLAIM.c.id).where(sa.func.pg_sleep(20).is_not(None)).order_by(CLAIM.c.id)
    async with _engine(scenario).open_audience(
        READ, frozenset(), GraphReadTime(AT + timedelta(days=1)), GraphReadBudget(8, 8, 8, 8, 2),
    ) as read:
        now = asyncio.get_running_loop().time()
        # As it is where nothing stretches the time of a test.
        read._deadline = now + left
        read._budget = SimpleNamespace(anchors=8, candidates=8, edges=8, rows=8, seconds=2)
        with pytest.raises(RetrievalUnavailableError, match="statement_timeout"):
            async with apart(read):
                (await find(read, slow, None)).complete()
        assert [row.graph_id for row in (await read.open_rows(("note",))).values] == ["note"]


async def test_what_is_asked_for_after_a_read_is_over_says_so(scenario):
    """Its snapshot is gone then, so that what is found could be of another moment."""
    await scenario.claim("note")
    async with _engine(scenario).open_audience(
        READ, frozenset(), GraphReadTime(AT + timedelta(days=1)), GraphReadBudget(8, 8, 8, 8, 2),
    ) as read:
        notes = sa.select(CLAIM.c.id).order_by(CLAIM.c.id)
        assert len((await find(read, notes, None)).complete()) == 1
        read.close()
        with pytest.raises(RetrievalUnavailableError, match="snapshot_closed"):
            (await find(read, notes, None)).complete()

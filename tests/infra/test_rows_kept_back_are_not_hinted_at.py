"""What a reader can notice of rows that are kept back: not that there are any, nor how many."""

from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory.adapters.query_engine_find import find
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from tests.infra.test_graph_query_seed_window import _engine
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, READ, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

_CLOSED = f"signal:{OTHER_ROOM}-closed"


async def _ask(scenario, places, within):
    budget = GraphReadBudget(64, 128, 64, 64, 12)
    newest = sa.select(CLAIM.c.id).where(CLAIM.c.unit == UNIT).order_by(CLAIM.c.asserted_at.desc())
    async with _engine(scenario).open_audience(
        READ, frozenset(), GraphReadTime(AT + timedelta(days=1)), budget,
    ) as read:
        found = (await find(read, newest, places, within=within)).answer()
    return found.status, [row.graph_id for row in found.values], found.stop, found.cause


@pytest.mark.parametrize(("places", "within"), [(2, 3), (2, 2), (10, 3), (None, 3), (None, 10)])
async def test_rows_kept_back_change_nothing_a_reader_can_see(scenario, places, within):
    for n in range(4):
        await scenario.claim(f"open-{n}", asserted_at=AT - timedelta(hours=2 * n))
    before = await _ask(scenario, places, within)
    assert before[1]
    # One before, between and after each that may be told, and many past the bound itself.
    for n in range(40):
        await scenario.claim(f"closed-{n}", asserted_at=AT + timedelta(hours=1 - n),
                             origin_room=_CLOSED)
    assert await _ask(scenario, places, within) == before


async def test_more_that_may_be_told_than_a_read_looks_at_is_said(scenario):
    for n in range(4):
        await scenario.claim(f"open-{n}", asserted_at=AT - timedelta(hours=n))
    assert (await _ask(scenario, None, 4))[2] is None
    *_, stop, cause = await _ask(scenario, None, 3)
    assert (stop.cause, cause) == ("range_candidates", None)

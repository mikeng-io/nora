"""An entity learns names in place. A read at a clock knows it by those it had then: in what it
shows, in each search, and among the entities near to what came in."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import ENTITY
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory.adapters.query_engine_entities import nearest_entities
from nora.memory.domain.query_engine import GraphReadTime
from tests.infra.test_clock_projection import (
    BUDGET,
    MODEL,
    _at,
    _axis,
    _embed,
    _exact,
    _found,
    _graph,
    _ranked,
    _read,
    _text_at,
)
from tests.infra.test_retrieval_scope import READ
from tests.infra.test_retrieval_scope import scenario as scenario

BEFORE, AFTER = _at(11, 0), _at(13, 0)


@pytest.fixture
async def pot(scenario):
    """Since ten it is called hotpot, and since twelve also steamboat; another thing stays."""
    for key, name in (("pot", "hotpot"), ("oven", "oven")):
        await scenario.entity(key, name=name, aliases=["the pan"], asserted_at=_at(10, 0),
                              exposure="external")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == "pot").values(
            aliases=["the pan", "steamboat"]))
    await _embed(scenario, {"pot": _axis(0), "oven": _axis(1)})
    return scenario


async def _dated(scenario) -> None:
    """The versions were written when it was named, as they are outside a pass over the past."""
    h = ROW_HISTORY.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        for op, since in (("insert", _at(10, 0)), ("update", _at(12, 0))):
            await conn.execute(sa.update(ROW_HISTORY).where(
                h.table_name == "entity", h.op == op).values(recorded_at=since))
        await conn.execute(sa.update(ROW_HISTORY).where(
            h.table_name == "entity", h.superseded_at.is_not(None)).values(
            superseded_at=_at(12, 0)))


async def _near(scenario, clock) -> set[str]:
    async with _graph(scenario).open_audience(
            READ, frozenset(), GraphReadTime(clock, event_ceiling=clock), BUDGET) as read:
        return {row.graph_id for row in (await nearest_entities(read, _axis(0), MODEL, 5)).values}


@pytest.mark.parametrize("dated", [True, False], ids=["as it was written", "by a past pass"])
async def test_a_name_that_came_after_the_clock_is_not_known_at_it(pot, dated):
    if dated:
        await _dated(pot)
    [row] = (await _read(pot, BEFORE, "pot")).rows
    assert row.content == {"name": "hotpot", "aliases": ["the pan"]}
    assert "steamboat" not in await _text_at(pot, BEFORE, "pot")
    assert "pot" not in (await _found(pot, BEFORE, query="steamboat"))[1]
    assert "pot" not in await _exact(pot, BEFORE, "steamboat")
    assert "pot" not in await _ranked(pot, BEFORE, "steamboat")
    # It is still found by what it was called, and its vector is one of the names of today.
    assert "pot" in (await _found(pot, BEFORE, query="hotpot"))[1]
    assert "pot" in await _exact(pot, BEFORE, "hotpot")
    assert "pot" in await _ranked(pot, BEFORE, "hotpot")
    assert (await _found(pot, BEFORE, vector=_axis(0)))[1] == ("oven",)
    assert "pot" not in await _ranked(pot, BEFORE, "x", vector=_axis(0))
    assert await _near(pot, BEFORE) == {"oven"}


async def test_a_name_that_was_there_at_the_clock_is_known_in_each_read(pot):
    await _dated(pot)
    for clock in (AFTER, None):
        [row] = (await _read(pot, clock, "pot")).rows
        assert row.content == {"name": "hotpot", "aliases": ["the pan", "steamboat"]}
        assert "pot" in (await _found(pot, clock, query="steamboat"))[1]
    assert "pot" in await _exact(pot, AFTER, "steamboat")
    assert "pot" in await _ranked(pot, AFTER, "x", vector=_axis(0))
    assert await _near(pot, AFTER) == {"pot", "oven"}


async def test_without_any_version_only_the_first_name_is_known_at_a_clock(pot):
    async with pot.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await conn.execute(sa.delete(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "entity", ROW_HISTORY.c.op == "insert"))
    [row] = (await _read(pot, BEFORE, "pot")).rows
    assert (row.content["name"], row.content["aliases"]) == ("hotpot", None)

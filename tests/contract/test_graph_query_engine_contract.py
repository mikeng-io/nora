"""Graph read contracts exercised against committed synthetic graph rows."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import _graph_keys, read_revocations_in
from nora.infra.sql.schema import ROW_HISTORY
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.subject import sandbox_as_of
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    PERSON,
    READ,
    UNIT,
    claim_values,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario

_BEFORE = "revision-before"
_AFTER = "revision-after"
_CONTROL = "unrelated-claim"
_DEPENDENT = "separate-dependent-claim"
_SENTINEL = {"text": "generated forgotten claim content"}


async def _revise(scenario, before, after):
    await scenario.graph.revise(CLAIM, claim_values(
        after, replaces=before, occurred_at=AT + timedelta(seconds=1),
        content=_SENTINEL, identities=[PERSON],
    ))


async def _graph_ids(scenario, *ids, **kwargs):
    bounds = kwargs.pop("bounds", BOUNDS)
    result = await scenario.service().retrieve(READ, references(*ids), bounds, **kwargs)
    assert result.status in {"ok", "partial"}, result
    return {row.graph_id for row in result.rows}


async def _revision_history(scenario):
    h = ROW_HISTORY.c
    async with scenario.engine.connect() as conn:
        rows = await conn.execute(sa.select(h.image, h.recorded_at, h.superseded_at, h.op).where(
            h.table_name == "claim", h.image["id"].astext == _BEFORE,
        ).order_by(h.id))
        return rows.all()


@pytest.mark.parametrize("action", ["forget-head", "hide-head", "forget-predecessor"],
                         ids=lambda action: f"revocation-structure-{action}")
async def test_current_claim_revocation_applies_in_all_modes(
    scenario, clean_pg_url, pg_template, action,
):
    await scenario.claim(_BEFORE, content=_SENTINEL, identities=[PERSON])
    await scenario.claim(_CONTROL)
    cut = await scenario.now()
    await _revise(scenario, _BEFORE, _AFTER)
    await scenario.claim(_DEPENDENT)
    # A held edge can predate the admission rule that restricts citation targets.
    await write_edge(scenario, _DEPENDENT, _AFTER, "cites")
    assert await _graph_ids(scenario, _AFTER, _CONTROL, _DEPENDENT) == {
        _AFTER, _CONTROL, _DEPENDENT,
    }
    predecessor_history = await _revision_history(scenario)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    if action == "hide-head":
        await intake.dispute(unit=UNIT, author=PERSON, claim_id=_AFTER, at=AT)
    else:
        target = _BEFORE if action == "forget-predecessor" else _AFTER
        await intake.forget(unit=UNIT, author=PERSON, targets=(target,), at=AT)

    assert await _revision_history(scenario) == predecessor_history
    assert await _graph_ids(scenario, _AFTER, _CONTROL, _DEPENDENT) == {_CONTROL, _DEPENDENT}
    dependent = await scenario.service().retrieve(READ, references(_DEPENDENT), BOUNDS)
    (retained,) = dependent.rows
    assert not retained.evidence
    assert not retained.edges
    assert await _graph_ids(scenario, _BEFORE, _CONTROL, as_of=cut) == {_CONTROL}
    replay = replace(BOUNDS, ceiling=AT + timedelta(seconds=2))
    assert await _graph_ids(scenario, _AFTER, _CONTROL, bounds=replay) == {_CONTROL}
    async with scenario.engine.connect() as conn:
        live_overlay = await read_revocations_in(conn)
        previous_keys = await _graph_keys(conn, indexed=False)
        assert live_overlay.keys == previous_keys
        assert (UNIT, "graph", _BEFORE) in live_overlay.keys
        assert (UNIT, "graph", _AFTER) in live_overlay.keys
        indexed = await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
            GRAPH_SEARCH.c.unit == UNIT,
        ))
        assert set(indexed) == {_CONTROL, _DEPENDENT}

    async with sandbox_as_of(clean_pg_url, cut, template=pg_template) as (url, _report):
        held = create_sql_engine(url)
        try:
            assert await _graph_ids(replace(scenario, engine=held), _BEFORE, _CONTROL) == {_CONTROL}
        finally:
            await held.dispose()


async def test_revision_appended_after_forgetting_predecessor_inherits_hide(scenario):
    await scenario.claim(_BEFORE, content=_SENTINEL, identities=[PERSON])
    await _revise(scenario, _BEFORE, _AFTER)
    await scenario.claim(_CONTROL)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=(_BEFORE,), at=AT)
    appended = "revision-appended"
    await _revise(scenario, _AFTER, appended)
    assert await _graph_ids(scenario, appended, _CONTROL) == {_CONTROL}
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(CLAIM.c.state).where(
            CLAIM.c.unit == UNIT, CLAIM.c.id == appended,
        )) == "hidden"
        indexed = await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
            GRAPH_SEARCH.c.unit == UNIT,
        ))
        assert set(indexed) == {_CONTROL}

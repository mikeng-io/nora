"""A recurring series ends achieved only when each occurrence has its own fulfilling delivery."""

# ruff: noqa: F811 - pytest resolves imported fixture names.

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_RESTORE_REVOCATION,
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.adapters.delivery_arbitration import SqlDeliveryHistory
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.app.condition_matcher import ConditionMatcher
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from nora.memory.wire import condition_matcher
from tests.infra.test_act_envelope import PASS
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _endings, _head, _health, _intention
from tests.infra.test_item_registration import (
    _AT,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    _Writer,
    engine,  # noqa: F401
)

_DELIVERED, _HEADS_UP, _UNCERTAIN = (True, "done"), (False, "done"), (True, "uncertain")
_FIRST = _AT + timedelta(hours=1)
_TEXT = "I accept the generated option."


def _delivery(index: int, ordinal: int = 0, fulfils: bool = True) -> Act:
    """A send by the pass that claimed occurrence `index`, stamped with that pass."""
    context = replace(PASS, unit=_UNIT, pass_id=f"series-pass-{index}", room=f"signal:{_ROOM}")
    return Act(ActIdentity("platform.reply", context.pass_id, ordinal), "delivery",
               f"signal:{_ROOM}", ActAuthority(_UNIT, _PERSON, "series", context.room, context),
               "unknown", fulfils=fulfils)


async def _occurrence(engine, index, steps):
    """One owed occurrence: its due row, its closed claim and its pass's sends."""
    at = _FIRST + timedelta(hours=index)
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "intention_due", "series", at, "clock", occurrence=at.isoformat(),
        ))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=_UNIT, kind="intention_due", graph_id="series", occurrence=at.isoformat(),
            claimant="proactive", pass_id=f"series-pass-{index}", state="closed",
            claimed=at, settled=at,
        ))
    store = SqlActStore(engine, _registration())
    for ordinal, (fulfils, verdict) in enumerate(steps):
        act = _delivery(index, ordinal, fulfils)
        assert await store.reserve(act)
        await store.observe(act, Outcome(verdict))


async def _series(engine, occurrences, form="act_event", value=None, *, rule=None, **fields):
    await _intention(engine, "series", form, value or {"own_delivery": True}, trigger={
        "kind": "time", "at": _FIRST.isoformat(), "zone": "UTC",
        "recurrence": {"every": "hourly", "count": len(occurrences), **(rule or {})},
    }, deadline=_FIRST + timedelta(days=1), **fields)
    await _health(engine, "signal", "up")
    for index, steps in enumerate(occurrences):
        await _occurrence(engine, index, steps)


async def _outcome(engine, index):
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.graph_id).join(
            NORA_ACT, NORA_ACT.c.id == NORA_ACT_OUTCOME.c.act_id,
        ).where(NORA_ACT.c.id == _delivery(index).identity.id))


async def _close(engine, witness):
    async with engine.begin() as conn:
        batch = SqlIntentionBatch(conn, SqlCognitiveGraph(engine))
        row = await batch.one(_UNIT, "series")
        assert row is not None
        return await ConditionMatcher().close(batch, row, witness)


@pytest.mark.parametrize(("occurrences", "ending"), [
    (((_DELIVERED,), (), (_DELIVERED,)), None),
    (((_UNCERTAIN,), (_DELIVERED,)), None),
    (((_HEADS_UP,), (_DELIVERED,)), None),
    (((_DELIVERED,), (_DELIVERED,), (_DELIVERED,)), "achieved"),
], ids=["delivered-silent-delivered", "uncertain-delivered", "heads-up-then-silence",
        "all-delivered"])
async def test_a_series_is_achieved_only_when_each_occurrence_has_its_own_delivery(
    engine, occurrences, ending,
):
    await _series(engine, occurrences)
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": ending}


@pytest.mark.parametrize(("occurrences", "ending"), [
    (((), (_DELIVERED,), ()), "achieved"),
    (((), ()), None),
    (((), (_HEADS_UP,)), None),
    (((), (_UNCERTAIN,)), None),
], ids=["silent-then-told", "never-told", "heads-up-only", "uncertain-only"])
async def test_a_repeating_look_ends_with_its_first_fulfilling_delivery(
    engine, occurrences, ending,
):
    """A daily price check told its person of the sale and went on looking for months."""
    await _series(engine, (*occurrences, ()), rule={"count": 9, "stop_after_delivery": True})
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": ending}


@pytest.mark.parametrize(("stops", "sent", "prior"), [
    (True, _DELIVERED, "already_delivered"),
    (True, _UNCERTAIN, None),
    (True, _HEADS_UP, None),
    (False, _DELIVERED, None),
], ids=["look-told", "look-uncertain", "look-heads-up", "reminder-every-time"])
async def test_a_look_that_has_told_starts_no_later_pass_before_it_is_ended(
    engine, stops, sent, prior,
):
    """Two looks queued together: the second ran after the first had told the person."""
    await _series(engine, ((sent,),), rule={"count": 2, "stop_after_delivery": stops})
    second = _FIRST + timedelta(hours=1)
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            _UNIT, "intention_due", "series", second, "clock", occurrence=second.isoformat()))
    due = await SqlProactiveClaims(engine).due_intentions(second)
    assert [row.occurrence for row in due] == ([] if prior else [second.isoformat()])
    evidence = await SqlDeliveryHistory(engine).read(
        _UNIT, "series", {f"signal:{_ROOM}"}, occurrence=second.isoformat())
    assert evidence is not None and evidence.current
    assert evidence.prior == prior


async def test_a_revoked_delivery_outcome_leaves_its_occurrence_owed(engine):
    await _series(engine, ((_DELIVERED,), (_DELIVERED,)))
    async with engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=_UNIT, key_kind="graph", key_value=await _outcome(engine, 0)))
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": None}


async def test_an_owed_series_still_drops_when_its_drop_when_is_met(engine):
    head = await _head(engine, "create", "open")
    drop = {"graph_id": head["graph_id"], "path": ["source_state", "state"], "equals": "open"}
    await _series(engine, ((_DELIVERED,), ()), drop_when=drop, drop_when_form="predicate")
    await condition_matcher(engine).run_once()
    assert await _endings(engine) == {"series": "dropped"}


async def _stored_series(engine, shape, mode, owed):
    """A recurring row written before admission refused its shape, with its done-when met."""
    if shape == "predicate":
        head = await _head(engine, "create", "open")
        form, value = "predicate", {
            "graph_id": head["graph_id"], "path": ["source_state", "state"], "equals": "closed",
        }
    elif shape == "answer":
        text = {"text": _TEXT} if mode == "automatic" else {}
        form, value = "identity_event", {
            "identity_id": _PERSON, "platform": "signal", "room": _ROOM, **text,
        }
    else:
        form, value = "act_event", {"act_id": _delivery(0).identity.id}
    await _series(engine, ((_DELIVERED,), () if owed else (_DELIVERED,)), form, value)
    if shape == "predicate":
        return (await _head(engine, "revise", "closed"))["graph_id"]
    if shape == "answer":
        writer = _Writer(engine, _registration())
        records = SqlRecordStore(engine, registration=writer.registration)
        message = await records.append(
            message=replace(writer._message(), body=_TEXT), person_id=_PERSON,
        )
        return (await _rows(engine, MESSAGES))[message]["graph_id"]
    return await _outcome(engine, 0)


@pytest.mark.parametrize("owed", [True, False], ids=["owed", "all-delivered"])
@pytest.mark.parametrize("mode", ["automatic", "explicit"])
@pytest.mark.parametrize("shape", ["named-act", "answer", "predicate"])
async def test_a_stored_series_of_any_shape_achieves_only_with_every_occurrence_delivered(
    engine, shape, mode, owed,
):
    witness = await _stored_series(engine, shape, mode, owed)
    if mode == "automatic":
        await condition_matcher(engine).run_once()
    else:
        decision = await _close(engine, witness)
        expected = "closing_evidence_not_met" if owed else None
        assert (decision.reason if decision else None) == expected
    assert await _endings(engine) == {"series": None if owed else "achieved"}

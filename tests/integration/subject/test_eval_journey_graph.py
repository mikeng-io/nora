"""Fail-closed owner waits and graph predicates on generated Postgres rows."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.frontdoor import Admitted
from evals.journey_graph import Cause, JourneyGraph
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.memory import Act, ActAuthority, ActEnvelope, DebriefObligation, Outcome
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.domain.acts import ActIdentity
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import envelope
from nora.subject.sandbox import sandbox_as_of
from tests.infra.test_graph_debrief import CONTEXT, wiring
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT, claim_values, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario

_DRIVER = SimpleNamespace(task=None)
_ROOM = ("signal", ROOM)


async def test_released_proactive_claim_keeps_waiting(scenario):
    await seed_due(scenario, **{"pass": "origin"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("message", Cause(passes=("origin",)), {"due": "intention"}, 1)
    claims = SqlProactiveClaims(scenario.engine)
    due, = await claims.due_intentions(DUE)
    first = await claims.claim(due, DUE)
    assert first is not None and await claims.settle(first, DUE) == "released"
    with pytest.raises(EvidenceError, match="proactive_settled did not settle") as fault:
        await graph.wait(_DRIVER, "proactive_settled", "due", 0.15)
    assert "graph_stimulus_claim state=released" in str(fault.value)
    assert f"claimed={DUE.isoformat()}" in str(fault.value)
    second = await claims.claim(due, DUE)
    assert second is not None and second.pass_id != first.pass_id
    _, store = wiring(scenario)
    context = replace(CONTEXT, pass_id=second.pass_id, occasion="proactive")
    authority = ActAuthority(UNIT, intention=due.intention, room=ROOM, pass_context=context)
    await ActEnvelope(store).record_silence(authority, reason="deliberate")
    assert await claims.settle(second, DUE) == "closed"
    settled = await graph.wait(_DRIVER, "proactive_settled", "due", 1)
    assert settled.state == "silent" and settled.reason == "deliberate"
    assert settled.receipt["retry_passes"] == [first.pass_id]


async def test_pending_debrief_waits_for_its_exact_obligation(scenario):
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    identity = "generated-pass"
    await graph.record("message", Cause(passes=(identity,)), {"pass": "pass"}, 1)
    debrief, _ = wiring(scenario)
    other = DebriefObligation(UNIT, f"signal:{ROOM}", "other-pass", "called", None, AT, None, None)
    target = replace(other, pass_id=identity)
    assert await debrief.store.begin(other)
    await debrief.store.settle(other, AT)
    with pytest.raises(EvidenceError, match="debrief_obligation no matching row"):
        await graph.wait(_DRIVER, "debrief_settled", "pass", 0.15)
    assert await debrief.store.begin(target)
    with pytest.raises(EvidenceError, match="debrief_settled did not settle") as fault:
        await graph.wait(_DRIVER, "debrief_settled", "pass", 0.15)
    detail = str(fault.value)
    assert "debrief_obligation state=pending" in detail
    assert "attempts=1" in detail and "settled=None" in detail
    assert f"created={AT.isoformat()}" in detail
    await debrief.store.settle(target, AT)
    settled = await graph.wait(_DRIVER, "debrief_settled", "pass", 1)
    assert settled.receipt == {"pass": target.pass_id, "state": "settled", "attempts": 1}


async def test_open_intention_is_not_a_terminal_ending(scenario):
    await seed_due(scenario, **{"pass": "origin"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("message", Cause(passes=("origin",)), {"due": "intention"}, 1)
    assert await graph.matches("intention", {"ref": "due", "state": "open"})
    with pytest.raises(EvidenceError, match="intention_ended did not settle") as fault:
        await graph.wait(_DRIVER, "intention_ended", "due", 0.15)
    assert "intention state=open" in str(fault.value)
    assert "ended_at=None" in str(fault.value)


async def test_ambiguous_capture_errors_when_two_canonical_rows_share_a_cause(scenario):
    await scenario.claim("first", **{"pass": "cause"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("first", Cause(passes=("cause",)), {"fact": "claim"}, 1)
    assert graph.ref("fact", "claim").id == "first"
    await scenario.claim("second", **{"pass": "cause"})
    with pytest.raises(EvidenceError, match="ambiguous graph capture"):
        await graph.record("second", Cause(passes=("cause",)), {"ambiguous": "claim"}, 1)


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("kind", ["intention", "claim", "lesson"])
async def test_journey_capture_never_records_a_forgotten_graph_id(
    scenario, clean_pg_url, pg_template, mode, kind,
):
    for label in ("affected", "control"):
        if kind == "intention":
            await seed_due(scenario, label, **{"pass": f"{label}-pass"})
        else:
            await scenario.claim(label, part="lesson" if kind == "lesson" else "fact",
                                 **{"pass": f"{label}-pass"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("before", Cause(passes=("affected-pass",)), {"before": kind}, 1)
    assert graph.ref("before", kind).id == "affected"
    cut = await scenario.now()
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=("affected",), at=AT,
    )

    async def check():
        await graph.record("control", Cause(passes=("control-pass",)), {"control": kind}, 1)
        assert graph.ref("control", kind).id == "control"
        with pytest.raises(EvidenceError, match="graph capture found no canonical row"):
            await graph.record("after", Cause(passes=("affected-pass",)), {"after": kind}, 0.2)

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            graph.engine = create_sql_engine(url)
            try:
                await check()
            finally:
                await graph.engine.dispose()
    else:
        await check()


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_journey_due_time_is_unavailable_after_forget(
    scenario, clean_pg_url, pg_template, mode,
):
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    for label in ("affected", "control"):
        pass_id = f"{label}-pass"
        await seed_due(scenario, label, **{"pass": pass_id})
        await graph.record(label, Cause(passes=(pass_id,)), {label: "intention"}, 1)
        assert await graph.due_of(label) == DUE
    cut = await scenario.now()
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=("affected",), at=AT,
    )

    async def check():
        assert await graph.due_of("control") == DUE
        with pytest.raises(EvidenceError, match="requires an open time-triggered intention"):
            await graph.due_of("affected")

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            graph.engine = create_sql_engine(url)
            try:
                await check()
            finally:
                await graph.engine.dispose()
    else:
        await check()


async def _admitted(scenario, key):
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == key))).mappings().one()
    incoming = envelope(SimpleNamespace(_account_key="generated"), ROOM, row["ts"])
    return Admitted(replace(incoming, message={
        **incoming.message, "sender_id": row["sender_id"], "message_id": "",
    }), {}, [])


async def test_lesson_check_requires_the_source_citation_and_the_later_pass_dependence(scenario):
    await scenario.item("correction")
    await scenario.item("unrelated")
    await scenario.claim("revision", part="lesson", **{"pass": "reflection"})
    await seed_due(scenario, "decision")
    await write_edge(scenario, "revision", "correction", "cites")
    await write_edge(scenario, "decision", "revision", "rests_on")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(EDGE).where(EDGE.c.type == "rests_on").values(
            **{"pass": "later"}))
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    origin = Cause(await _admitted(scenario, "correction"), ("reflection",))
    await graph.record("correction", origin, {"lesson": "lesson"}, 1)
    await graph.record("unrelated", Cause(await _admitted(scenario, "unrelated")), {}, 1)
    await graph.record("question", Cause(passes=("later",)), {}, 1)
    await graph.record("different", Cause(passes=("different-pass",)), {}, 1)
    spec = {"ref": "lesson", "cites": "correction", "used_by": "question"}
    assert await graph.matches("lesson", spec)
    assert not await graph.matches("lesson", {**spec, "cites": "unrelated"})
    assert not await graph.matches("lesson", {**spec, "used_by": "different"})


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("forget", ["correction", "lesson", "support"])
async def test_journey_lesson_does_not_score_revoked_evidence(
    scenario, clean_pg_url, pg_template, mode, forget,
):
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await seed_due(scenario, "decision")
    specs = {}
    for label in ("affected", "control"):
        correction = f"{label}-correction"
        lesson = f"{label}-lesson"
        pass_id = f"{label}-pass"
        await scenario.item(correction)
        await scenario.claim(lesson, part="lesson", **{"pass": pass_id})
        await write_edge(scenario, lesson, correction, "cites")
        await write_edge(scenario, "decision", lesson, "rests_on")
        await graph.record(correction, Cause(await _admitted(scenario, correction), (pass_id,)),
                           {lesson: "lesson"}, 1)
        specs[label] = {"ref": lesson, "cites": correction, "used_by": "question"}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(EDGE).where(EDGE.c.type == "rests_on").values(
            **{"pass": "later"}))
        affected_support = await conn.scalar(sa.select(EDGE.c.id).where(
            EDGE.c.unit == UNIT, EDGE.c.dst_id == "affected-lesson", EDGE.c.type == "rests_on",
        ))
    await graph.record("question", Cause(passes=("later",)), {}, 1)
    assert await graph.matches("lesson", specs["affected"])
    assert await graph.matches("lesson", specs["control"])
    cut = await scenario.now()
    target = affected_support if forget == "support" else f"affected-{forget}"
    assert target is not None
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=(target,), at=AT,
    )

    async def check():
        assert not await graph.matches("lesson", specs["affected"])
        assert await graph.matches("lesson", specs["control"])

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            graph.engine = create_sql_engine(url)
            try:
                await check()
            finally:
                await graph.engine.dispose()
    else:
        await check()


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("forget", ["claim", "edge"])
async def test_journey_claim_does_not_score_revoked_evidence(
    scenario, clean_pg_url, pg_template, mode, forget,
):
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    specs = {}
    for label in ("affected", "control"):
        cite, head = f"{label}-message", f"{label}-head"
        await scenario.claim(label, **{"pass": f"{label}-pass"})
        await graph.record(label, Cause(passes=(f"{label}-pass",)), {label: "claim"}, 1)
        await scenario.graph.revise(CLAIM, claim_values(head, replaces=label))
        await scenario.item(cite)
        await write_edge(scenario, head, cite, "cites")
        await graph.record(cite, Cause(await _admitted(scenario, cite)), {}, 1)
        specs[label] = {"ref": label, "current_cites": cite}
        assert await graph.matches("claim", specs[label])

    cut = await scenario.now()
    target = "affected-head"
    if forget == "edge":
        async with scenario.engine.connect() as conn:
            target = await conn.scalar(sa.select(EDGE.c.id).where(
                EDGE.c.unit == UNIT, EDGE.c.src_id == target, EDGE.c.type == "cites",
            ))
    assert target
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=(target,), at=AT,
    )

    async def check():
        assert await graph.matches("claim", specs["control"])
        assert not await graph.matches("claim", specs["affected"])

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            graph.engine = create_sql_engine(url)
            try:
                await check()
            finally:
                await graph.engine.dispose()
    else:
        await check()


async def test_rescheduled_means_a_superseded_trigger_with_an_open_replacement(scenario):
    await seed_due(scenario, "before", **{"pass": "original"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("request", Cause(passes=("original",)), {"due": "intention"}, 1)
    spec = {"ref": "due", "state": "rescheduled"}
    assert not await graph.matches("intention", spec)
    await seed_due(scenario, "after", replaces="before")
    assert not await graph.matches("intention", spec)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "before").values(
            state="superseded"))
    assert not await graph.matches("intention", spec)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "after").values(
            trigger={"kind": "time", "at": AT.isoformat(), "zone": "UTC"}))
    assert await graph.matches("intention", spec)


@pytest.mark.parametrize("forgotten", ["before", "after"])
async def test_reschedule_comparison_requires_both_visible_triggers(scenario, forgotten):
    await seed_due(scenario, "before", **{"pass": "original"})
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("request", Cause(passes=("original",)), {"due": "intention"}, 1)
    await seed_due(scenario, "after", replaces="before",
                   trigger={"kind": "time", "at": AT.isoformat(), "zone": "UTC"})
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "before").values(
            state="superseded"))
    spec = {"ref": "due", "state": "rescheduled"}
    assert await graph.matches("intention", spec)

    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=(forgotten,), at=AT,
    )
    assert await graph.matches("intention", {**spec, "state": "superseded"})
    with pytest.raises(EvidenceError, match="reschedule evidence is unavailable"):
        await graph.matches("intention", spec)


async def test_intention_ending_requires_the_expected_ending_and_witness(scenario):
    await seed_due(scenario, "promised", **{"pass": "origin"})
    await scenario.item("witness")
    await scenario.item("other-witness")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("request", Cause(passes=("origin",)), {"due": "intention"}, 1)
    for message in ("witness", "other-witness"):
        cause = Cause(await _admitted(scenario, message))
        await graph.record(message, cause, {message: "message"}, 1)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "promised").values(
            state="ended", ending="achieved", ended_at=AT))
    await write_edge(scenario, "promised", "witness", "closed_by")
    spec = {"ref": "due", "state": "ended", "ending": "achieved", "witness": "witness"}
    assert await graph.matches("intention", spec)
    assert not await graph.matches("intention", {**spec, "ending": "dropped"})
    assert not await graph.matches("intention", {**spec, "witness": "other-witness"})


async def test_failed_act_check_rejects_an_intention_that_ended(scenario):
    await seed_due(scenario, "promised")
    context = replace(CONTEXT, occasion="called")
    authority = ActAuthority(UNIT, intention="promised", room=ROOM, pass_context=context)
    act = Act(ActIdentity("platform.reply", context.pass_id, 0), "delivery",
              f"signal:{ROOM}", authority, "unknown")
    _, store = wiring(scenario)
    assert await store.reserve(act)
    await store.observe(act, Outcome("failed"))
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    await graph.record("turn", Cause(passes=(context.pass_id,)), {"attempt": "act"}, 1)
    spec = {"ref": "attempt", "outcome": "failed"}
    assert await graph.matches("act", spec)
    assert not await graph.matches("act", {**spec, "outcome": "done"})
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == "promised").values(
            state="ended", ending="achieved", ended_at=AT))
    assert not await graph.matches("act", spec)

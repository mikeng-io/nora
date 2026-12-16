"""Fail-closed owner waits and graph predicates on generated Postgres rows."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.checks import graph as graph_check
from evals.frontdoor import Admitted, Settled
from evals.journey_graph import Cause, JourneyGraph
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT_OUTCOME,
)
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
    for key, value in (("cites", "unrelated"), ("used_by", "different")):
        assert (await graph.measure("lesson", {**spec, key: value})).failed_predicate == key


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


async def _message_source_id(scenario, graph_id: str) -> int:
    async with scenario.engine.connect() as conn:
        row_id = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == graph_id))
    assert row_id is not None
    return int(row_id)


async def test_unit_scope_reads_shared_rooms_and_isolates_direct_rooms(scenario):
    shared_b = ("discord", "shared-b")
    direct = ("signal", "dm-only")
    await scenario.item("in-shared-b", room=shared_b[1])
    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(MESSAGES).where(MESSAGES.c.graph_id == "in-shared-b")
            .values(platform=shared_b[0]),
        )
    await scenario.item("in-direct", room=direct[1], dm=True)
    id_shared = await _message_source_id(scenario, "in-shared-b")
    id_direct = await _message_source_id(scenario, "in-direct")

    debrief, _ = wiring(scenario)
    ob_shared = DebriefObligation(
        UNIT, "discord:shared-b", "pass-shared", "proactive", None, AT, None, None,
    )
    ob_direct = DebriefObligation(
        UNIT, "signal:dm-only", "pass-direct", "proactive", None, AT, None, None,
    )
    assert await debrief.store.begin(ob_shared)
    await debrief.store.settle(ob_shared, AT)
    assert await debrief.store.begin(ob_direct)
    await debrief.store.settle(ob_direct, AT)

    all_rooms = (_ROOM, shared_b, direct)
    direct_refs = frozenset({"signal:dm-only", "dm-only"})

    shared_graph = JourneyGraph(
        scenario.engine, UNIT, _ROOM, rooms=all_rooms, direct_rooms=direct_refs,
    )
    async with scenario.engine.connect() as conn:
        assert await shared_graph.message_id(conn, Cause(source_id=id_shared)) == "in-shared-b"
        assert await shared_graph.message_id(conn, Cause(source_id=id_direct)) is None
    await shared_graph.record("shared-p", Cause(passes=("pass-shared",)), {"sp": "pass"}, 1)
    await shared_graph.record("direct-p", Cause(passes=("pass-direct",)), {"dp": "pass"}, 1)
    settled = await shared_graph.wait(_DRIVER, "debrief_settled", "sp", 1)
    assert settled.receipt["pass"] == ob_shared.pass_id
    with pytest.raises(EvidenceError, match="debrief_obligation no matching row"):
        await shared_graph.wait(_DRIVER, "debrief_settled", "dp", 0.15)

    direct_graph = JourneyGraph(
        scenario.engine, UNIT, direct, rooms=all_rooms, direct_rooms=direct_refs,
    )
    async with scenario.engine.connect() as conn:
        assert await direct_graph.message_id(conn, Cause(source_id=id_direct)) == "in-direct"
        assert await direct_graph.message_id(conn, Cause(source_id=id_shared)) is None
    await direct_graph.record("direct-p", Cause(passes=("pass-direct",)), {"dp": "pass"}, 1)
    await direct_graph.record("shared-p", Cause(passes=("pass-shared",)), {"sp": "pass"}, 1)
    settled_dm = await direct_graph.wait(_DRIVER, "debrief_settled", "dp", 1)
    assert settled_dm.receipt["pass"] == ob_direct.pass_id
    with pytest.raises(EvidenceError, match="debrief_obligation no matching row"):
        await direct_graph.wait(_DRIVER, "debrief_settled", "sp", 0.15)


async def test_capture_binds_to_causing_item_and_owning_pass_and_errors_when_ambiguous(scenario):
    await scenario.item("msg-a")
    await scenario.item("msg-b")
    id_a = await _message_source_id(scenario, "msg-a")
    await seed_due(scenario, "intent-a", **{"pass": "p1"})
    await seed_due(scenario, "intent-b", **{"pass": "p1"})
    await seed_due(scenario, "intent-other-pass", **{"pass": "p2"})
    await write_edge(scenario, "intent-a", "msg-a", "cites")
    await write_edge(scenario, "intent-b", "msg-b", "cites")
    await write_edge(scenario, "intent-other-pass", "msg-a", "cites")

    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    cause_a = Cause(source_id=id_a, passes=("p1",), strict_bind=True)
    await graph.record("win-a", cause_a, {"rem": "intention"}, 1)
    assert graph.ref("rem", "intention").id == "intent-a"

    with pytest.raises(EvidenceError, match="graph capture found no canonical row"):
        await graph.record(
            "win-no-pass", Cause(source_id=id_a, passes=(), strict_bind=True),
            {"missing": "intention"}, 0.15,
        )

    await seed_due(scenario, "intent-a2", **{"pass": "p1"})
    await write_edge(scenario, "intent-a2", "msg-a", "cites")
    with pytest.raises(EvidenceError, match="ambiguous graph capture"):
        await graph.record("win-ambig", cause_a, {"dup": "intention"}, 1)


async def test_unit_scope_graph_checks_resolve_citations_across_rooms(scenario):
    shared_b = ("discord", "shared-b")
    await scenario.claim("fact-v1", **{"pass": "p1"})
    await scenario.graph.revise(CLAIM, claim_values("fact-v2", replaces="fact-v1"))
    await scenario.item("correction-b", room=shared_b[1])
    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(MESSAGES).where(MESSAGES.c.graph_id == "correction-b")
            .values(platform=shared_b[0]),
        )
    await write_edge(scenario, "fact-v2", "correction-b", "cites")
    id_b = await _message_source_id(scenario, "correction-b")

    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM, shared_b))
    await graph.record("first", Cause(passes=("p1",)), {"fact": "claim"}, 1)
    await graph.record("corr", Cause(source_id=id_b, passes=("p2",), strict_bind=True), {}, 1)
    assert await graph.matches("claim", {"ref": "fact", "current_cites": "corr"})


async def test_window_capture_rejects_future_messages_unowned_passes_and_batch_acts(scenario):
    since = AT
    until = AT + timedelta(minutes=5)
    t_in = AT + timedelta(minutes=2)
    t_future = AT + timedelta(minutes=10)
    await scenario.item("msg-in", at=t_in)
    await scenario.item("msg-future", at=t_future)
    id_in = await _message_source_id(scenario, "msg-in")
    id_future = await _message_source_id(scenario, "msg-future")

    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    async with scenario.engine.connect() as conn:
        assert await graph.message_id(
            conn, Cause(source_id=id_in, since=since, until=until),
        ) == "msg-in"
        assert await graph.message_id(
            conn, Cause(source_id=id_future, since=since, until=until),
        ) is None
        clocked = await conn.execution_options(semantic_clock=lambda: until)
        assert await graph.message_id(clocked, Cause(source_id=id_future)) is None

    # Strict message capture without an owning pass fails closed.
    with pytest.raises(EvidenceError, match="graph capture found no canonical row"):
        await graph.record(
            "unowned",
            Cause(source_id=id_in, passes=(), strict_bind=True, since=since, until=until),
            {"m": "message"}, 0.15,
        )

    # Batch act/witness captures fail closed rather than matching another item's act in the pass.
    await seed_due(scenario, "promised")
    batch_id = "batch-p1"
    context = replace(CONTEXT, pass_id=batch_id, occasion="wake")
    authority = ActAuthority(UNIT, intention="promised", room=ROOM, pass_context=context)
    act = Act(
        ActIdentity("platform.reply", context.pass_id, 0), "delivery",
        f"signal:{ROOM}", authority, "unknown",
    )
    _, store = wiring(scenario)
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    batch_cause = Cause(
        source_id=id_in, passes=(batch_id,), strict_bind=True, since=since, until=until,
    )
    with pytest.raises(EvidenceError, match="act capture requires causal item evidence"):
        await graph.record("batch-act", batch_cause, {"a": "act"}, 0.15)
    with pytest.raises(EvidenceError, match="witness capture requires causal item evidence"):
        await graph.record("batch-witness", batch_cause, {"w": "witness"}, 0.15)
    with pytest.raises(EvidenceError, match="window capture requires causal item evidence"):
        await graph.record(
            "itemless-window",
            Cause(passes=(batch_id,), since=since, until=until),
            {"c": "claim"}, 0.15,
        )

    # Ordinary strict single-message wake (v1) still captures act and witness unchanged.
    single_msg_cause = Cause(
        await _admitted(scenario, "msg-in"), passes=(batch_id,), strict_bind=True,
    )
    await graph.record(
        "v1-wake", single_msg_cause, {"v1_act": "act", "v1_witness": "witness"}, 1,
    )
    assert graph.ref("v1_act", "act").id
    assert graph.ref("v1_witness", "witness").id

    # Proactive settlement (journeys_v2 delivery step) is single-intention and still captures both.
    pro_cause = Cause.from_receipt(None, Settled("delivered", {"pass": batch_id}))
    await graph.record(
        "pro-delivery", pro_cause, {"delivery_act": "act", "delivery_witness": "witness"}, 1,
    )
    assert graph.ref("delivery_act", "act").id
    assert graph.ref("delivery_witness", "witness").id


async def test_window_capture_without_polling_fails_immediately_when_no_row_exists(scenario):
    import time

    since = AT - timedelta(minutes=5)
    until = AT + timedelta(minutes=25)
    await scenario.item("msg-miss", at=AT)
    id_in = await _message_source_id(scenario, "msg-miss")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    cause = Cause(source_id=id_in, passes=("wake:closed-empty",), since=since, until=until)

    started = time.monotonic()
    with pytest.raises(EvidenceError, match="graph capture found no canonical row"):
        await graph.record("ask-window", cause, {"reminder": "intention"}, 60.0, poll=False)
    assert time.monotonic() - started < 1.0


async def test_intentions_set_check_handles_many_to_many_and_revisions(scenario):
    await scenario.item("ask-a", at=AT)
    await scenario.item("ask-b", at=AT + timedelta(seconds=10))
    id_a = await _message_source_id(scenario, "ask-a")
    id_b = await _message_source_id(scenario, "ask-b")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    spec = {"cites_items": [id_a, id_b], "states": ["ended"]}

    assert not await graph.matches("intentions", spec)

    # Open two intentions across the two ask items, plus a revision chain on the second.
    await seed_due(
        scenario, "rem-a1", state="ended", ending="achieved", ended_at=AT, **{"pass": "w1"},
    )
    await write_edge(scenario, "rem-a1", "ask-a", "cites")
    await seed_due(scenario, "rem-b1", state="superseded", **{"pass": "w1"})
    await write_edge(scenario, "rem-b1", "ask-b", "cites")
    await seed_due(scenario, "rem-b2", state="open", replaces="rem-b1", **{"pass": "w2"})

    await graph.record("ask", Cause(await _admitted(scenario, "ask-a")), {}, 1)
    ended = {"intentions": {"cites": "ask", "states": ["ended"]}}
    for receipt in ({"wakes": [], "turns": 1}, {"wakes": [{}], "turns": 0}, {}):
        assert (await graph_check(graph, ended, "after", receipt)).verdict == "PASS"
    assert not await graph.matches("intentions", {"cites": "ask", "states": ["open"]})

    assert not await graph.matches("intentions", spec)
    result = await graph.measure("no_open_intentions", {"cites_items": [id_b]})
    assert result.failed_predicate == "no_open_intentions"
    assert result.rows[0]["id"] == "rem-b2" and result.rows[0]["replaces"] == "rem-b1"

    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(INTENTION).where(INTENTION.c.unit == UNIT, INTENTION.c.id == "rem-b2")
            .values(state="ended", ending="dropped", ended_at=AT + timedelta(minutes=1)),
        )
    assert await graph.matches("intentions", spec)

    await seed_due(scenario, "rem-a2", state="open", **{"pass": "w3"})
    await write_edge(scenario, "rem-a2", "ask-a", "cites")
    assert not await graph.matches("intentions", spec)

    # Unknown item id fails closed with EvidenceError.
    with pytest.raises(EvidenceError, match="item"):
        await graph.matches("intentions", {"cites_items": [id_a, 999_999], "states": ["ended"]})


async def test_intentions_set_check_counts_only_reminders_due_by_its_bound(scenario):
    await scenario.item("ask", at=AT)
    item = await _message_source_id(scenario, "ask")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    await seed_due(scenario, "reminder", state="ended", ending="achieved", ended_at=DUE,
                   **{"pass": "w1"})
    await write_edge(scenario, "reminder", "ask", "cites")
    await seed_due(scenario, "follow-up", trigger={
        "kind": "time", "at": (DUE + timedelta(days=1)).isoformat(), "zone": "UTC"},
        **{"pass": "w2"})
    await write_edge(scenario, "follow-up", "ask", "cites")
    bound = int(DUE.timestamp() * 1000)

    assert not await graph.matches("intentions", {"cites_items": [item], "states": ["ended"]})
    assert await graph.matches(
        "intentions", {"cites_items": [item], "states": ["ended"], "due_by_ms": bound})


async def test_intentions_set_check_reads_due_times_done_condition_ending_and_delivery(scenario):
    await scenario.item("ask", at=AT)
    item = await _message_source_id(scenario, "ask")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    later = DUE + timedelta(hours=1)
    own = {"done_when_form": "act_event", "done_when": {"own_delivery": True}}
    await seed_due(scenario, "first", **own, **{"pass": "w1"})
    await seed_due(scenario, "second", trigger={
        "kind": "time", "at": later.isoformat(), "zone": "UTC"}, **own, **{"pass": "w2"})
    for graph_id in ("first", "second"):
        await write_edge(scenario, graph_id, "ask", "cites")
    due = [int(DUE.timestamp() * 1000), int(later.timestamp() * 1000)]
    spec = {"cites_items": [item], "states": ["open"], "done_when": "own_delivery"}

    assert await graph.matches("intentions", {**spec, "due_at_ms": due})
    # The due instants match as a set: a missing or an extra reminder fails.
    assert not await graph.matches("intentions", {**spec, "due_at_ms": due[:1]})
    assert not await graph.matches("intentions", {**spec, "due_at_ms": [*due, due[1] + 1]})

    # Only the first reminder is delivered; both then close achieved.
    delivery_id = "delivery-1"
    context = replace(CONTEXT, pass_id=delivery_id, occasion="wake")
    authority = ActAuthority(UNIT, intention="first", room=ROOM, pass_context=context)
    act = Act(ActIdentity("platform.reply", context.pass_id, 0), "delivery",
              f"signal:{ROOM}", authority, "unknown")
    _, store = wiring(scenario)
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.unit == UNIT).values(
            state="ended", ending="achieved", ended_at=later))
    ended = {**spec, "states": ["ended"], "ending": "achieved"}
    assert await graph.matches("intentions", ended)
    assert not await graph.matches("intentions", {**ended, "ending": "dropped"})
    first = {**ended, "due_by_ms": due[0], "delivered": True}
    assert not await graph.matches("intentions", first)
    async with scenario.engine.connect() as conn:
        witness = await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.graph_id).where(
            NORA_ACT_OUTCOME.c.act_id == act.identity.id))
    await write_edge(scenario, "first", witness, "closed_by")
    result = await graph.measure("intentions", first)
    assert result.failed_predicate is None
    row, = result.rows
    assert (row["id"], row["witness"], row["delivered"]) == ("first", witness, True)
    failure = await graph.measure("intentions", {**ended, "delivered": True})
    assert failure.failed_predicate == "delivered"
    # An earlier delivery cannot witness a later reminder from the same ask.
    last = {**ended, "due_from_ms": due[1], "due_at_ms": due[1:]}
    assert await graph.matches("intentions", last)
    assert not await graph.matches("intentions", {**last, "delivered": True})
    assert not await graph.matches("intentions", {**ended, "due_from_ms": due[1] + 1})

    # A reminder that closes on something other than its own delivery fails done_when.
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(
            INTENTION.c.unit == UNIT, INTENTION.c.id == "second",
        ).values(done_when={"act_id": "other"}))
    assert not await graph.matches("intentions", ended)

async def test_intentions_set_check_reads_each_occurrence_of_a_recurring_reminder(scenario):
    await scenario.item("ask", at=AT)
    item = await _message_source_id(scenario, "ask")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM, rooms=(_ROOM,))
    await seed_due(scenario, "series", trigger={
        "kind": "time", "at": DUE.isoformat(), "zone": "UTC",
        "recurrence": {"every": "hourly", "count": 3}},
        done_when_form="act_event", done_when={"own_delivery": True}, **{"pass": "w1"})
    await write_edge(scenario, "series", "ask", "cites")
    due = [int((DUE + timedelta(hours=hours)).timestamp() * 1000) for hours in range(3)]
    spec = {"cites_items": [item], "states": ["open"], "done_when": "own_delivery"}

    # One series asked for at three times is three reminders.
    assert await graph.matches("intentions", {**spec, "due_at_ms": due})
    assert not await graph.matches("intentions", {**spec, "due_at_ms": due[:1]})

    # The first occurrence is sent; the series stays open for the other two.
    fire = "fire-1"
    context = replace(CONTEXT, pass_id=fire, occasion="wake")
    authority = ActAuthority(UNIT, intention="series", room=ROOM, pass_context=context)
    act = Act(ActIdentity("platform.reply", fire, 0), "delivery",
              f"signal:{ROOM}", authority, "unknown")
    _, store = wiring(scenario)
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    first = {**spec, "states": ["ended"], "ending": "achieved", "delivered": True}
    # A delivery counts for the occurrence its pass claimed, not for the series at large.
    assert not await graph.matches("intentions", {**first, "due_by_ms": due[0]})
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            unit=UNIT, kind="intention_due", graph_id="series", occurrence=DUE.isoformat(),
            claimant="proactive", pass_id=fire, state="closed", claimed=DUE, settled=DUE))
    assert await graph.matches("intentions", {**first, "due_by_ms": due[0]})
    assert not await graph.matches("intentions", {**first, "due_by_ms": due[1]})
    assert await graph.matches("intentions", {
        **spec, "due_from_ms": due[1], "due_at_ms": due[1:]})


async def test_callback_rejects_even_a_later_duplicate_but_allows_no_new_intention(scenario):
    await scenario.item("callback")
    await scenario.item("readback", is_nora=1, delivery_status="sent")
    graph = JourneyGraph(scenario.engine, UNIT, _ROOM)
    spec = {"cites_items": [await _message_source_id(scenario, name)
                           for name in ("callback", "readback")]}
    assert await graph.matches("no_open_intentions", spec)
    await seed_due(scenario, "duplicate", **{"pass": "wake"})
    await write_edge(scenario, "duplicate", "callback", "cites")
    assert not await graph.matches("no_open_intentions", spec)


async def test_window_claim_requires_one_current_account_across_both_rooms(scenario):
    await scenario.item("link")
    await scenario.item("request")
    await scenario.item("delivery", room="relay", is_nora=1, delivery_status="sent")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id.in_(("link", "request"))).values(platform="discord"))
    items = [await _message_source_id(scenario, name) for name in ("link", "request", "delivery")]
    anchor = ("discord", ROOM)
    graph = JourneyGraph(scenario.engine, UNIT, anchor, rooms=(anchor, ("signal", "relay")))
    cause = Cause(passes=("wake",), since=AT - timedelta(seconds=1), until=AT)
    await graph.record("relay", cause, {}, 1)
    spec = {"cites_items": items}
    for claim, owner in (("past", "old"), ("account", "wake"), ("other", "wake")):
        await scenario.claim(claim, **{"pass": owner})
    for name in ("link", "request", "delivery"):
        await write_edge(scenario, "past", name, "cites")
        await write_edge(scenario, "other" if name == "link" else "account", name, "cites")
    assert not await graph.matches("window_claim", spec, at="relay")
    await write_edge(scenario, "account", "link", "cites")
    assert await graph.matches("window_claim", spec, at="relay")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "account").values(state="retired"))
    assert not await graph.matches("window_claim", spec, at="relay")
    narrow = JourneyGraph(scenario.engine, UNIT, anchor)
    await narrow.record("relay", cause, {}, 1)
    with pytest.raises(EvidenceError, match="not in scope"):
        await narrow.matches("window_claim", spec, at="relay")

"""End-to-end Postgres tests for deeds, handoff notes, wake answers, job refolds and echo."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.lineage import LineagePolicy
from nora.conversation.adapters.tools.replies import _make_message_send
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_DEED,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.schema import MESSAGES
from nora.memory import (
    ActAuthority,
    ActEnvelope,
    AnchorItem,
    CalledInput,
    Outcome,
    WakeClosed,
    WakeFailed,
    act_pass,
    mark_pass_do_not_share,
    record_pass_handoff_note,
    seed_pass_shown,
    set_pass_started_by,
    settle_pass,
)
from nora.memory.adapters.act_store import rebuild_deed
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.adapters.subject_claims import SqlSubjectClaims
from nora.memory.adapters.tools.intentions import submit_operations
from nora.memory.adapters.tools.wake import _parse_wake_commit
from nora.memory.adapters.wake_claims import SqlWakeClaims
from nora.memory.app.act_scope import graph_handles
from nora.memory.domain.acts import Act, ActIdentity
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    Link,
    Scope,
)
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.obs.metrics import Metrics
from nora.testing import FakeRecordStore
from tests.infra.test_pass_anchors import SCOPE, pointers
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_pass_leftovers import (
    CONTEXT,
    stimuli,
    tool_use,
    wiring,
)
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP, POLICY
from tests.unit.test_engagement_pipeline import (
    ScriptedRunner,
    _build_pipeline,
    _drain,
    _msg,
    _request,
)


def _pass_authority(pass_id: str, *, room: str | None = ROOM) -> ActAuthority:
    ctx = replace(CONTEXT, pass_id=pass_id, room=room)
    return ActAuthority(UNIT, room=room, pass_context=ctx)


async def _all_deeds(scenario) -> list[dict]:
    async with scenario.engine.connect() as conn:
        return [
            dict(row)
            for row in (await conn.execute(
                sa.select(GRAPH_DEED).where(GRAPH_DEED.c.unit == UNIT)
                .order_by(GRAPH_DEED.c.asserted_at, GRAPH_DEED.c.graph_id),
            )).mappings().all()
        ]


async def _deed_stimuli(scenario) -> list[dict]:
    async with scenario.engine.connect() as conn:
        return [
            dict(row)
            for row in (await conn.execute(
                sa.select(GRAPH_STIMULUS).where(
                    GRAPH_STIMULUS.c.unit == UNIT,
                    GRAPH_STIMULUS.c.kind.in_(("leftovers", "job_outcome")),
                ).order_by(GRAPH_STIMULUS.c.eligible_at, GRAPH_STIMULUS.c.kind),
            )).mappings().all()
        ]


class _FakeDeliverer:
    def __init__(self, *, ok: bool = True) -> None:
        self.ok = ok
        self.held_count = 0
        self.sent_texts: list[str] = []

    async def deliver(self, text: str, **_kwargs) -> bool:
        if not self.ok:
            return False
        self.sent_texts.append(text)
        return True


def _send_deps(deliverer: _FakeDeliverer) -> SimpleNamespace:
    return SimpleNamespace(
        deliverer=deliverer,
        room=None,
        metrics=Metrics(),
        display_name="Nora",
        fire_turn=False,
        giphy_source=None,
        reaction_picker=None,
        bound_window=(),
        reaction_asked=[False],
        conversation_id=ROOM,
        conversation_type="group",
        relay=None,
        relay_turn=False,
        relay_platform="signal",
        relay_requester=PERSON,
        grant=None,
        media_library=None,
        media_store=None,
        blob_store=None,
        _in_library=lambda _handle: False,
        gif_candidates={},
        gif_query=[""],
        content_checks=False,
    )


def _claims_store(scenario, *, metrics: Metrics | None = None) -> SqlWakeClaims:
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return SqlWakeClaims(scenario.engine, RetrievalAccess(access, lineage), metrics=metrics)


async def _deliver(store, auth: ActAuthority, *, fulfils: bool = True) -> None:
    act = Act(
        ActIdentity("platform.reply", auth.pass_context.pass_id, 0),
        "delivery", f"signal:{ROOM}", auth, "unknown", fulfils=fulfils,
    )
    assert await store.reserve(act)
    await store.observe(act, Outcome("done", {"text": "Delivered reply"}))


async def _assemble_called(scenario, item_id: str, body: str, at, *, seed_pointers: bool = True):
    if seed_pointers:
        await pointers(scenario)
    await scenario.item(item_id, body=body)
    return await _assembler(scenario).assemble(
        "called", CalledInput(AnchorItem(item_id, body, (PERSON,))), (), SCOPE, at,
    )


async def test_called_pass_with_tool_leaves_deed_and_next_turn_is_shown_it(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority("pass-tool-1")
    await envelope.record_tool(
        auth, 0,
        tool_use("web_search", query="private-query-value"),
        "ok",
        {"content": [{"text": "Secret result snippet"}]},
    )
    act = Act(ActIdentity("platform.reply", auth.pass_context.pass_id, 0), "delivery",
              f"signal:{ROOM}", auth, "unknown", fulfils=True)
    assert await store.reserve(act)
    await store.observe(act, Outcome("done", {"text": "Delivered reply"}))
    await envelope.record_tool(auth, 1, tool_use("message_send"), "ok", {})
    await store.settle_pass(auth)

    [deed] = await _all_deeds(scenario)
    assert deed["pass_id"] == auth.pass_context.pass_id
    assert deed["outcome"] == "answered"
    assert deed["revision"] == 1
    assert "web search" in deed["text"]
    assert "private-query-value" not in deed["text"]
    assert "Secret result snippet" not in deed["text"]

    assembled = await _assemble_called(
        scenario, "next-turn-1", "Hello again", AT + timedelta(minutes=2),
    )
    standing = next(b for b in assembled.blocks if b.name == "intentions_and_situations")
    rendered = standing.render()
    assert "Recent deeds:" in rendered
    assert "web search" in rendered


async def test_answer_only_turn_leaves_none_but_handoff_note_leaves_one(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)

    # Answer-only turn leaves no deed.
    plain_auth = _pass_authority("pass-plain")
    await _deliver(store, plain_auth, fulfils=True)
    await envelope.record_tool(plain_auth, 0, tool_use("message_send"), "ok", {})
    await store.settle_pass(plain_auth)
    assert await _all_deeds(scenario) == []
    assert await stimuli(scenario) == []

    # Answer-only turn with a handoff note leaves one deed and shows its note.
    note_auth = _pass_authority("pass-with-note")
    deliverer = _FakeDeliverer(ok=True)
    send_tool = _make_message_send(_send_deps(deliverer))
    with act_pass(note_auth, envelope):
        result = await send_tool(
            text="Simple reply",
            handoff_note="Hold off on suggesting Friday until Alice confirms",
        )
        assert result["status"] == "ok"
        await settle_pass()

    assert deliverer.sent_texts == ["Simple reply"]
    [deed] = await _all_deeds(scenario)
    assert deed["pass_id"] == note_auth.pass_context.pass_id
    assert deed["needs_answer"] is True
    assert deed["handoff_note_id"] is not None
    assert "Hold off" not in deed["text"]

    assembled = await _assemble_called(
        scenario, "next-turn-2", "Next message", AT + timedelta(minutes=3),
    )
    standing = next(b for b in assembled.blocks if b.name == "intentions_and_situations")
    assert "Handoff note: Hold off on suggesting Friday until Alice confirms" in standing.render()


async def test_timed_out_called_turn_leaves_deed_reading_as_failed_not_silent(scenario):
    class TimedOutRunner(ScriptedRunner):
        async def invoke(self, **kwargs):
            raise TimeoutError("timed out")

    services, store = wiring(scenario, clock=lambda: AT)
    audit = FakeRecordStore()
    audit.delivery_acts = DeliveryActs(
        ActEnvelope(store), RegistrationScope(scenario.policy, scenario.persons),
        services.revisions,
    )
    pipeline, _, _, background = _build_pipeline(runner=TimedOutRunner([]), audit=audit)
    await pipeline.run(_request(replace(_msg(ROOM), admitted_unit=UNIT), "pass-timeout"))
    await _drain(background)

    [deed] = await _all_deeds(scenario)
    assert deed["pass_id"] == "pass-timeout"  # noqa: S105
    assert deed["outcome"] == "failed"
    assert deed["needs_answer"] is True
    assert "failed" in deed["text"].casefold()
    assert "silent" not in deed["text"].casefold()


async def test_wake_answers_one_of_two_deeds_consumes_first_releases_second_and_parks_at_three(
    scenario,
):
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    metrics = Metrics()
    claims = _claims_store(scenario, metrics=metrics)

    deed_by_pass: dict[str, str] = {}
    for index, note_text in enumerate(("Note one", "Note two"), start=1):
        auth = _pass_authority(f"pass-deed-{index}")
        with act_pass(auth, envelope):
            await record_pass_handoff_note(note_text)
            await settle_pass()
        deeds = await _all_deeds(scenario)
        deed_by_pass[auth.pass_context.pass_id] = next(
            d["graph_id"] for d in deeds if d["pass_id"] == auth.pass_context.pass_id
        )
    first_deed, second_deed = deed_by_pass["pass-deed-1"], deed_by_pass["pass-deed-2"]

    # Wake 1 claims both deeds, answers only the first, and closes.
    wake_1 = await claims.claim(GROUP, AT + timedelta(minutes=5), POLICY)
    assert wake_1 is not None
    assert {s.graph_id for s in wake_1.stimuli} == {first_deed, second_deed}

    wake_ctx = replace(
        CONTEXT, room=None, occasion="wake", writer="reflection",
        pass_id=wake_1.pass_id, trace="trace-w1",
    )
    wake_auth = ActAuthority(UNIT, pass_context=wake_ctx)
    async def wake_commit(ops: list[dict]) -> dict:
        return await submit_operations(
            ops, services.admission, metrics, "graph_commit", _parse_wake_commit,
        )
    with act_pass(wake_auth, envelope):
        seed_pass_shown({first_deed, second_deed})
        handles = graph_handles({first_deed, second_deed})
        answer = await wake_commit([{
            "op": "answer_deed", "deed": handles[first_deed], "revision": 1,
            "dismissal_reason": "Already captured in open thread.",
        }])
        assert answer["status"] == "ok"

    parked = await claims.settle(wake_1, WakeClosed(), AT + timedelta(minutes=6))
    assert parked == 0
    rows = {row["graph_id"]: (row["state"], row["attempts"]) for row in await claim_rows(scenario)}
    assert rows[first_deed] == ("closed", 0)
    assert rows[second_deed] == ("released", 1)

    # Retry wake is NOT asked for the first deed again.
    wake_2 = await claims.claim(GROUP, AT + timedelta(minutes=20), POLICY)
    assert wake_2 is not None
    assert [s.graph_id for s in wake_2.stimuli] == [second_deed]

    # Leaving second_deed unanswered on wake 2 and wake 3 parks it alone at 3 wakes.
    assert await claims.settle(wake_2, WakeClosed(), AT + timedelta(minutes=21)) == 0
    wake_3 = await claims.claim(GROUP, AT + timedelta(minutes=40), POLICY)
    assert wake_3 is not None
    assert await claims.settle(wake_3, WakeClosed(), AT + timedelta(minutes=41)) == 1
    assert metrics.get("nora_deed_unanswered_parked_total") == 1
    rows = {row["graph_id"]: (row["state"], row["attempts"]) for row in await claim_rows(scenario)}
    assert rows[second_deed] == ("parked", 3)

    # A failed wake releases its claims, while an answer admitted during it still stands.
    third_auth = _pass_authority("pass-deed-3")
    with act_pass(third_auth, envelope):
        await record_pass_handoff_note("Note three")
        await settle_pass()
    third_deed = next(
        d["graph_id"] for d in await _all_deeds(scenario)
        if d["pass_id"] == third_auth.pass_context.pass_id
    )
    wake_4 = await claims.claim(GROUP, AT + timedelta(minutes=60), POLICY)
    assert wake_4 is not None and [s.graph_id for s in wake_4.stimuli] == [third_deed]
    wake_4_auth = ActAuthority(UNIT, pass_context=replace(wake_ctx, pass_id=wake_4.pass_id))
    with act_pass(wake_4_auth, envelope):
        seed_pass_shown({third_deed})
        handles = graph_handles({third_deed})
        assert (await wake_commit([{
            "op": "answer_deed", "deed": handles[third_deed], "revision": 1,
            "dismissal_reason": "Standing answer before failure.",
        }]))["status"] == "ok"
    await claims.settle(wake_4, WakeFailed("timeout"), AT + timedelta(minutes=61))
    rows = {row["graph_id"]: (row["state"], row["attempts"]) for row in await claim_rows(scenario)}
    assert rows[third_deed] == ("released", 1)
    # Next wake closes third_deed without needing to re-answer it.
    wake_5 = await claims.claim(GROUP, AT + timedelta(minutes=90), POLICY)
    assert wake_5 is not None
    assert await claims.settle(wake_5, WakeClosed(), AT + timedelta(minutes=91)) == 0
    rows = {row["graph_id"]: (row["state"], row["attempts"]) for row in await claim_rows(scenario)}
    assert rows[third_deed][0] == "closed"


@pytest.mark.parametrize(
    ("verdict", "result"),
    [
        ("done", {"summary": "Job done"}),
        ("failed", {"reason": "error"}),
        ("failed", {"reason": "cancelled"}),
    ],
)
async def test_job_outcome_before_first_wake_refolds_deed_and_leaves_earlier_note_owed(
    scenario, verdict: str, result: dict,
):
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority(f"pass-job-{verdict}-{result.get('reason', 'ok')}")
    job_act = Act(
        ActIdentity("subagent.launch", auth.pass_context.pass_id, 0),
        "delegation", f"job:{verdict}", auth, "unknown",
    )
    with act_pass(auth, envelope):
        assert await store.reserve(job_act)
        await store.observe(job_act, Outcome("uncertain", {"status": "started"}))
        await record_pass_handoff_note("Remember why we started this job")
        await settle_pass()

    [deed_v1] = await _all_deeds(scenario)
    assert deed_v1["revision"] == 1
    assert deed_v1["handoff_note_id"] is not None

    # Job finishes BEFORE the first wake runs.
    await store.observe(job_act, Outcome(verdict, result))

    [deed_v2] = await _all_deeds(scenario)
    assert deed_v2["graph_id"] == deed_v1["graph_id"]
    assert deed_v2["revision"] == 2
    assert deed_v2["handoff_note_id"] == deed_v1["handoff_note_id"]
    assert deed_v2["needs_answer"] is True

    stim_rows = await _deed_stimuli(scenario)
    assert {row["kind"] for row in stim_rows} == {"leftovers", "job_outcome"}
    assert len(stim_rows) == 2
    assert all(row["graph_id"] == deed_v1["graph_id"] for row in stim_rows)

    # Next read STILL shows the unanswered earlier handoff note on rev 2.
    assembled = await _assemble_called(
        scenario, f"job-check-{verdict}", "Checking status", AT + timedelta(minutes=2),
    )
    standing = next(b for b in assembled.blocks if b.name == "intentions_and_situations")
    rendered = standing.render()
    assert "Deed (rev 2)" in rendered
    assert "Handoff note: Remember why we started this job" in rendered

    # Answering only rev 1 closes leftovers while leaving job_outcome (rev 2) owed.
    claims = _claims_store(scenario)
    wake_1 = await claims.claim(GROUP, AT + timedelta(minutes=5), POLICY)
    assert wake_1 is not None
    wake_ctx = replace(
        CONTEXT, room=None, occasion="wake", writer="reflection",
        pass_id=wake_1.pass_id, trace="trace-j1",
    )
    async def wake_commit(ops: list[dict]) -> dict:
        return await submit_operations(
            ops, services.admission, Metrics(), "graph_commit", _parse_wake_commit,
        )
    with act_pass(ActAuthority(UNIT, pass_context=wake_ctx), envelope):
        seed_pass_shown({deed_v2["graph_id"]})
        handles = graph_handles({deed_v2["graph_id"]})
        assert (await wake_commit([{
            "op": "answer_deed", "deed": handles[deed_v2["graph_id"]], "revision": 1,
            "dismissal_reason": "Covered earlier note.",
        }]))["status"] == "ok"
    await claims.settle(wake_1, WakeClosed(), AT + timedelta(minutes=6))
    by_kind = {row["kind"]: row["state"] for row in await claim_rows(scenario)}
    assert by_kind == {"leftovers": "closed", "job_outcome": "released"}


async def test_handoff_note_absent_from_sent_search_portal_veto_and_forgotten_trigger(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    private_note = "Unique private handoff phrase xyz987"

    # Vetoed send stores NO handoff note.
    vetoed_auth = _pass_authority("pass-vetoed-note")
    vetoed_deliverer = _FakeDeliverer(ok=False)
    vetoed_send = _make_message_send(_send_deps(vetoed_deliverer))
    with act_pass(vetoed_auth, envelope):
        res = await vetoed_send(text="Blocked reply", handoff_note=private_note)
        assert res["status"] == "refused"
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).where(
            NORA_PASS_OUTPUT.c.unit == UNIT,
            NORA_PASS_OUTPUT.c.output_kind == "handoff_note",
        )) == 0

    # Successful send with a trigger message & do-not-share mark.
    trigger_id = "trigger-msg"
    await scenario.item(trigger_id, body="Please look into this")
    auth = _pass_authority("pass-private-note")
    ok_deliverer = _FakeDeliverer(ok=True)
    ok_send = _make_message_send(_send_deps(ok_deliverer))
    with act_pass(auth, envelope):
        set_pass_started_by(trigger_id)
        mark_pass_do_not_share()
        res = await ok_send(text="Public reply only", handoff_note=private_note)
        assert res["status"] == "ok"
        await settle_pass()

    # 1. Never in sent text.
    assert ok_deliverer.sent_texts == ["Public reply only"]
    assert all(private_note not in text for text in ok_deliverer.sent_texts)

    # 2. Carries do_not_share mark and is NEVER in graph_search (deed IS in graph_search).
    async with scenario.engine.connect() as conn:
        note_row = (await conn.execute(sa.select(NORA_PASS_OUTPUT).where(
            NORA_PASS_OUTPUT.c.unit == UNIT,
            NORA_PASS_OUTPUT.c.output_kind == "handoff_note",
        ))).mappings().one()
        assert note_row["exposure"] == "internal"
        assert note_row["content"]["do_not_share"] is True
        search_rows = (await conn.execute(
            sa.select(GRAPH_SEARCH.c.table_name, GRAPH_SEARCH.c.text)
            .where(GRAPH_SEARCH.c.unit == UNIT),
        )).all()
    assert all(table != "nora_pass_output" for table, _ in search_rows)
    assert all(private_note not in (text or "") for _, text in search_rows)
    assert any(table == "graph_deed" for table, _ in search_rows)

    # 3. Never in portal/API subject payload or subject graph read.
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    portal_claims = await SqlSubjectClaims(scenario.engine, access).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=(("signal", ROOM),),
    )
    assert private_note not in json.dumps(portal_claims, default=str)
    qengine = SqlGraphQueryEngine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
    )
    async with qengine._open_unit(
        UNIT, "subject", GraphReadTime(AT + timedelta(minutes=1)),
        GraphReadBudget(32, 32, 2, 64, 32, 5), subject=PERSON,
    ) as read:
        subject_res = await read.open_rows((note_row["graph_id"],))
        assert subject_res.values == ()

    # 4. Readable before forgetting trigger; unreadable once trigger message is forgotten.
    before = await _assemble_called(
        scenario, "before-forget", "Before forget", AT + timedelta(minutes=2),
    )
    standing_before = next(b for b in before.blocks if b.name == "intentions_and_situations")
    assert f"Do not share. Handoff note: {private_note}" in standing_before.render()

    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(MESSAGES)
            .where(MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == trigger_id)
            .values(hidden_at=int((AT + timedelta(minutes=3)).timestamp() * 1000)),
        )
    after = await _assemble_called(
        scenario, "after-forget", "After forget", AT + timedelta(minutes=4), seed_pointers=False,
    )
    standing_after = next(b for b in after.blocks if b.name == "intentions_and_situations")
    assert private_note not in standing_after.render()


async def test_fact_about_person_citing_deed_is_refused_as_echo(scenario):
    services, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority("pass-echo")
    with act_pass(auth, envelope):
        await record_pass_handoff_note("Checked menu options")
        await settle_pass()
    [deed] = await _all_deeds(scenario)
    deed_id = deed["graph_id"]
    await pointers(scenario)

    wake_ctx = replace(
        CONTEXT, room=None, occasion="wake", writer="reflection",
        pass_id="wake:echo", trace="trace-echo",  # noqa: S106
    )
    person_ptr = "person-here"
    nora_ptr = "nora-pointer"
    shown = frozenset({deed_id, person_ptr, nora_ptr})

    # Fact about a person citing a deed is refused as echo.
    bad_claim = CreateClaim(
        id="claim-bad-echo",
        basis="inferred",
        part="fact",
        content="Person likes ramen.",
        reasoning="deduced",
        confidence="medium",
        citations=(deed_id,),
        links=(Link(type="about", source="claim-bad-echo", target=person_ptr,
                    basis="inferred", reasoning="deduced", confidence="medium"),),
        scope=Scope(unit=UNIT),
    )
    bad_res = await services.admission.admit([bad_claim], wake_ctx, shown)
    assert bad_res.outcomes == (Refusal("echo", "citations", deed_id),)

    # Positive control: situation about Nora's own acts citing the deed is admitted.
    good_claim = CreateClaim(
        id="claim-good-nora",
        basis="inferred",
        part="situation",
        content="Nora checked menu options for the room.",
        reasoning="deduced",
        confidence="high",
        citations=(deed_id,),
        links=(Link(type="about", source="claim-good-nora", target=nora_ptr,
                    basis="inferred", reasoning="deduced", confidence="high"),),
        scope=Scope(unit=UNIT),
    )
    good_res = await services.admission.admit([good_claim], wake_ctx, shown)
    assert good_res.outcomes == (Stored(good_claim.id),)


async def test_rebuilding_deed_gives_identical_row(scenario):
    _, store = wiring(scenario, clock=lambda: AT)
    envelope = ActEnvelope(store)
    auth = _pass_authority("pass-rebuild")
    with act_pass(auth, envelope):
        await envelope.record_tool(auth, 0, tool_use("web_search", query="weather"), "ok", {})
        await _deliver(store, auth, fulfils=True)
        await record_pass_handoff_note("Follow up tomorrow")
        await settle_pass()

    [before] = await _all_deeds(scenario)
    async with scenario.engine.begin() as conn:
        await rebuild_deed(conn, UNIT, "pass-rebuild", False, AT + timedelta(days=3))
    [after] = await _all_deeds(scenario)
    assert after == before

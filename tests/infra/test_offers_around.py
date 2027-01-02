"""What stands around an offer: what its words may say, who never hears of it, how many there may
be, what a pick tells Nora, and what holds while two things happen at once. The world is that of
`test_offers`. Generated placeholders."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from nora.conversation.domain.picks import NewPick, RecordedPick
from nora.domain.graph_stimuli import PICK_EVENT, GraphStimulus
from nora.domain.observations import Observation, PollPayload, SourceScope
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, INTENTION
from nora.infra.sql.item_registration import emission_names
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.schema import PLATFORM_OBJECT_STATE, PLATFORM_OBSERVATION
from nora.memory import hold_open, remember_internal, remember_kept_here
from nora.memory.app.offers import OFFER_BUDGET
from nora.memory.domain.pass_inputs import WakeInput
from nora.memory.domain.wake import WakePolicy
from tests.infra.test_graph_read_tools import specs
from tests.infra.test_graph_threads import CANARY, A, B, _Graph, _reads
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_offers import QUESTION, C, Offers
from tests.infra.test_offers import offers as offers
from tests.infra.test_pass_anchors import SCOPE
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_retrieval_scope import ROOM, UNIT

KEPT = "The generated pier was visited on every single evening of that generated week"
WAKE = WakePolicy(quiet_seconds=1, cue_quiet_seconds=1, batch_max=1, max_age_seconds=1,
                  cooldown_seconds=1, max_concurrent_sessions=1, backoff_max_seconds=1,
                  zone=UTC)


@pytest.mark.parametrize("where", ["question", "option"])
@pytest.mark.parametrize(("words", "read", "said", "status"), [
    (KEPT, lambda: remember_internal(KEPT, "claim:kept"), KEPT, "refused"),
    (KEPT, lambda: remember_kept_here(KEPT, location=True), "", "refused"),
    (KEPT, lambda: remember_kept_here(KEPT, location=True), f"Ask them: {KEPT}", "ok"),
    ("At 10.123456, 20.123456", lambda: None, "", "refused"),
    (KEPT, lambda: None, "", "ok"),
], ids=["nobody's to hear", "a location, in a room without", "as the asker wrote it",
        "coordinates", "for anybody"])
async def test_the_words_of_an_offer_pass_the_guards_of_a_draft(
    offers, where, words, read, said, status,
):
    asked = {"question": words} if where == "question" else {"options": ["Harbour", words]}
    result = await offers.put([A], read=read, said=said, **asked)
    assert result["status"] == status, result
    assert len(await offers.listed()) == (status == "ok")


async def test_for_somebody_of_another_unit_an_offer_is_not_there(offers):
    await offers.put([A, B])
    (offer,) = await offers.listed()
    for answer, nothing in (
        (await offers.one(offer["id"], C), await offers.one("generated-no-offer", C)),
        ((await offers.ask("GET", f"/v1/graph/offers?unit={UNIT}", C))[1],
         (await offers.ask("GET", "/v1/graph/offers?unit=generated-no-unit", C))[1]),
        (await offers.pick(offer["id"], who=C), await offers.pick("generated-no-offer", who=C)),
    ):
        for body in (answer, nothing):
            body.pop("observed_at", None)
            body.pop("trace", None)
            for field in ("id", "subject", "recorded_at"):
                (body["payload"] or {}).pop(field, None)
        assert answer == nothing
        assert answer["outcome"] in ("nothing_found", "rejected")
    assert await offers.items() == []


async def _walk(offers: Offers, limit: int) -> list[dict]:
    seen, cursor = [], ""
    while cursor is not None:
        _, body = await offers.ask("GET", f"/v1/graph/offers?unit={UNIT}&limit={limit}"
                                   + (f"&cursor={cursor}" if cursor else ""))
        assert body["outcome"] == "ok", body
        page = body["payload"]
        assert page["complete"] is True and len(page["items"]) <= limit
        seen += page["items"]
        assert len(seen) <= 101, "a walk of at most 101 offers did not end"
        cursor = page["next_cursor"]
    return seen


@pytest.mark.parametrize("many", [3, 30, 101])
async def test_every_offer_of_a_unit_is_read_however_many_there_are(offers, many):
    matter = await offers.world.intention(ROOM, content="Plan the generated dinner")
    made = [(await offers.put(
        [A], matter=matter, question=f"Generated question {n}?", ends=n % 10 != 0,
        until=offers.now + timedelta(hours=1 + (many - n) % 40)))["intention"]
        for n in range(many)]
    shown = await _walk(offers, 40)
    assert sorted(offer["intention"] for offer in shown) == sorted(made)
    ends = [(offer["until"] is None, offer["until"] or "", offer["id"]) for offer in shown]
    assert ends == sorted(ends)
    (thread,) = await offers.threads()
    assert thread["offer"] == shown[0]


async def test_a_cursor_that_is_none_is_refused(offers):
    status, _ = await offers.ask("GET", f"/v1/graph/offers?unit={UNIT}&cursor=generated")
    assert status == 400


@asynccontextmanager
async def _statements(offers: Offers) -> AsyncIterator[list[str]]:
    told: list[str] = []

    def _count(_conn: Any, _cursor: Any, statement: str, *_more: Any) -> None:
        told.append(statement)

    sa.event.listen(offers.engine.sync_engine, "before_cursor_execute", _count)
    try:
        yield told
    finally:
        sa.event.remove(offers.engine.sync_engine, "before_cursor_execute", _count)


async def test_a_list_of_threads_without_offers_asks_nothing_for_them(offers):
    """Three intentions that wait for a fact, one of them of a poll, and no offer anywhere."""
    now = int(offers.now.timestamp() * 1000)
    await SqlObservationStore(offers.engine, registration=offers.registration).append(
        observation=Observation(
            object_kind="poll", scope=SourceScope("signal", "", ROOM), object_ref="generated-poll",
            operation="create", payload=PollPayload(question="When?", options=(("1", "Now"),)),
            actor_status="not_supplied", occurred_ms=now, received_ms=now,
            time_quality="upstream"), event_id="generated-poll", source_digest="generated-poll")
    async with offers.engine.connect() as conn:
        poll = await conn.scalar(sa.select(PLATFORM_OBJECT_STATE.c.graph_id))
    for n, fact in enumerate((poll, f"aggregate:{1:064x}", f"aggregate:{2:064x}")):
        await offers.world.intention(ROOM, content=f"Generated plan {n}", condition={
            "form": "predicate", "value": {
                "graph_id": fact, "path": ["source_state", "state"], "equals": "closed"}})
    path = f"/v1/graph/threads?unit={UNIT}"
    async with _statements(offers) as off:
        without = (await offers.ask("GET", path, off=True))[1]
    async with _statements(offers) as on:
        with_offers = (await offers.ask("GET", path))[1]
    assert without["outcome"] == "ok" and without["payload"] == with_offers["payload"]
    assert [item["offer"] for item in without["payload"]["items"]] == [None] * 3
    async with _statements(offers) as alone:
        await _reads(_Graph(offers.world.scenario)).list_threads(A, unit=UNIT)
    assert len(off) == len(alone)
    assert len(on) == len(alone) + 1  # whether anything waits on an offer, and no more


async def test_an_offer_about_a_step_stands_on_the_thread_of_its_matter(offers):
    make = offers.world.intention
    before = await make(ROOM, content="Plan the generated dinner")
    matter = await make(ROOM, content="Plan the generated trip")
    step = await make(ROOM, content="Find a generated place", serves=[before])
    deeper = await make(ROOM, content="Ask about the generated evening", serves=[step])
    step = await make(ROOM, op="revise", base=step, content="Find a better place", serves=[matter])
    made = await offers.put([A], matter=deeper)
    assert made["status"] == "ok", made
    threads = {thread["text"]: thread["offer"] for thread in await offers.threads()}
    assert threads.pop("Plan the generated dinner") is None  # the step serves it no more
    ((matter_, offer),) = threads.items()
    assert matter_ == "Plan the generated trip" and offer["intention"] == made["intention"]


async def test_a_step_with_too_many_links_leaves_the_threads_readable_and_says_so(
    offers, monkeypatch,
):
    make = offers.world.intention
    matter = await make(ROOM, content="Plan the generated trip")
    step = await make(ROOM, content="Find a generated place", serves=[matter])
    for n in range(5):
        await make(ROOM, content=f"Generated errand {n}", serves=[step])
    await offers.put([A], matter=step)
    path = f"/v1/graph/threads?unit={UNIT}"
    assert (await offers.ask("GET", path))[1]["payload"]["complete"] is True
    monkeypatch.setattr("nora.memory.app.offers.OFFER_BUDGET", replace(
        OFFER_BUDGET, anchors=4, candidates=4, edges=8))
    body = (await offers.ask("GET", path))[1]
    assert body["outcome"] == "ok" and body["payload"]["complete"] is False
    (thread,) = body["payload"]["items"]
    one = (await offers.ask("GET", f"/v1/graph/threads/{thread['id']}"))[1]
    assert (one["outcome"], one["from"]["complete"]) == ("ok", False)


async def test_no_pick_is_taken_while_cards_are_off(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    _, answer = await offers.ask("POST", "/v1/intake/operations", A, {
        "id": str(uuid4()), "kind": "pick", "subject": offer["id"], "option": "1"}, off=True)
    assert (answer["outcome"], answer["payload"]) == ("unavailable", None)
    assert await offers.items() == []
    shown = (await offers.ask("GET", f"/v1/graph/offers/{offer['id']}", off=True))[1]["payload"]
    assert (shown["state"], shown["can_pick"]) == ("open", False)


async def test_only_an_intention_that_waits_on_an_offer_is_replaced(offers):
    matter = await offers.world.intention(ROOM, content="Plan the generated dinner")
    result = await offers.put([A], matter=matter, replaces=matter)
    assert result["status"] == "refused" and "replaces" in result["note"]
    made = await offers.put([A], matter=matter)
    await offers.pick((await offers.listed())[0]["id"])
    await offers.close()
    ended = await offers.put([A], matter=matter, replaces=made["intention"])
    assert ended["status"] == "refused" and "replaces" in ended["note"]
    assert (await offers.intention(matter))["state"] == "open"


async def _stimuli(offers: Offers) -> list[GraphStimulus]:
    s = GRAPH_STIMULUS.c
    async with offers.engine.connect() as conn:
        rows = (await conn.execute(sa.select(GRAPH_STIMULUS).where(
            s.source == "platform_observation").order_by(s.eligible_at))).all()
    return [GraphStimulus(
        row.unit, row.kind, row.graph_id, row.eligible_at, row.source, row.room, row.identity,
        tuple(row.cues), platform=row.platform, event_kind=row.event_kind) for row in rows]


async def test_a_pick_is_an_urgent_stimulus_and_an_offer_none(offers):
    await offers.put([A, B])
    assert await _stimuli(offers) == []
    (offer,) = await offers.listed()
    await offers.pick(offer["id"], "2")
    (stimulus,) = await _stimuli(offers)
    assert (stimulus.identity, stimulus.event_kind) == (A, PICK_EVENT) and WAKE.urgent(stimulus)
    async with offers.engine.connect() as conn:  # as a replay names both
        names = (await conn.execute(sa.select(*emission_names(PLATFORM_OBSERVATION)).order_by(
            PLATFORM_OBSERVATION.c.id))).all()
    assert [name.event_kind for name in names] == ["offer", PICK_EVENT]


async def test_a_wake_and_a_read_say_what_was_asked_and_who_chose_what(offers):
    scenario = offers.world.scenario
    made = await offers.put([A, B])
    (offer,) = await offers.listed()
    await offers.pick(offer["id"], "2")
    now = datetime.now(UTC) + timedelta(seconds=1)
    woken = await _assembler(scenario).assemble(
        "wake", WakeInput(tuple(await _stimuli(offers))), (), SCOPE, now)
    said = woken.render()
    assert 'kind="answer_to_your_offer"' in said
    assert f"{A} picked “Garden” for “{QUESTION}”" in said

    read = specs(scenario, clock=lambda: now)["graph_read"]
    with offers.turn(ROOM, offer["id"], made["intention"]):
        head = (await read(offer["id"]))["rows"]
        holder = (await read(made["intention"]))["rows"]
    assert f"Choice put to {A}, {B}: “{QUESTION}” “Harbour”, “Garden”" in head
    assert f"{A} picked “Garden”. No pick yet from {B}" in head
    assert "Closes when everyone asked has picked" in holder


async def test_what_holds_an_offer_open_cannot_end_while_a_pick_is_written(offers):
    made = await offers.put([A])
    (offer,) = await offers.listed()
    end = sa.update(INTENTION).where(INTENTION.c.id == made["intention"]).values(
        content=INTENTION.c.content)
    async with offers.engine.begin() as picking, offers.engine.connect() as other:
        assert await hold_open(picking, offer["id"]) is True
        await other.execute(sa.text("SET LOCAL lock_timeout = '200ms'"))
        assert await hold_open(other, offer["id"]) is True  # somebody else may pick meanwhile
        with pytest.raises(DBAPIError, match="lock timeout"):
            await other.execute(end)


async def test_one_operation_sent_twice_at_once_is_one_pick(offers):
    await offers.put([A])
    (offer,) = await offers.listed()
    pick, operation = NewPick(UNIT, offer["id"], A, (A,), "1"), uuid4()
    scope = SourceScope("signal", "nora", ROOM)
    async with offers.engine.begin() as conn:
        await offers.picks._heads.begin_room_write(conn, scope, UNIT)  # both must wait here
        both = [asyncio.create_task(offers.picks.record(pick, operation_id=operation,
                                                        now=offers.now)) for _ in range(2)]
        async with offers.engine.connect() as watch:
            # Not pg_stat_activity: it is read once per transaction, maybe before both connect.
            async with asyncio.timeout(10):
                while await watch.scalar(sa.text(  # noqa: ASYNC110
                    "SELECT count(*) FROM pg_locks JOIN pg_database d ON d.oid = database "
                    "WHERE datname = current_database() AND locktype = 'advisory' AND NOT granted"
                )) < 2:
                    await asyncio.sleep(0.02)
    first, second = await asyncio.gather(*both)
    assert isinstance(first, RecordedPick) and first == second
    assert len(await offers.items()) == 1


async def test_a_question_with_the_canary_in_it_is_not_shown(offers):
    await offers.put([A], question=f"Generated {CANARY}?")
    assert [offer["question"] for offer in await offers.listed()] == [None]


async def test_an_offer_about_a_next_step_stands_on_the_matter_it_rests_on(offers):
    make, said = offers.world.intention, await offers.world.message("msg-trip", "A trip?")
    trip = await offers.world.situation("Generated trip", ROOM, (said,), "plan")
    made = await offers.put([A], matter=await make(
        ROOM, content="Find a generated place", rests_on=[trip]))
    assert made["status"] == "ok", made
    [thread] = await offers.threads()
    assert (thread["text"], thread["offer"]["intention"]) == ("Generated trip", made["intention"])

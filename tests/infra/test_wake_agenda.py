"""Verify wake agenda resolution of superseded dependency stimuli and full-batch bounds."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import SOCIAL_ITEM, SOCIAL_ITEM_COUNT
from nora.memory import WakeClaim, WakeClosed, WakeInput
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.app.act_scope import pass_shown
from nora.memory.domain.admission_proposals import Retire, Revise, Scope
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from tests.infra.test_cognitive_graph_admission import CLAIM_PROPOSAL
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import SCOPE, pointers, reader
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_pass_leftovers import CONTEXT
from tests.infra.test_retrieval_scope import AT, PERSON, READ, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP
from tests.infra.test_wake_gatherings import _taken_back_stay
from tests.infra.test_wake_runner import WakeModel, _stored_message, observation, runner

_WAKE_PASS = replace(CONTEXT, unit=UNIT, occasion="wake", writer="reflection")


def _claim_proposal(graph_id: str, content: str):
    return replace(
        CLAIM_PROPOSAL,
        id=graph_id,
        content=content,
        scope=Scope(UNIT, exposure=None),
        citations=("observed-source",),
    )


def _block(prompt: str, name: str) -> str:
    return prompt.split(f"<{name}", 1)[1].split(f"</{name}>", 1)[0]


@pytest.mark.parametrize("case", ["revise", "retire", "double_revise", "dispute_revised"])
async def test_wake_resolves_superseded_dependency_stimulus_to_its_head(scenario, case):
    await pointers(scenario)
    await _stored_message(scenario, "observed-source", "I prefer copper lanterns.", at=AT)
    admission = service(scenario, slots(scenario))
    base_id = "claim:dependency-base"
    admitted = await admission.admit(
        (_claim_proposal(base_id, "Original lantern preference."),),
        _WAKE_PASS,
        ("observed-source",),
    )
    assert admitted.outcomes[0].id == base_id
    await intention(scenario, "dependent-intention", content="Check copper lantern availability.")
    await write_edge(scenario, "dependent-intention", base_id, "rests_on")

    stimuli_store = SqlGraphStimuli(scenario.engine)
    if case == "dispute_revised":
        intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
        await intake.dispute(
            unit=UNIT, author=PERSON, claim_id=base_id, at=AT + timedelta(seconds=1),
        )
        head_id = "claim:dependency-dispute-head"
        revised = await admission.admit(
            (Revise(base=base_id, replacement=_claim_proposal(head_id, "Revised after dispute.")),),
            _WAKE_PASS,
            ("observed-source", base_id),
        )
        assert revised.revisions[0].id == head_id
        claimed_stimuli = tuple(
            s for s in await stimuli_store.read(UNIT)
            if s.source == "dispute" and s.kind == "dependency"
        )
    elif case == "retire":
        head_id = "claim:dependency-retired"
        retired = await admission.admit(
            (Retire(
                id=head_id, base=base_id, basis="inferred",
                scope=Scope(UNIT, exposure=None), reasoning="deduced", confidence="high",
            ),),
            _WAKE_PASS,
            ("observed-source", base_id),
        )
        assert retired.retirements[0].id == head_id
        claimed_stimuli = tuple(
            s for s in await stimuli_store.read(UNIT) if s.source == "admission"
        )
    else:
        first_rev = "claim:dependency-rev-1"
        revised = await admission.admit(
            (Revise(base=base_id, replacement=_claim_proposal(first_rev, "First revision.")),),
            _WAKE_PASS,
            ("observed-source", base_id),
        )
        assert revised.revisions[0].id == first_rev
        head_id = first_rev
        if case == "double_revise":
            head_id = "claim:dependency-rev-2"
            second = await admission.admit(
                (Revise(base=first_rev, replacement=_claim_proposal(head_id, "Second revision.")),),
                _WAKE_PASS,
                ("observed-source", first_rev),
            )
            assert second.revisions[0].id == head_id
        claimed_stimuli = tuple(
            s for s in await stimuli_store.read(UNIT)
            if s.source == "admission" and s.graph_id == base_id
        )

    assert len(claimed_stimuli) == 1
    assert claimed_stimuli[0].graph_id == base_id

    seen_shown: set[str] = set()
    model = WakeModel([], observe=lambda: seen_shown.update(pass_shown() or ()))
    wake = WakeClaim(GROUP, claimed_stimuli, await scenario.now(), f"wake-dep-{case}")
    outcome = await runner(scenario, model).run(wake)
    assert isinstance(outcome, WakeClosed)

    agenda = _block(model.prompt(), "changes")
    expected_text = {
        "revise": "First revision.",
        "retire": "Retired.",
        "double_revise": "Second revision.",
        "dispute_revised": "Revised after dispute.",
    }[case]
    assert expected_text in agenda
    assert "Check copper lantern availability." in agenda
    assert head_id in seen_shown
    assert base_id not in seen_shown

    assembled = await _assembler(scenario).assemble(
        "wake", WakeInput(claimed_stimuli), (), SCOPE, await scenario.now(),
    )
    assert [s.graph_id for s in assembled.agenda_stimuli] == [base_id]

    if case == "retire":
        # Non-wake resolve_rows must keep its general inactive-anchor rule unchanged.
        from nora.access import IdentityAccess
        from nora.agent.lineage import LineagePolicy
        from nora.memory.adapters.query_engine import SqlGraphQueryEngine

        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        lineage = LineagePolicy.from_policy(scenario.policy, access=access)
        engine = SqlGraphQueryEngine(scenario.engine, access, lineage)
        budget = GraphReadBudget(16, 16, 8, 32, 16, 12)
        async with engine.open_audience(
            READ, frozenset(), GraphReadTime(await scenario.now()), budget,
        ) as read:
            resolved = await read.resolve_rows((base_id,))
        assert resolved.status == "ok"
        assert resolved.values == ()


async def test_full_80_stimulus_wake_keeps_all_stimuli_and_standing_intentions(scenario):
    await pointers(scenario)
    base_time = await scenario.now() - timedelta(minutes=10)
    await _stored_message(scenario, "observed-source", "Initial observation.", at=base_time)
    admission = service(scenario, slots(scenario))
    base_id = "claim:batch-base"
    rev_id = "claim:batch-rev"
    await admission.admit(
        (_claim_proposal(base_id, "Base claim for batch."),), _WAKE_PASS, ("observed-source",),
    )
    await intention(scenario, "dependent-intention", content="Dependent commitment in batch.")
    await write_edge(scenario, "dependent-intention", base_id, "rests_on")
    await intention(scenario, "standing-intention", content="Unrelated standing commitment.")
    await admission.admit(
        (Revise(base=base_id, replacement=_claim_proposal(rev_id, "Revised claim in batch.")),),
        _WAKE_PASS,
        ("observed-source", base_id),
    )
    [dep_stimulus] = [
        s for s in await SqlGraphStimuli(scenario.engine).read(UNIT)
        if s.source == "admission" and s.graph_id == base_id
    ]
    item_stimuli = []
    for index in range(1, 80):
        graph_id = f"msg-{index:02d}"
        at = base_time + timedelta(seconds=index)
        await _stored_message(scenario, graph_id, f"Batch message {index}.", at=at)
        item_stimuli.append(replace(observation(graph_id), eligible_at=at))
    now = await scenario.now()
    claimed_stimuli = (dep_stimulus, *item_stimuli)
    assert len(claimed_stimuli) == 80

    model = WakeModel([])
    wake = WakeClaim(GROUP, claimed_stimuli, now, "wake-full-batch-80")
    outcome = await runner(scenario, model).run(wake)
    assert isinstance(outcome, WakeClosed)

    standing = _block(model.prompt(), "intentions_and_situations")
    assert "Dependent commitment in batch." in standing
    assert "Unrelated standing commitment." in standing

    assembled = await _assembler(scenario).assemble(
        "wake", WakeInput(claimed_stimuli), (), SCOPE, now,
    )
    assert assembled.agenda_stimuli == tuple(claimed_stimuli)


async def test_wake_opens_claimed_stimuli_when_secondary_refs_exceed_anchor_cap(scenario):
    await pointers(scenario)
    now = await scenario.now()
    claimed_stimuli = []
    for index in range(10):
        graph_id = f"claimed-msg-{index:02d}"
        at = now - timedelta(minutes=5) + timedelta(seconds=index)
        await _stored_message(scenario, graph_id, f"Claimed message {index}.", at=at)
        dependents = tuple(f"extra-dep-{index}-{n}" for n in range(26))
        claimed_stimuli.append(GraphStimulus(
            UNIT, "new_item", graph_id, at, "messages", f"signal:{ROOM}", PERSON,
            dependents=dependents,
        ))
    data = WakeInput(tuple(claimed_stimuli))

    seeds = await reader(scenario).build(declaration("wake"), data, SCOPE, now)
    assert seeds.cause is None
    assert seeds.partial is not None
    assert tuple(s.graph_id for s in claimed_stimuli) == seeds.anchors.graph_ids[:10]

    assembled = await _assembler(scenario).assemble("wake", data, (), SCOPE, now)
    assert assembled.status == "partial"
    assert assembled.agenda_stimuli == tuple(claimed_stimuli)


async def test_a_full_batch_with_more_links_than_one_read_holds_still_finds_its_intention(scenario):
    await pointers(scenario)
    now = await scenario.now()
    stimuli = []
    for index in range(80):
        at = now - timedelta(minutes=5) + timedelta(seconds=index)
        await _stored_message(scenario, f"msg-{index:02d}", f"Batch message {index}.", at=at)
        stimuli.append(replace(observation(f"msg-{index:02d}"), eligible_at=at))
    for told in ("told-1", "told-2", "told-3", "told-4"):  # four links each, past the cap of 256
        await scenario.item(told)
        for stimulus in stimuli:
            await write_edge(scenario, told, stimulus.graph_id, "cites")
    await intention(scenario, "answers-the-last")
    await write_edge(scenario, "answers-the-last", "msg-79", "rests_on")

    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput(tuple(stimuli)), SCOPE, now)
    # Nothing but the talk that these messages are in, which was never folded.
    assert (seeds.cause, seeds.partial) == (None, "question_unread")
    assert "answers-the-last" in seeds.wake_anchors

    model = WakeModel([])
    wake = WakeClaim(GROUP, tuple(stimuli), now, "wake-many-links")
    assert isinstance(await runner(scenario, model).run(wake), WakeClosed)


async def test_one_row_with_more_links_than_a_read_holds_leaves_the_pass_partial(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "cited-often", "Generated message.", at=AT)
    for index in range(257):
        await scenario.item(f"citing-{index:03d}")
        await write_edge(scenario, f"citing-{index:03d}", "cited-often", "cites")
    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput((observation("cited-often"),)), SCOPE, await scenario.now())
    assert (seeds.cause, seeds.partial) == (None, "anchor_links_bound")


async def test_a_batch_of_unfinished_passes_with_more_rows_than_one_read_holds_is_shown_whole(
    scenario,
):
    await pointers(scenario)
    now = await scenario.now()
    stimuli = []
    for index in range(40):
        rows = tuple(f"left-{index:02d}-{n}" for n in range(8))  # 320 rows, past the cap of 256
        for row in rows:
            await scenario.item(row)
        stimuli.append(GraphStimulus(
            UNIT, "leftovers", rows[0], AT, "graph_deed", f"signal:{ROOM}", PERSON,
            dependents=rows[1:],
        ))
    data = WakeInput(tuple(stimuli))
    seeds = await reader(scenario).build(declaration("wake"), data, SCOPE, now)
    # Nothing but the talk that these messages are in, which was never folded.
    assert (seeds.cause, seeds.partial) == (None, "question_unread")
    assembled = await _assembler(scenario).assemble("wake", data, (), SCOPE, now)
    assert assembled.agenda_stimuli == tuple(stimuli)


async def test_a_stimulus_outside_the_scope_does_not_stop_the_rest(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "readable", "Generated message.", at=AT)
    await scenario.claim("unreadable", lineage=[["unresolved", None, None]])
    lost = replace(observation("unreadable"), kind="verdict", source="verify", room=None)
    model = WakeModel([])
    wake = WakeClaim(GROUP, (observation("readable"), lost), await scenario.now(), "wake-left-out")
    assert await runner(scenario, model).run(wake) == WakeClosed(unreadable=(lost,))
    assert "Generated message." in model.prompt()


async def test_a_wake_finds_the_head_of_an_intention_revised_many_times(scenario):
    await pointers(scenario)
    rows = [f"revision-{index:02d}" for index in range(40)]
    for index, row in enumerate(rows):
        last = index == len(rows) - 1
        await intention(scenario, row, state="open" if last else "superseded",
                        replaces=rows[index - 1] if index else None)
    first = replace(observation(rows[0]), kind="dependency", source="intention")
    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput((first,)), SCOPE, await scenario.now())
    assert (seeds.cause, seeds.stimulus_heads) == (None, {rows[0]: rows[-1]})


async def test_a_wake_shows_a_post_and_its_count_from_before_its_own_window(scenario):
    await pointers(scenario)
    old, now = AT - timedelta(days=800), await scenario.now()
    await scenario.social("old-post", PERSON)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(SOCIAL_ITEM).values(taken_at=old, occurred_at=old))
        await conn.execute(sa.insert(REGISTRY).values(id="old-count", unit=UNIT, kind="item"))
        await conn.execute(sa.insert(SOCIAL_ITEM_COUNT).values(
            graph_id="old-count", unit=UNIT, network="instagram", item_id="old-post",
            likes=3, likes_hidden=False, occurred_at=AT, asserted_at=AT, identities=[PERSON],
        ))
    stimuli = tuple(
        replace(observation(id_), source=source)
        for id_, source in (("old-post", "social_item"), ("old-count", "social_item_count"))
    )
    assembled = await _assembler(scenario).assemble("wake", WakeInput(stimuli), (), SCOPE, now)
    assert assembled.agenda_stimuli == stimuli


@pytest.mark.parametrize("revisions", [6, 12])
async def test_a_changed_belief_reaches_a_wake_however_often_its_intention_was_revised(
    scenario, revisions,
):
    await pointers(scenario)
    await _stored_message(scenario, "observed-source", "I prefer copper lanterns.", at=AT)
    await _stored_message(scenario, "beside-it", "Unrelated generated message.", at=AT)
    admission = service(scenario, slots(scenario))
    base = "claim:belief"
    await admission.admit(
        (_claim_proposal(base, "Original preference."),), _WAKE_PASS, ("observed-source",))
    for index in range(revisions):  # each earlier revision keeps its own link to the belief
        row = f"plan-{index:02d}"
        await intention(scenario, row, content="Buy the lantern.",
                        state="open" if index == revisions - 1 else "superseded",
                        replaces=f"plan-{index - 1:02d}" if index else None)
        await write_edge(scenario, row, base, "rests_on")
    revised = await admission.admit(
        (Revise(base=base, replacement=_claim_proposal("claim:belief-2", "New preference.")),),
        _WAKE_PASS, ("observed-source", base))
    assert revised.revisions[0].id == "claim:belief-2"
    [changed] = [s for s in await SqlGraphStimuli(scenario.engine).read(UNIT)
                 if s.source == "admission" and s.graph_id == base]
    assert len(changed.dependents) == revisions

    model = WakeModel([])
    wake = WakeClaim(GROUP, (observation("beside-it"), changed), await scenario.now(), "wake-plan")
    outcome = await runner(scenario, model).run(wake)
    assert isinstance(outcome, WakeClosed) and outcome.left_out == ()
    agenda = _block(model.prompt(), "changes")
    assert "New preference." in agenda and agenda.count("Buy the lantern.") == 1


async def test_of_two_stimuli_on_one_row_only_the_one_not_shown_is_given_back(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "one-row", "Generated message.", at=AT)
    shown = observation("one-row")
    lost = replace(shown, kind="leftovers", dependents=(await _taken_back_stay(scenario),))
    wake = WakeClaim(GROUP, (lost, shown), await scenario.now(), "wake-one-row")
    outcome = await runner(scenario, WakeModel([])).run(wake)
    assert isinstance(outcome, WakeClosed) and outcome.left_out == (lost,)


async def test_a_stay_whose_input_was_taken_back_does_not_stop_the_rest(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "readable", "Generated message.", at=AT)
    stay = await _taken_back_stay(scenario)
    lost = replace(observation(stay), kind="aggregate_crossing",
                   source="presence_stays")
    wake = WakeClaim(GROUP, (lost, observation("readable")), await scenario.now(), "wake-stay")
    outcome = await runner(scenario, WakeModel([])).run(wake)
    assert isinstance(outcome, WakeClosed) and outcome.left_out == (lost,)


async def test_a_belief_that_cites_a_taken_back_stay_does_not_stop_a_reflection(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "readable", "Generated message.", at=AT)
    await write_edge(scenario, "readable", "person-here", "about")
    stay = await _taken_back_stay(scenario)
    await scenario.claim("walk-belief", content={"text": "Generated walking habit"})
    await write_edge(scenario, "walk-belief", "person-here", "about")
    await write_edge(scenario, "walk-belief", stay, "cites")
    model = WakeModel([])
    wake = WakeClaim(GROUP, (observation("readable"),), await scenario.now(), "wake-belief")
    assert await runner(scenario, model).run(wake) == WakeClosed()
    prompt = model.prompt()
    assert "Generated message." in prompt and "Generated walking habit" in prompt
    assert 'status="partial"' in prompt and 'cause="aggregate_input_revoked"' in prompt
    assert stay not in prompt


async def test_an_old_row_whose_head_may_not_be_shown_closes_alone(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "readable", "Generated message.", at=AT)
    rows = [f"moved-{index:02d}" for index in range(14)]
    for index, row in enumerate(rows):
        last = index == len(rows) - 1
        await intention(scenario, row, state="open" if last else "superseded",
                        exposure="operator" if last else "internal", content="Hidden plan.",
                        replaces=rows[index - 1] if index else None)
    lost = replace(observation(rows[0]), kind="dependency", source="intention")
    readable = replace(observation("readable"), dependents=(rows[1],))
    model = WakeModel([])
    wake = WakeClaim(GROUP, (lost, readable), await scenario.now(), "wake-hidden-head")
    assert await runner(scenario, model).run(wake) == WakeClosed(unreadable=(lost,))
    assert "Hidden plan." not in model.prompt()

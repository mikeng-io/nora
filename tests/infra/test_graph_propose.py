"""Run reflection proposals through production admission and scoped retrieval."""

from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import room_handle
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_SEARCH, INTENTION
from nora.memory import ActAuthority, ReadingRoom, act_pass, graph_handles, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.app.act_scope import pass_shown, resolve_graph_handle
from nora.memory.domain.pass_inputs import WakeInput
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_anchors import NOW, SCOPE
from tests.infra.test_pass_assembly import _assembler
from tests.infra.test_pass_leftovers import CONTEXT
from tests.infra.test_retrieval_scope import AT, DM, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import service, slots
from tests.test_room_tools import _call

WAKE = replace(CONTEXT, occasion="wake", writer="reflection")
IN_CHINESE = replace(SCOPE, language="yue-Hant")
BASIS = {"reasoning": "deduced", "confidence": "high"}


def surface(scenario, **admitting):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    wire.tell_acquaintances(scenario.engine, access)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return wire.WakeToolSurface(
        service(scenario, slots(scenario), **admitting),
        wire.graph_read_tools(scenario.engine, access, lineage, None, None, zone=HONG_KONG),
        lambda platform, id_: Room(
            platform=platform, conversation_id=id_, roster_source=None, access=access,
        ),
        Metrics(), content_checks=False, offered=wire.WAKE_TOOLS,
        allowed_operations=wire.WAKE_OPERATIONS,
    )


def topic(ref="generated-topic", what="subject"):
    return {"op": "create_entity", "what": what, "name": "Generated subject", "citations": [],
            "ref": ref, **BASIS}


def claim_payload(**changes):
    return {"op": "create_claim", "part": "fact", "content": "Generated fact",
            "citations": ["observed-source"], **BASIS, **changes}


def about(target="generated-topic"):
    return {"target": target, **BASIS}


async def propose(scenario, operations, scope=SCOPE, **admitting):
    tool = next(tool for tool in surface(scenario, **admitting).bind(scope, NOW, lambda: None)
                if tool.tool_name == "graph_propose")
    return await _call(tool, operations=operations)


def wake_scope(*shown):
    return act_pass(ActAuthority(WAKE.unit, pass_context=WAKE), shown=frozenset(shown))


async def test_propose_reads_the_new_claim_and_its_topic_depth_one(scenario):
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        result = await propose(scenario, [
            topic(), claim_payload(about=[about()]),
        ])
        assert result["status"] == "ok", result
        entity, claim = result["operations"]
        neighbourhood = claim["neighbourhood"]
        assert {entity["id"], "observed-source", claim["id"]} <= {
            resolve_graph_handle(id_) for _, id_ in neighbourhood["keys"]
        }
        assert {entity["id"], claim["id"]} <= pass_shown()


async def test_a_claim_in_another_language_is_stored_and_asked_for_once_in_the_groups(scenario):
    await scenario.item("observed-source")
    await scenario.entity("entity-person", pointer_kind="identity", pointer_ref=PERSON)
    [tool] = [tool for tool in surface(scenario).bind(IN_CHINESE, NOW, lambda: None)
              if tool.tool_name == "graph_propose"]
    english = claim_payload(about=[about("entity-person")], content="Generated dinner.")

    async def sent(*changes):
        answer = await _call(tool, operations=[{**english, **change} for change in changes])
        assert {entry["status"] for entry in answer["operations"]} == {"admitted"}, answer
        asked = ["language `<rooms>` gives" in entry["note"] for entry in answer["operations"]]
        assert ("repair" in answer["note"]) is any(asked)
        return [entry["id"] for entry in answer["operations"]], asked

    fine = {"content": "星期六食飯。"}
    with wake_scope("observed-source", "entity-person"):
        [_, _, held], asked = await sent({**fine, "summary": "Saturday."}, {
            **fine, "summary": ["Saturday"]}, fine)
        assert asked == [True, False, False]
        [again], asked = await sent({"op": "revise", "base": held, "content": "Generated lunch."})
        assert asked == [True]
        assert (await sent({"op": "revise", "base": again, "content": "Generated tea."}))[1] == [
            False]


async def test_a_revision_keeps_each_part_it_does_not_name_and_never_the_old_title(scenario):
    for source in ("observed-source", "later-source"):
        await scenario.item(source)
    plan = claim_payload(part="situation", sort="plan", title="Dinner", summary="On Friday.",
                         content="Dinner.", about=[about()], ref="dinner",
                         valid_from="2026-10-02", valid_to="2026-10-02", part_of_day="evening")
    c = CLAIM.c
    with wake_scope("observed-source", "later-source"):
        [_, first] = (await propose(scenario, [topic(), plan]))["operations"]
        [second] = (await propose(scenario, [claim_payload(
            op="revise", base=first["id"], part="situation", content="Dinner, seven come.",
            citations=["later-source"])]))["operations"]
        [third] = (await propose(scenario, [claim_payload(
            op="revise", base=second["id"], part="situation", content="Dinner, some other day.",
            citations=["later-source"], valid_from="")]))["operations"]
    async with scenario.engine.connect() as conn:
        rows = {row.id: row for row in await conn.execute(sa.select(
            c.id, c.title, c.summary, c.sort, c.valid_from, c.valid_to, c.part_of_day))}
    was, kept, open_again = (rows[one["id"]][1:] for one in (first, second, third))
    assert was[2] == "plan" and None not in was
    assert kept == (None, None, *was[2:])
    assert open_again == (None, None, "plan", None, None, None)


async def test_wake_can_cite_and_read_the_bracketed_handle_on_a_rendered_row(scenario):
    from tests.infra.test_graph_read_tools import specs

    key = "item:" + "24c9" * 16
    await scenario.item(key)
    read = specs(scenario)["graph_read"]
    with wake_scope():
        result = await read(key)
        handle = result["rows"].split()[0]
        assert handle == "[24c]"
        answer = await propose(scenario, [claim_payload(citations=[handle])])
        assert answer["status"] == "ok", answer
        assert (await read(handle, depth=0))["keys"] == [["item", "24c"]]
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == answer["operations"][0]["id"], EDGE.c.type == "cites",
        )) == key


@pytest.mark.parametrize("citation", ["observed-source", "[observed-source]"])
async def test_graph_propose_refuses_a_real_citation_the_pass_did_not_see(scenario, citation):
    await scenario.item("observed-source")
    with wake_scope():
        result = await propose(scenario, [claim_payload(citations=[citation])])
    [refused] = result["operations"]
    assert (refused["status"], refused.get("reason")) == ("refused", "citation_not_shown")


async def test_graph_propose_rechecks_a_shown_citation_after_forget(scenario):
    await scenario.item("observed-source")
    await scenario.item("visible-control")
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    with wake_scope("observed-source", "visible-control"):
        await intake.forget(unit=UNIT, author=PERSON, targets=("observed-source",), at=AT)
        result = await propose(scenario, [
            claim_payload(), claim_payload(citations=["visible-control"]),
        ])
    refused, admitted = result["operations"]
    assert (refused["status"], refused.get("reason")) == ("refused", "citation_not_shown")
    assert "observed-source" not in str(refused)
    assert admitted["status"] == "admitted"


async def test_wake_admits_a_told_claim_citing_the_speaker(scenario):
    statement = "I work as a carpenter"
    await scenario.item("observed-source", body=statement)
    with wake_scope("observed-source"):
        result = await propose(scenario, [claim_payload(content=statement, reasoning="told")])
    [claim] = result["operations"]
    assert claim["status"] == "admitted", result
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(
            CLAIM.c.reasoning, CLAIM.c.content,
        ).where(CLAIM.c.id == claim["id"]))).one()
        citations = (await conn.execute(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == claim["id"], EDGE.c.type == "cites",
        ))).scalars().all()
    assert row == ("told", statement)
    assert citations == ["observed-source"]


async def test_graph_propose_indexes_the_about_person_for_search_and_profile(scenario):
    from nora.memory.domain.presentations import EntityAnchor, profile
    from tests.infra.test_graph_read_tools import specs
    from tests.infra.test_retrieval_scope import BOUNDS, OTHER, READ

    phrase = "Generated interest in copper lanterns"
    await scenario.entity("person-here", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.item("observed-source", body=phrase)
    await scenario.item("observed-other", body=phrase, person=OTHER)
    with wake_scope("observed-source", "observed-other", "person-here"):
        result = await propose(scenario, [
            claim_payload(content=f"{phrase} from the subject", reasoning="told", about=[
                about("person-here"),
            ]),
            claim_payload(content=f"{phrase} from a peer", reasoning="told", about=[
                about("person-here"),
            ], citations=["observed-other"]),
        ])
    own, peer = result["operations"]
    assert own["status"] == peer["status"] == "admitted", result

    now = await scenario.now()
    search = specs(scenario, clock=lambda: now)["graph_search"]
    with wake_scope():
        found = await search(kind="claim", person="Fixture reader", exact_terms=[phrase])
        assert found["status"] == "ok", found
        assert {resolve_graph_handle(key) for kind, key in found["keys"] if kind == "claim"} == {
            own["id"], peer["id"],
        }

    bound = replace(BOUNDS, until=now)
    claims = await scenario.service().read_claims(
        READ, ("person-here",), bound, concerns=frozenset(), as_of=None, now=now,
    )
    person = EntityAnchor("person-here", PERSON)
    facts = dict(profile(claims, person, {PERSON: "Fixture reader"}).parts)["fact"]
    assert [row.graph_id for row in facts] == [own["id"], peer["id"]]


def _wake_claim_backfill():
    from pathlib import Path

    cutover = (Path(__file__).resolve().parents[2] / "nora/infra/sql/migrations/versions"
               / "0165_cognitive_graph_cutover.sql")
    backfill = cutover.read_text().split("-- Backfill wake claim subjects", 1)[1]
    return backfill.split("\n", 1)[1].split(";", 1)[0]


async def test_wake_claim_subject_backfill_refreshes_search_planes(scenario):
    await scenario.entity("person-here", pointer_kind="identity", pointer_ref=PERSON)
    await scenario.claim("older-claim", occasion="wake")
    from tests.infra.test_retrieval_scope import write_edge

    await write_edge(scenario, "older-claim", "person-here", "about")
    statement = _wake_claim_backfill()
    async with scenario.engine.begin() as conn:
        index_subjects = sa.select(GRAPH_SEARCH.c.identities).where(
            GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == "older-claim",
        )
        assert await conn.scalar(index_subjects) == []
        await conn.exec_driver_sql(statement)
        await conn.exec_driver_sql(statement)
        assert await conn.scalar(index_subjects) == [PERSON]
        assert await conn.scalar(sa.select(CLAIM.c.identities).where(
            CLAIM.c.unit == UNIT, CLAIM.c.id == "older-claim",
        )) == [PERSON]


@pytest.mark.parametrize("trait_outcome", ["admitted", "refused", "malformed", "shown"])
async def test_guess_promotion_requires_an_admitted_trait(scenario, trait_outcome):
    await scenario.item("observed-source")
    await scenario.item("second-observation")
    with wake_scope("observed-source", "second-observation"):
        result = await propose(scenario, [claim_payload(
            part="guess", prediction="Returns to the fixture pier",
            window_end=(NOW.replace(day=2)).isoformat(),
        )])
        [guess] = result["operations"]
        assert guess["status"] == "admitted", result
        retire = {
            "op": "retire", "base": guess["id"], "confirmed_by": "promoted-trait",
            "citations": ["observed-source"], **BASIS,
        }
        trait = claim_payload(
            part="trait", ref="promoted-trait", citations=["observed-source", "second-observation"],
        )
        if trait_outcome == "refused":
            trait["citations"] = ["not-shown"]
        if trait_outcome == "malformed":
            trait.pop("content")
        if trait_outcome == "shown":
            [promoted] = (await propose(scenario, [trait]))["operations"]
            assert promoted["status"] == "admitted", promoted
            retire["confirmed_by"] = next(
                key for _, key in promoted["neighbourhood"]["keys"]
                if resolve_graph_handle(key) == promoted["id"]
            )
            [retired] = (await propose(scenario, [retire]))["operations"]
        else:
            sibling = claim_payload(part="trait", content="Generated sibling trait", ref="sibling")
            result = await propose(scenario, [retire, sibling, trait])
            retired, other, promoted = result["operations"]
            assert other["status"] == "admitted", result
    admitted = trait_outcome in ("admitted", "shown")
    async with scenario.engine.connect() as conn:
        state = await conn.scalar(sa.select(CLAIM.c.state).where(CLAIM.c.id == guess["id"]))
        if admitted:
            confirmed_by = await conn.scalar(sa.select(EDGE.c.dst_id).where(
                EDGE.c.src_id == retired["id"], EDGE.c.type == "draws_on",
            ))
            assert confirmed_by == promoted["id"]
    if admitted:
        assert retired["status"] == promoted["status"] == "admitted", result
        assert state == "superseded"
        assert "Graded confirmed." in retired["neighbourhood"]["rows"]
        assert "Confirmed by [" in retired["neighbourhood"]["rows"]
    else:
        assert retired["status"] == promoted["status"] == "refused", result
        assert state == "live"


async def test_unrelated_guess_retirement_is_independent_of_a_trait_in_the_same_call(scenario):
    from tests.infra.test_retrieval_scope import OTHER

    await scenario.entity("other-person", pointer_kind="identity", pointer_ref=OTHER)
    await scenario.item("observed-source")
    await scenario.claim(
        "unrelated-guess", part="guess", identities=[PERSON],
        prediction="Returns to the generated garden", window_end=NOW.replace(day=2),
    )
    with wake_scope("observed-source", "other-person", "unrelated-guess"):
        result = await propose(scenario, [
            claim_payload(part="trait", about=[about("other-person")]),
            {"op": "retire", "base": "unrelated-guess", "citations": ["observed-source"], **BASIS},
        ])
    trait, retired = result["operations"]
    assert trait["status"] == retired["status"] == "admitted", result
    assert "Confirmed by [" not in retired["neighbourhood"]["rows"]


async def test_orphan_entity_needs_an_evidenced_sibling(scenario):
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        result = await propose(scenario, [topic()])
        assert result["operations"][0].get("reason") == "orphan_entity"
        result = await propose(scenario, [topic(), claim_payload(about=[about()])])
        assert [entry["status"] for entry in result["operations"]] == ["admitted", "admitted"]


async def test_graph_propose_checks_lessons_separately_from_unknown_fields(scenario):
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        result = await propose(scenario, [
            claim_payload(part="lesson"), claim_payload(typo="ignored?"), claim_payload(),
        ])
    lesson, unknown, admitted = result["operations"]
    assert (lesson.get("reason"), lesson.get("field")) == ("lesson_not_about_nora", "about")
    assert (unknown.get("reason"), unknown.get("field")) == ("invalid_field", "typo")
    assert admitted["status"] == "admitted"


async def test_graph_propose_thin_lesson_points_to_situation(scenario):
    await scenario.entity("nora-pointer", pointer_kind="nora", pointer_ref="nora")
    await scenario.item("observed-source")
    with wake_scope("observed-source", "nora-pointer"):
        result = await propose(scenario, [claim_payload(
            part="lesson", content="Pause briefly before summarizing a decision.",
            about=[about("nora-pointer")],
        )])

    [refusal] = result["operations"]
    assert (refusal["status"], refusal["reason"]) == ("refused", "thin_evidence")
    assert "deduced situation" in refusal["note"]


async def test_an_inferred_edge_keeps_its_own_observed_citation(scenario):
    await scenario.item("observed-source")
    await scenario.item("observed-evidence")
    await scenario.entity("observed-topic")
    with wake_scope("observed-source", "observed-evidence", "observed-topic"):
        result = await propose(scenario, [{
            "op": "add_edge", "type": "about", "source": "observed-source",
            "target": "observed-topic", "citations": ["observed-evidence"], **BASIS,
        }])
    [edge] = result["operations"]
    assert edge["status"] == "admitted", result
    async with scenario.engine.connect() as conn:
        links = (await conn.execute(sa.select(
            EDGE.c.type, EDGE.c.src_id, EDGE.c.dst_id,
        ).order_by(EDGE.c.type))).all()
    assert links == [
        ("about", "observed-source", "observed-topic"),
        ("cites", edge["id"], "observed-evidence"),
    ]


async def test_wake_links_a_non_message_and_an_exchange_to_an_evidenced_entity(scenario):
    from nora.infra.sql.cognitive_graph_schema import GRAPH_EXCHANGE
    from nora.infra.sql.graph_exchanges import SqlExchanges

    await scenario.social("generated-play-item", PERSON)
    await scenario.item("generated-exchange-message", body="This is the same subject")
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
        exchange = (await conn.scalars(sa.select(GRAPH_EXCHANGE.c.graph_id))).one()
    with wake_scope("generated-play-item", exchange):
        inferred = await propose(scenario, [
            topic(),
            claim_payload(citations=["generated-play-item"], about=[about()]),
        ])
        entity, claim = inferred["operations"]
        assert (entity["status"], claim["status"]) == ("admitted", "admitted")
        result = await propose(scenario, [
            {"op": "add_edge", "type": "about", "source": source,
             "target": entity["id"], "citations": [source], **BASIS}
            for source in ("generated-play-item", exchange)
        ])
        assert [entry["status"] for entry in result["operations"]] == ["admitted", "admitted"]
    async with scenario.engine.connect() as conn:
        linked = set(await conn.scalars(sa.select(EDGE.c.src_id).where(
            EDGE.c.type == "about", EDGE.c.basis == "inferred",
            EDGE.c.dst_id == entity["id"],
        )))
    assert {"generated-play-item", exchange, claim["id"]} <= linked


@pytest.mark.parametrize("mode", ["live", "replay_semantic_clock", "replay_wall_clock"])
async def test_wake_links_a_new_claim_in_rests_on_in_the_same_pass(scenario, mode):
    import json
    from datetime import timedelta

    from nora.infra.sql.engine import bind_sql_clock
    from nora.memory import WakeClaim, WakeClosed
    from nora.testing.scripted_agent import ScriptedTurn
    from tests.fixtures.dreamer_calls import _tool_results
    from tests.infra.test_pass_anchors import pointers
    from tests.infra.test_pass_leftovers import opening
    from tests.infra.test_wake_claims import GROUP
    from tests.infra.test_wake_runner import WakeModel, _stored_message, observation, runner

    replaying = mode != "live"
    claimed = NOW if replaying else await scenario.now()
    item_at = claimed - timedelta(minutes=1)
    clock_at = claimed
    if mode == "replay_semantic_clock":
        bind_sql_clock(scenario.engine, lambda: clock_at)
    await pointers(scenario)
    await _stored_message(scenario, "observed-source", "I prefer copper lanterns.", at=item_at)

    shown_after_propose: set[str] = set()
    resolved_neighbourhood: set[str] = set()

    class _ProposeThenCommit(WakeModel):
        def __init__(self):
            super().__init__([ScriptedTurn(tool_calls=[
                ("graph_propose", {"operations": [claim_payload(
                    part="trait", content="The reader prefers copper lanterns.",
                    about=[about("person-here")],
                )]}),
                ("graph_commit", {}),
            ])])

        async def stream(self, *args, **kwargs):
            nonlocal clock_at
            if self.turn == 0 and mode == "replay_semantic_clock":
                # Simulate wall time advancing under a moving semantic clock before the tool call.
                clock_at = claimed + timedelta(seconds=5)
            if self.turn == 1:
                shown_after_propose.update(pass_shown() or ())
                messages = kwargs.get("messages") or args[0]
                payload = next(b["toolResult"] for m in messages for b in m["content"]
                               if "toolResult" in b)["content"][0]
                proposed = payload["json"] if "json" in payload else json.loads(payload["text"])
                op = proposed["operations"][0]
                resolved_neighbourhood.update(
                    resolve_graph_handle(key) for _, key in op["neighbourhood"]["keys"]
                )
                self._inputs[1] = json.dumps({"operations": [opening(
                    content="Ask whether to reserve the copper lantern.",
                    owed_to=PERSON, rests_on=[op["id"]], citations=["observed-source"],
                )]})
            async for event in super().stream(*args, **kwargs):
                yield event

    model = _ProposeThenCommit()
    wake = WakeClaim(
        GROUP, (replace(observation("observed-source"), eligible_at=item_at),),
        claimed, f"wake-link-{mode}",
    )
    assert isinstance(await runner(scenario, model, replaying=replaying).run(wake), WakeClosed)

    results = []
    for raw in _tool_results(model):
        body = raw["content"][0]
        results.append(body["json"] if "json" in body else json.loads(body["text"]))
    proposed, committed = results
    assert proposed["status"] == "ok", proposed
    claim_op = proposed["operations"][0]
    assert claim_op["status"] == "admitted", claim_op
    assert claim_op["neighbourhood"]["status"] == "ok", claim_op
    assert claim_op["id"] in resolved_neighbourhood
    assert claim_op["id"] in shown_after_propose

    assert committed["status"] == "ok", committed
    commit_op = committed["operations"][0]
    assert commit_op["status"] == "admitted", commit_op
    assert commit_op["neighbourhood"]["status"] == "ok", commit_op

    async with scenario.engine.connect() as conn:
        rests = (await conn.execute(sa.select(EDGE.c.src_id, EDGE.c.dst_id).where(
            EDGE.c.type == "rests_on",
        ))).all()
        occurred = await conn.scalar(sa.select(CLAIM.c.occurred_at).where(
            CLAIM.c.id == claim_op["id"],
        ))
    assert rests == [(commit_op["id"], claim_op["id"])]
    if mode == "live":
        assert occurred is None
    else:
        assert occurred == claimed


async def test_wake_commit_resolves_shown_people_to_stored_identities(scenario):
    from tests.infra.test_pass_leftovers import opening

    await scenario.item("observed-source")
    person = f"{UNIT}:identity:{PERSON}"
    await scenario.entity(person, pointer_kind="identity", pointer_ref=PERSON)
    tools = {tool.tool_name: tool for tool in surface(scenario).bind(SCOPE, NOW, lambda: None)}
    with wake_scope("observed-source", person):
        handle = graph_handles({person})[person]
        assert handle not in (PERSON, person)
        result = await _call(tools["graph_commit"], operations=[opening(
            owner=person, owed_to=handle, citations=["observed-source"],
        )])
    assert result["status"] == "ok", result
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id == result["operations"][0]["id"],
        ))).one()
    assert (row.owner, row.owed_to, row.identities) == (PERSON, PERSON, [PERSON])


async def test_wake_commit_refuses_non_person_unshown_and_unknown_principals(scenario):
    from tests.infra.test_pass_leftovers import opening

    await scenario.item("observed-source")
    room = f"{UNIT}:room:generated"
    hidden = f"{UNIT}:identity:{PERSON}"
    stale = f"{UNIT}:identity:unknown"
    await scenario.entity(room, pointer_kind="room", pointer_ref=PERSON)
    await scenario.entity(hidden, pointer_kind="identity", pointer_ref=PERSON)
    await scenario.entity(stale, pointer_kind="identity", pointer_ref="unknown")
    tools = {tool.tool_name: tool for tool in surface(scenario).bind(SCOPE, NOW, lambda: None)}
    with wake_scope("observed-source", room, stale):
        handle = graph_handles({room})[room]
        result = await _call(tools["graph_commit"], operations=[
            opening(citations=["observed-source"], **fields)
            for fields in ({"owner": handle}, {"owed_to": hidden}, {"owed_to": stale},
                           {"owed_to": "unknown"})
        ])
    assert [(op["reason"], op["field"]) for op in result["operations"]] == [
        ("unresolved_identity", "owner"), ("unresolved_identity", "owed_to"),
        ("unresolved_identity", "owed_to"), ("unresolved_identity", "owed_to"),
    ]


async def test_wake_commit_explains_rests_on_and_refuses_an_entity_target(scenario):
    from tests.infra.test_pass_leftovers import opening

    await scenario.item("observed-source")
    await scenario.entity("entity-person", pointer_kind="identity", pointer_ref=PERSON)
    tools = {tool.tool_name: tool for tool in surface(scenario).bind(SCOPE, NOW, lambda: None)}
    with wake_scope("observed-source", "entity-person"):
        proposed = await _call(tools["graph_propose"], operations=[claim_payload()])
        claim_op = proposed["operations"][0]
        assert claim_op["status"] == "admitted", proposed
        claim_handle = next(
            handle for kind, handle in claim_op["neighbourhood"]["keys"]
            if kind == "claim" and resolve_graph_handle(handle) == claim_op["id"]
        )
        refused = await _call(tools["graph_commit"], operations=[opening(
            content="Follow up on the person.",
            rests_on=["entity-person"], citations=["observed-source"],
        ), opening(
            serves=["nora"], rests_on=[claim_handle], citations=["observed-source"],
        )])
        admitted = await _call(tools["graph_commit"], operations=[opening(
            content="Follow up on the proposed claim.",
            rests_on=[f"[{claim_handle}]"], citations=["observed-source"],
        )])
    assert refused["status"] == "refused", refused
    refusal = refused["operations"][0]
    assert (refusal["reason"], refusal["field"]) == ("illegal_endpoints", "target")
    note = refusal["note"]
    assert "rests_on" in note and "claim" in note and "citations" in note
    assert "handle" in note and "full ID" in note
    parent = refused["operations"][1]
    assert (parent["reason"], parent["field"]) == ("illegal_endpoints", "target")
    assert "serves" in parent["note"] and "parent intention" in parent["note"]
    assert admitted["status"] == "ok", admitted
    assert admitted["operations"][0]["status"] == "admitted"


async def test_unrooted_citation_names_only_the_rejected_handle(scenario):
    key = "claim:" + "abc9" * 16
    await scenario.item("observed-source")
    await scenario.claim(key)
    with wake_scope("observed-source", key):
        handle = f"[{graph_handles({key})[key]}]"
        result = await propose(scenario, [claim_payload(citations=[handle])])
    [refusal] = result["operations"]
    assert refusal["reason"] == "unrooted_citation"
    assert handle in refusal["note"] and key not in refusal["note"]
    assert "observed-source" not in refusal["note"]


async def test_a_claim_links_to_a_room_by_the_name_the_prompt_shows(scenario):
    room, sealed = f"{UNIT}:room:{'1' * 64}", f"{UNIT}:room:{'2' * 64}"
    await scenario.item("observed-source")
    await scenario.entity(room, pointer_kind="room", pointer_ref=ROOM)
    await scenario.entity(sealed, pointer_kind="room", pointer_ref=DM)
    whole_unit = replace(
        SCOPE, room=ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
    from_sealed = WakeInput((GraphStimulus(
        UNIT, "new_item", "observed-source", NOW, "messages", DM),))
    with wake_scope("observed-source"):
        assembled = await _assembler(scenario).assemble(
            "wake", from_sealed, (), whole_unit, NOW)
        assert assembled.status != "unavailable", assembled.cause
        linked, refused = [
            (await propose(scenario, [claim_payload(about=[about(room_handle(key))])]))[
                "operations"][0]
            for key in (f"signal:{ROOM}", f"signal:{DM}")
        ]
    assert linked["status"] == "admitted", linked
    assert (refused["reason"], refused["field"]) == ("illegal_endpoints", "target")
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == linked["id"], EDGE.c.type == "about",
        ))).scalars().all() == [room]

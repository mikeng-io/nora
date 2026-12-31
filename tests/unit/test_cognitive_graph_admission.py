"""Form and scope of model proposals, using generated rows."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast, get_args

import pytest

from nora.agent.lineage import section_permits
from nora.domain.graph_registration import Exposure
from nora.domain.lineage import ROW, Lineage, LiveRoom, RenderRoom, message, said, unresolved
from nora.domain.lineage import RoomFacts as ReadingRoomFacts
from nora.memory.domain.admission import (
    Admitted,
    FormRefusal,
    Refusal,
    RefusalReason,
    decide_admission,
)
from nora.memory.domain.admission_proposals import (
    AddEdge,
    Condition,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    IdentityAuthor,
    Link,
    MergeEntities,
    Occasion,
    PassContext,
    Proposal,
    ResolvedReferences,
    Retire,
    Revise,
    RoomReference,
    RowFacts,
    Scope,
    SourceReference,
)
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES

PASS = PassContext(
    "primary",
    "signal:group",
    False,
    "wake",
    "admission",
    "pass-1",
    "trace-1",
    "model-1",
    "code",
    "instruction",
    "skill",
    "config",
    "identity",
    "policy",
)
REFS = ResolvedReferences(
    {"group": RoomReference("group", "primary"), "dm": RoomReference("dm", "primary", True)},
    {"author": "person-a", "nora": "nora", "restricted": "person-b"},
)
SCOPE = Scope("primary")
ITEM = RowFacts(
    "item",
    "item",
    "observed",
    "live",
    "primary",
    origin_room="group",
    source="messages",
    author=IdentityAuthor("person-a"),
)
AGG = RowFacts(
    "aggregate",
    "aggregate",
    "computed",
    "live",
    "primary",
    source="interval",
    dependencies=("item",),
)
CLAIM = RowFacts("old-claim", "claim", "inferred", "live", "primary", part="fact")
INTENTION = RowFacts("old-intention", "intention", "committed", "open", "primary", form="achieve")
ENTITY = RowFacts("old-entity", "entity", "inferred", "admitted", "primary")
SURVIVOR = replace(ENTITY, id="survivor")
EDGE = RowFacts("old-edge", "edge", "committed", "live", "primary")
PRIMITIVES = (ITEM, AGG, CLAIM, INTENTION, ENTITY, SURVIVOR, EDGE)
NEW_CLAIM = CreateClaim(
    id="new",
    basis="inferred",
    scope=SCOPE,
    reasoning="deduced",
    confidence="high",
    citations=("item",),
    content={"text": "a fact"},
)
NEW_INTENTION = CreateIntention(
    content="Follow up on the generated commitment.",
    id="new",
    basis="committed",
    scope=SCOPE,
    owner="nora",
    owed_to="author",
    form="achieve",
    condition=Condition("act_event", {"own_delivery": True}),
)
NEW_ENTITY = CreateEntity(
    id="new",
    basis="inferred",
    scope=SCOPE,
    reasoning="deduced",
    confidence="high",
    citations=("item",),
    name="a topic",
)
NEW_EDGE = AddEdge(
    id="new", basis="committed", scope=SCOPE, type="rests_on", source=INTENTION.id, target=CLAIM.id
)
MERGE = MergeEntities(
    id="merge",
    basis="inferred",
    scope=SCOPE,
    reasoning="deduced",
    confidence="medium",
    citations=("item",),
    source=ENTITY.id,
    survivor=SURVIVOR.id,
)
ENTITY_LINK = Link(
    type="about",
    basis="inferred",
    source="claim-about-topic",
    target=NEW_ENTITY.id,
    reasoning="deduced",
    confidence="low",
)
TOPIC_CLAIM = replace(NEW_CLAIM, id=ENTITY_LINK.source, links=(ENTITY_LINK,))


def _one(
    proposal: Proposal,
    *,
    extra: tuple[RowFacts, ...] = (),
    hidden: tuple[str, ...] = (),
    context: PassContext = PASS,
    topics: tuple[Proposal, ...] = (),
) -> Admitted | Refusal:
    rows = {row.id: row for row in (*PRIMITIVES, *extra)}
    return decide_admission(
        proposal, context, rows.keys() - set(hidden), rows, REFS, topics=topics,
    )


def test_claim_cites_only_shown_observed_or_computed_evidence() -> None:
    for row in (ITEM, AGG):
        accepted = _one(replace(NEW_CLAIM, citations=(row.id,)))
        assert isinstance(accepted, Admitted)
        assert tuple((link.type, link.target) for link in accepted.links) == (("cites", row.id),)
    assert _one(NEW_CLAIM, hidden=(ITEM.id,)) == Refusal("citation_not_shown", "citations")
    for row in (ENTITY, CLAIM, INTENTION):
        assert _one(replace(NEW_CLAIM, citations=(row.id,))) == Refusal(
            "unrooted_citation", "citations", row.id,
        )


def test_citation_chain_checks_each_reachable_dependency() -> None:
    proposal = replace(NEW_CLAIM, citations=(AGG.id,))
    assert isinstance(_one(proposal, hidden=(ITEM.id,)), Admitted)
    assert _one(proposal, extra=(replace(AGG, dependencies=(CLAIM.id,)),)) == Refusal(
        "unrooted_citation", "citations", AGG.id,
    )


def test_about_and_draws_on_supply_no_evidence() -> None:
    links = (
        Link(type="about", basis="computed", source="new", target=ENTITY.id),
        Link(
            type="draws_on",
            basis="inferred",
            source="new",
            target=CLAIM.id,
            reasoning="deduced",
            confidence="high",
        ),
    )
    assert _one(replace(NEW_CLAIM, citations=(), links=links)) == Refusal(
        "missing_evidence",
        "citations",
    )
    result = _one(replace(NEW_CLAIM, links=links[1:]))
    assert isinstance(result, Admitted)
    assert {link.type for link in result.links} == {"draws_on", "cites"}


def test_inferred_rows_require_representable_reasoning_and_confidence() -> None:
    assert isinstance(_one(NEW_CLAIM), Admitted)
    for value in (None, "unrecognized"):
        assert _one(replace(NEW_CLAIM, reasoning=value)) == Refusal(
            "invalid_reasoning",
            "reasoning",
        )
        assert _one(replace(NEW_CLAIM, confidence=value)) == Refusal(
            "invalid_confidence",
            "confidence",
        )


@pytest.mark.parametrize("room", [PASS.room, None])
def test_told_requires_a_person_authored_message_edit_or_reaction(room: str | None) -> None:
    context = replace(PASS, room=room)
    proposal = replace(NEW_CLAIM, reasoning="told")
    for source in ("messages", "message_edit", "message_reaction"):
        assert isinstance(_one(proposal, extra=(replace(ITEM, source=source),),
                               context=context), Admitted)
    for author in ("nora", None):
        assert _one(proposal, extra=(replace(ITEM, author=author),), context=context) == Refusal(
            "told_without_identity",
            "citations",
        )
    page = replace(ITEM, source="fetched_pages")
    assert _one(proposal, extra=(page,), context=context) == Refusal(
        "told_without_identity",
        "citations",
    )


def test_edges_require_declared_types_endpoints_and_bases() -> None:
    assert isinstance(_one(NEW_EDGE), Admitted)
    assert _one(replace(NEW_EDGE, type="imagines")) == Refusal("unknown_edge_type", "type")
    assert _one(replace(NEW_EDGE, target=INTENTION.id)) == Refusal("illegal_endpoints", "target")
    assert _one(replace(NEW_EDGE, basis="inferred", reasoning="deduced", confidence="high")) == (
        Refusal("illegal_basis", "basis")
    )


@pytest.mark.parametrize(
    ("base", "replacement", "terminal"),
    [
        (CLAIM, NEW_CLAIM, "retired"),
        (INTENTION, NEW_INTENTION, "ended"),
        (EDGE, NEW_EDGE, "retired"),
    ],
)
def test_revision_obeys_the_kind_lifecycle(base, replacement, terminal) -> None:
    proposal = Revise(base=base.id, replacement=replacement)
    assert isinstance(_one(proposal), Admitted)
    assert _one(proposal, extra=(replace(base, state=terminal),)) == Refusal(
        "illegal_transition",
        "base",
    )


def test_a_lesson_cannot_be_revised_into_a_fact() -> None:
    lesson = replace(CLAIM, part="lesson")
    proposal = Revise(base=lesson.id, replacement=NEW_CLAIM)
    assert _one(proposal, extra=(lesson,)) == Refusal("illegal_transition", "part")


def test_intention_endings_follow_its_form() -> None:
    retire = Retire(id="end", base=INTENTION.id, basis="committed", scope=SCOPE, ending="achieved")
    accepted = _one(retire)
    assert isinstance(accepted, Admitted) and accepted.row.state == "ended"
    assert _one(replace(retire, ending="ceased")) == Refusal("illegal_transition", "ending")
    maintain = replace(INTENTION, form="maintain")
    assert isinstance(_one(replace(retire, ending="ceased"), extra=(maintain,)), Admitted)
    assert _one(retire, extra=(maintain,)) == Refusal("illegal_transition", "ending")


def test_trigger_move_requires_a_citation_but_unchanged_trigger_does_not() -> None:
    base = replace(INTENTION, trigger={"at": 1}, delivery_mode="choose_moment")
    changed = replace(NEW_INTENTION, trigger={"at": 2}, delivery_mode="choose_moment")
    proposal = Revise(base=base.id, replacement=changed)
    assert _one(proposal, extra=(base,)) == Refusal("trigger_without_evidence", "citations")
    with_evidence = replace(proposal, replacement=replace(changed, citations=(ITEM.id,)))
    decision = _one(with_evidence, extra=(base,))
    assert isinstance(decision, Admitted)
    assert tuple((link.type, link.basis) for link in decision.links) == (("cites", "committed"),)
    unchanged = replace(proposal, replacement=replace(changed, trigger=base.trigger))
    assert isinstance(_one(unchanged, extra=(base,)), Admitted)


@pytest.mark.parametrize(
    "occasion", ["called", "proactive", "wake", "review"]
)
def test_pass_occasion_limits_proposed_bases(occasion: Occasion) -> None:
    claim = _one(NEW_CLAIM, context=replace(PASS, occasion=occasion))
    intention = _one(replace(NEW_INTENTION, id="intend"), context=replace(PASS, occasion=occasion))
    if occasion == "wake":
        assert isinstance(claim, Admitted)
    elif occasion == "review":
        assert claim == Refusal("occasion_part", "part")
    else:
        assert claim == Refusal("occasion_basis", "basis")
    if occasion == "review":
        assert intention == Refusal("occasion_basis", "basis")
    else:
        assert isinstance(intention, Admitted)


def test_unit_is_the_pass_unit() -> None:
    accept = _one(NEW_CLAIM)
    assert isinstance(accept, Admitted) and accept.row.unit == PASS.unit
    assert _one(replace(NEW_CLAIM, scope=Scope("affiliate"))) == Refusal("wrong_unit", "unit")


def test_scope_narrows_exposure_and_retains_lineage() -> None:
    lineage = Lineage.of({ROW: (message(PASS.room),)})
    input_row = replace(ITEM, exposure="internal", lineage=lineage, origin_room=PASS.room)
    narrowed = replace(SCOPE, exposure="operator")
    decision = _one(replace(NEW_CLAIM, scope=narrowed), extra=(input_row,))
    assert isinstance(decision, Admitted)
    assert (decision.row.exposure, decision.row.lineage) == ("operator", lineage)
    wide_exposure = replace(narrowed, exposure="external")
    assert _one(replace(NEW_CLAIM, scope=wide_exposure), extra=(input_row,)) == Refusal(
        "scope_widening",
        "exposure",
    )


@pytest.mark.parametrize("is_dm", [False, True])
@pytest.mark.parametrize("source", ["external", "location", "internal", "operator"])
@pytest.mark.parametrize("pointer", ["identity", "room", "unit", "nora", "source"])
def test_a_claim_about_a_pointer_takes_its_exposure_from_its_evidence(
    pointer: str, source: Exposure, is_dm: bool,
) -> None:
    subject = RowFacts("subject", "entity", "computed", "admitted", "primary",
                       pointer_kind=pointer, exposure="internal")
    item = replace(ITEM, exposure=source, origin_room="dm" if is_dm else "group", room_is_dm=is_dm)
    about = Link(type="about", basis="inferred", source=NEW_CLAIM.id, target=subject.id,
                 reasoning="deduced", confidence="high")
    claim = replace(NEW_CLAIM, scope=replace(SCOPE, exposure=None), links=(about,))
    decision = _one(claim, extra=(subject, item), context=replace(PASS, room=None))
    assert isinstance(decision, Admitted)
    row = decision.row
    assert (row.exposure, row.origin_room, row.room_is_dm) == (source, item.origin_room, is_dm)


@pytest.mark.parametrize("premise", ["external", "internal"])
def test_a_claim_keeps_the_exposure_of_the_claim_it_draws_on(premise: Exposure) -> None:
    link = Link(type="draws_on", basis="inferred", source=NEW_CLAIM.id, target=CLAIM.id,
                reasoning="deduced", confidence="high")
    claim = replace(NEW_CLAIM, scope=replace(SCOPE, exposure=None), links=(link,))
    decision = _one(claim, extra=(replace(CLAIM, exposure=premise),))
    assert isinstance(decision, Admitted) and decision.row.exposure == premise


def test_a_row_with_only_pointers_to_go_on_stays_internal() -> None:
    subject, other = (
        RowFacts(ref, "entity", "computed", "admitted", "primary",
                 pointer_kind="identity", exposure="internal")
        for ref in ("subject", "other")
    )
    open_scope = replace(SCOPE, exposure=None)
    edge = AddEdge(id="new", basis="inferred", scope=open_scope, reasoning="deduced",
                   confidence="high", type="cites", source=subject.id, target=other.id)
    about = Link(type="about", basis="inferred", source=NEW_INTENTION.id, target=subject.id,
                 reasoning="deduced", confidence="high")
    intention = replace(NEW_INTENTION, scope=open_scope, links=(about,))
    for proposal in (edge, intention):
        decision = _one(proposal, extra=(subject, other))
        assert isinstance(decision, Admitted), decision
        assert decision.row.exposure == "internal"


@pytest.mark.parametrize(("source", "target", "admitted"), [
    ({}, {}, True),
    ({"exposure": "internal"}, {"exposure": "internal"}, True),
    ({}, {"exposure": "location"}, False),
    ({}, {"exposure": "internal"}, False),
    ({"origin_room": "group"}, {"origin_room": "dm", "room_is_dm": True}, False),
    ({"origin_room": "dm", "room_is_dm": True}, {"origin_room": "dm", "room_is_dm": True}, True),
])
def test_a_later_premise_cannot_be_stricter_than_the_claim_it_supports(
    source: dict[str, object], target: dict[str, object], admitted: bool,
) -> None:
    edge = AddEdge(id="new", basis="inferred", scope=replace(SCOPE, exposure=None),
                   reasoning="deduced", confidence="high",
                   type="draws_on", source="conclusion", target="premise")
    decision = _one(edge, extra=(
        replace(CLAIM, id="conclusion", **source), replace(CLAIM, id="premise", **target),
    ), context=replace(PASS, room=None))
    if admitted:
        assert isinstance(decision, Admitted), decision
    else:
        assert decision == Refusal("scope_widening", "source")


@pytest.mark.parametrize(("held", "cited"), [(message, "messages"), (said, "platform_observation")])
def test_whether_a_source_is_known_to_be_words_refuses_no_citation_of_its_room(held, cited) -> None:
    older = replace(CLAIM, id="conclusion", origin_room="group",
                    lineage=Lineage.of({ROW: [held("group")]}))
    edge = AddEdge(id="new", basis="inferred", scope=replace(SCOPE, exposure=None),
                   reasoning="deduced", confidence="high",
                   type="cites", source="conclusion", target="item")
    decision = _one(edge, extra=(older, replace(ITEM, source=cited)),
                    context=replace(PASS, room=None))
    assert isinstance(decision, Admitted), decision


def test_dm_citation_marks_origin_and_refuses_affiliate_unit() -> None:
    item = replace(ITEM, origin_room="dm", room_is_dm=True)
    decision = _one(NEW_CLAIM, extra=(item,))
    assert isinstance(decision, Admitted)
    assert (decision.row.origin_room, decision.row.room_is_dm) == ("dm", True)
    assert _one(
        replace(NEW_CLAIM, scope=Scope("affiliate")),
        extra=(item,),
        context=replace(PASS, unit="affiliate"),
    ) == Refusal("wrong_unit", "citations")


@pytest.mark.parametrize(
    ("origins", "context_room", "revision", "expected"),
    [
        (("group",), None, False, "group"),
        (("group", None), None, False, "group"),
        (("group", "other"), None, False, None),
        ((None,), None, False, None),
        (("group", "dm"), None, False, "dm"),
        (("other",), "signal:group", False, "signal:group"),
        (("other",), None, True, None),
        ((None,), None, True, "group"),
        (("group", "other"), None, True, None),
    ],
)
def test_origin_room_follows_the_evidence(origins, context_room, revision, expected) -> None:
    evidence = tuple(
        replace(ITEM, id=f"source-{index}", origin_room=origin, room_is_dm=origin == "dm")
        for index, origin in enumerate(origins)
    )
    room_topic = replace(
        ENTITY, basis="computed", pointer_kind="room", pointer_ref="topic-room",
        origin_room="topic-room", room_is_dm=True,
    )
    data = replace(NEW_CLAIM, citations=tuple(row.id for row in evidence), links=(
        replace(ENTITY_LINK, source=NEW_CLAIM.id, target=room_topic.id),
    ))
    proposal = Revise(base=CLAIM.id, replacement=data) if revision else data
    decision = _one(
        proposal, extra=(*evidence, room_topic, replace(CLAIM, origin_room="group")),
        context=replace(PASS, room=context_room),
    )
    assert isinstance(decision, Admitted)
    assert (decision.row.origin_room, decision.row.room_is_dm) == (expected, expected == "dm")


def test_revision_keeps_the_rooms_of_its_roomless_base() -> None:
    base = replace(CLAIM, lineage=Lineage.of({ROW: (message("group"), message("other"))}))
    decision = _one(
        Revise(base=base.id, replacement=NEW_CLAIM),
        extra=(base, replace(ITEM, origin_room="other")),
        context=replace(PASS, room=None),
    )
    assert isinstance(decision, Admitted)
    assert decision.row.origin_room is None


@pytest.mark.parametrize("is_dm", [False, True])
def test_a_written_intention_and_topic_keep_the_pass_room(is_dm: bool) -> None:
    place = "dm" if is_dm else "small"
    context = replace(PASS, room=f"signal:{place}", room_is_dm=is_dm)
    decision = _one(replace(NEW_INTENTION, citations=(ITEM.id,)), context=context)
    assert isinstance(decision, Admitted)
    claim = _one(TOPIC_CLAIM, context=context, topics=(NEW_ENTITY,))
    assert isinstance(claim, Admitted)
    [topic] = claim.topics
    large = ReadingRoomFacts("signal", frozenset({"group"}), PASS.unit,
                             frozenset({"person-a", "person-b"}))
    small = ReadingRoomFacts("signal", frozenset({place}), PASS.unit, frozenset({"person-a"}))
    for row in (decision.row, topic.row):
        assert row.origin_room == context.room
        for room, allowed in ((small, True), (large, False)):
            live = LiveRoom(room.persons or frozenset())
            target = RenderRoom(room, rooms=(large, small), live=live)
            passes = section_permits(row.lineage.section(ROW), target, origin=row.origin_room)
            assert passes == allowed


def test_a_roomless_exchange_cannot_give_its_claim_a_room() -> None:
    exchange = replace(AGG, table="graph_exchange")
    decision = _one(
        replace(NEW_CLAIM, citations=(exchange.id,)),
        extra=(exchange,), context=replace(PASS, room=None),
    )
    assert isinstance(decision, Admitted)
    assert decision.row.origin_room is None
    assert decision.row.lineage.section(ROW) == (unresolved(None),)


_ROOMLESS_ITEMS = {
    "activity_event",
    "messages", "message_edit", "message_reaction", "message_delete", "fetched_pages",
    "social_item", "social_item_count", "social_item_state", "social_poll",
    "platform_observation", "media_item", "nora_act", "nora_act_outcome",
    "nora_pass_output", "computer_events", "tool_call_log", "watch_result",
    "presence_event", "forget_request", "dispute",
}
#: A stop carries the limits of the intention it ended, so with none it has none.
_LIMITS_CARRIED = {"intention_stop"}
_ROOMLESS_AGGREGATES = {
    "activity_session", "rollup_coplay",
    "presence_stays", "presence_trips", "presence_derived_places", "presence_occupancy",
    "presence_place_rhythm", "presence_corridors", "rollup_colocation", "rollup_outing",
    "rollup_response", "rollup_tie", "rollup_daybook", "presence_places",
    "platform_object_state", "graph_exchange", "graph_deed",
}


def test_every_source_without_a_room_has_a_known_answer() -> None:
    assert set(ITEM_SOURCES) == _ROOMLESS_ITEMS | _LIMITS_CARRIED
    assert set(AGGREGATE_FAMILIES) == _ROOMLESS_AGGREGATES | {
        "claim_support", "lesson_tally", "intention_verdict",
    }

    for table in sorted(ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()):
        source = (
            replace(ITEM, origin_room=None, source=table, table=table)
            if table in ITEM_SOURCES
            else replace(AGG, source=AGGREGATE_FAMILIES[table], table=table)
        )
        proposal = replace(NEW_CLAIM, citations=(source.id,))
        result = _one(proposal, extra=(source,), context=replace(PASS, room=None))
        if table == "graph_deed":  # it grounds only a claim about Nora's own acts
            assert result == Refusal("echo", "citations", source.id)
            continue
        assert isinstance(result, Admitted), (table, result)
        entries = (unresolved(None),) if table in _ROOMLESS_ITEMS | _ROOMLESS_AGGREGATES else ()
        assert result.row.lineage.section(ROW) == entries, table

    watch = replace(ITEM, origin_room=None, source="watch_result", table="watch_result")
    in_room = _one(NEW_CLAIM, extra=(watch,))
    assert isinstance(in_room, Admitted)
    room = ReadingRoomFacts("signal", frozenset({"group"}), PASS.unit, frozenset({"person-a"}))
    assert in_room.row.origin_room == PASS.room
    assert section_permits(
        in_room.row.lineage.section(ROW), RenderRoom(room), origin=PASS.room,
    )


@pytest.mark.parametrize(
    "case", ["no-source", "pointer", "unlimited-base", "serves", "rests-on", "draws-on", "edge"],
)
def test_a_unit_pass_row_names_its_source(case: str) -> None:
    context = replace(PASS, room=None)
    pointer = replace(
        ENTITY, basis="computed", pointer_kind="room", pointer_ref="dm",
        origin_room="dm", room_is_dm=True,
    )
    if case in ("no-source", "pointer", "unlimited-base"):
        missing = Refusal("missing_evidence", "citations")
        citations = (pointer.id,) if case == "pointer" else ()
        extra = (pointer,) if citations else ()
        for proposal, base in (
            (NEW_CLAIM, CLAIM), (NEW_ENTITY, ENTITY), (NEW_INTENTION, INTENTION),
        ):
            row = replace(proposal, citations=citations)
            change = Revise(base=base.id, replacement=row) if case == "unlimited-base" else row
            assert _one(change, context=context, extra=extra) == missing, proposal.kind
        if case == "pointer":
            about = replace(NEW_CLAIM, citations=(), links=(
                replace(ENTITY_LINK, source=NEW_CLAIM.id, target=pointer.id),
            ))
            assert _one(about, context=context, extra=extra) == missing
        if case == "no-source":
            told = replace(NEW_CLAIM, citations=(), reasoning="told")
            assert _one(told, context=context) == missing
        if case == "unlimited-base":
            prior = replace(INTENTION, trigger={"kind": "time"}, delivery_mode="choose_moment")
            changed = Revise(base=prior.id, replacement=NEW_INTENTION)
            assert _one(changed, context=context, extra=(prior,)) == missing
        return

    if case == "edge":
        assert isinstance(_one(NEW_EDGE, context=context), Admitted)
        return

    limited = Lineage.of({ROW: (message("hall"),)})
    if case == "serves":
        source = replace(INTENTION, origin_room="hall", lineage=limited)
        proposal = replace(NEW_INTENTION, links=(
            Link(type="serves", source=NEW_INTENTION.id, target=source.id, basis="committed"),
        ))
    elif case == "rests-on":
        source = replace(CLAIM, origin_room="hall", lineage=limited)
        proposal = replace(NEW_INTENTION, links=(
            Link(type="rests_on", source=NEW_INTENTION.id, target=source.id, basis="committed"),
        ))
    else:
        source = replace(CLAIM, origin_room="hall", lineage=limited)
        proposal = replace(NEW_CLAIM, citations=(), links=(
            replace(ENTITY_LINK, type="draws_on", source=NEW_CLAIM.id, target=source.id),
        ))

    decision = _one(proposal, context=context, extra=(source, pointer))
    assert isinstance(decision, Admitted)
    assert (decision.row.origin_room, decision.row.lineage) == ("hall", limited)


@pytest.mark.parametrize("kind", ["claim", "entity", "intention"])
def test_a_unit_revision_can_use_its_limited_base(kind: str) -> None:
    base, proposal = {
        "claim": (CLAIM, NEW_CLAIM), "entity": (ENTITY, NEW_ENTITY),
        "intention": (INTENTION, NEW_INTENTION),
    }[kind]
    base = replace(base, origin_room="group", lineage=Lineage.of({ROW: (message("group"),)}))
    decision = _one(
        Revise(base=base.id, replacement=replace(proposal, citations=())),
        context=replace(PASS, room=None), extra=(base,),
    )
    assert isinstance(decision, Admitted)
    assert (decision.row.origin_room, decision.row.lineage) == (base.origin_room, base.lineage)


def test_named_origin_must_resolve_and_unknown_person_stays_unresolved() -> None:
    scope = replace(SCOPE, origin_room="dm", identities=("author", "unknown"))
    decision = _one(replace(NEW_CLAIM, scope=scope))
    assert isinstance(decision, Admitted)
    assert (decision.row.origin_room, decision.row.identities) == ("dm", ("person-a", None))
    assert _one(replace(NEW_CLAIM, scope=replace(scope, origin_room="typo"))) == Refusal(
        "unresolved_room",
        "origin_room",
    )


@pytest.mark.parametrize("pointer", ["identity", "room", "unit", "nora", "source"])
def test_model_cannot_create_revise_merge_or_retire_pointer_entities(pointer: str) -> None:
    pointer_row = replace(ENTITY, pointer_kind=pointer, basis="computed")
    create = replace(NEW_ENTITY, pointer_kind=pointer, pointer_ref="identity")
    retire = Retire(
        id="retire",
        basis="inferred",
        scope=SCOPE,
        reasoning="deduced",
        confidence="high",
        base=ENTITY.id,
    )
    assert _one(create) == Refusal("pointer_entity", "pointer_kind")
    assert _one(Revise(base=ENTITY.id, replacement=NEW_ENTITY), extra=(pointer_row,)) == Refusal(
        "pointer_entity",
        "base",
    )
    assert _one(retire, extra=(pointer_row,)) == Refusal("pointer_entity", "base")
    assert _one(MERGE, extra=(pointer_row,)) == Refusal("pointer_entity", "source")


def test_inferred_entity_requires_an_admitted_evidenced_edge_in_its_proposal() -> None:
    assert _one(NEW_ENTITY) == Refusal("orphan_entity", "links")
    refused = _one(replace(TOPIC_CLAIM, citations=()), topics=(NEW_ENTITY,))
    assert refused == Refusal("missing_evidence", "citations")
    bad_link = replace(ENTITY_LINK, source=NEW_ENTITY.id, target=CLAIM.id)
    assert _one(replace(NEW_ENTITY, links=(bad_link,))) == Refusal("illegal_endpoints", "target")
    claim = _one(TOPIC_CLAIM, topics=(NEW_ENTITY,))
    assert isinstance(claim, Admitted) and claim.links[0] == ENTITY_LINK
    assert len(claim.topics) == 1 and isinstance(claim.topics[0], Admitted)


def test_merge_is_an_evidenced_relation() -> None:
    merge = _one(MERGE)
    assert isinstance(merge, Admitted)
    assert tuple((link.type, link.source, link.target, link.basis) for link in merge.links) == (
        ("merged_into", ENTITY.id, SURVIVOR.id, "inferred"),
        ("cites", ENTITY.id, ITEM.id, "inferred"),
    )
    assert _one(replace(MERGE, citations=())) == Refusal("invalid_merge", "citations")
    assert _one(replace(MERGE, survivor=ENTITY.id)) == Refusal("invalid_merge", "survivor")
    for state in ("merged", "retired"):
        assert _one(MERGE, extra=(replace(SURVIVOR, state=state),)) == Refusal(
            "invalid_merge",
            "survivor",
        )
    assert _one(MERGE, extra=(replace(SURVIVOR, unit="affiliate"),)) == Refusal(
        "wrong_unit",
        "survivor",
    )


def test_refusal_literal_covers_all_reachable_form_and_write_reasons() -> None:
    nora = replace(ENTITY, basis="computed", pointer_kind="nora", pointer_ref="nora")
    correction = replace(ITEM, aimed_at_nora=True, author_member=True)
    lesson = replace(
        NEW_CLAIM, part="lesson", content="Check the plan before committing.",
        links=(replace(ENTITY_LINK, source=NEW_CLAIM.id, target=nora.id),),
    )
    now = datetime(2026, 11, 1, tzinfo=UTC)
    guess = replace(CLAIM, part="guess", asserted_at=now, window_end=now + timedelta(hours=1))
    grade = replace(
        NEW_CLAIM, part="grade", grade="confirmed",
        links=(replace(ENTITY_LINK, source=NEW_CLAIM.id, type="grades", target=guess.id),),
    )
    review = replace(PASS, occasion="review")
    grade_cases = {"context": review, "extra": (guess, replace(ITEM, evidence_at=now))}
    nora_evidence = replace(ITEM, evidence_at=now, author="nora")
    cases = (
        (Revise(base=CLAIM.id, replacement=NEW_CLAIM), {"extra": (replace(CLAIM, part="grade"),)}),
        (replace(grade, links=()), grade_cases),
        (replace(grade, grade="holds"), grade_cases),
        (grade, {"context": review, "extra": (guess,)}),
        (grade, {"context": review, "extra": (guess, nora_evidence)}),
        (replace(lesson, links=()), {}),
        (lesson, {"extra": (nora,)}),
        (lesson, {"extra": (nora, replace(ITEM, author="nora"))}),
        (replace(lesson, content="Short"), {"extra": (nora, correction)}),
        (replace(lesson, content="Long " * 90), {"extra": (nora, correction)}),
        (replace(lesson, part="skill", links=()), {}),
        (replace(lesson, part="skill"), {"extra": (nora,)}),
        (cast(Proposal, object()), {}),
        (replace(NEW_EDGE, type="invalid"), {}),
        (replace(NEW_EDGE, target=INTENTION.id), {}),
        (replace(NEW_EDGE, basis="invalid"), {}),
        (Revise(base="invalid", replacement=NEW_CLAIM), {}),
        (NEW_CLAIM, {"hidden": (ITEM.id,)}),
        (replace(NEW_CLAIM, citations=(CLAIM.id,)), {}),
        (replace(NEW_CLAIM, citations=()), {}),
        (replace(NEW_CLAIM, reasoning=None), {}),
        (replace(NEW_CLAIM, confidence=None), {}),
        (replace(NEW_CLAIM, reasoning="told"), {"extra": (replace(ITEM, author=None),)}),
        (replace(NEW_CLAIM, scope=Scope("affiliate")), {}),
        (NEW_CLAIM, {"extra": (replace(ITEM, exposure="internal"),)}),
        (replace(NEW_CLAIM, scope=Scope("primary", "invalid")), {}),
        (replace(NEW_INTENTION, owner="invalid"), {}),
        (replace(NEW_ENTITY, pointer_kind="identity"), {}),
        (NEW_ENTITY, {}),
        (replace(MERGE, citations=()), {}),
        (
            Revise(
                base=INTENTION.id,
                replacement=replace(
                    NEW_INTENTION, delivery_mode="choose_moment", trigger={"at": 2}
                ),
            ),
            {},
        ),
        (
            Revise(
                base=INTENTION.id,
                replacement=replace(
                    NEW_INTENTION, delivery_mode="choose_moment", trigger={"at": 2},
                    citations=(ITEM.id,),
                ),
            ),
            {"extra": (replace(INTENTION, date_moves=3),)},
        ),
        (NEW_CLAIM, {"context": replace(PASS, occasion="called")}),
        (replace(NEW_CLAIM, id=""), {}),
        (replace(NEW_ENTITY, source_ref=SourceReference("page", "https://example.invalid")), {}),
        (
            replace(NEW_EDGE, type="watches", target=ENTITY.id),
            {"extra": (replace(INTENTION, form="maintain"),)},
        ),
    )
    decisions = [_one(proposal, **kwargs) for proposal, kwargs in cases]
    assert all(isinstance(result, Refusal) and result.field for result in decisions)
    observed = {result.reason for result in decisions if isinstance(result, Refusal)}
    assert observed == set(get_args(FormRefusal))
    # The remaining outcomes depend on the write path, exercised in infra.
    assert set(get_args(RefusalReason)) == observed | {
        "same_matter", "stale_base",
        "credential",
        "doctrine",
        "content",
        "unsafe_page_reference",
        "duplicate_delivery",
        "already_delivered",
        "uncertain_prior",
        "unresolved_match",
        "unrecorded_match",
        "not_open",
        "closing_evidence_not_met",
        "untyped_condition",
        "not_this_delivery",
        "passive_commit_only", "asked_aloud",
        "citation_outside_pass",
        "not_a_commit",
        "room_busy",
        "echoes_doctrine",
        "echoes_lesson",
        "cap",
        "relearn",
        "loosens_law",
        "check_unavailable",
        "occasion_part",
        "no_answer_due",
        "not_written_here",
        "already_graded",
        "not_nameable",
        "already_sighted",
        "not_deed_evidence",
        "deed_not_achieved",
        "tool_not_called",
        "thin_evidence",
        "unbacked_address",
        "unknown_tool",
        "shadows_authored_skill",
        "skill_exists", "series_over", "names_another_chat",
        "not_a_speaker", "private_words", "not_asked_here", "no_weekday", "no_day",
    }

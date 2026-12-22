"""Exercise model admission through the registered graph in Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import NAMESPACE_DNS, uuid5

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.egress import LeakGuard
from nora.config_reload import LivePolicy
from nora.doctrine.loader import Doctrine
from nora.domain import graph_registration
from nora.domain.models import PersonRef
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    INTENTION,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.schema import (
    FETCHED_PAGES,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PRESENCE_DERIVED_PLACES,
    ROLLUP_BUILD,
    SOCIAL_ITEM,
)
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.admission_store import SqlAdmissionStore
from nora.memory.adapters.graph_store import SqlCognitiveGraph
from nora.memory.app.admission import AdmissionService, Stored, Unavailable
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import (
    AddEdge,
    Condition,
    CreateClaim,
    CreateEntity,
    CreateIntention,
    Link,
    MergeEntities,
    PassContext,
    Retire,
    Revise,
    Scope,
)
from nora.memory.domain.graph import StaleBaseError
from nora.memory.wire import admission
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.infra.test_retrieval_scope import scenario as scenario

PASS = PassContext(
    "u",
    "room-1",
    False,
    "wake",
    "admission",
    "pass-1",
    "trace-1",
    "model-1",
    "code-1",
    "instruction-1",
    "skill-1",
    "config-1",
    "identity-1",
    "policy-1",
)
DOCTRINE = "A synthetic instruction for the fixture that must stay inside the doctrine."
PERSON = PersonRef("fixture-person", "Fixture Person")
ACCOUNT = str(uuid5(NAMESPACE_DNS, "admission.sender.fixture"))
SELF_ACCOUNT = str(uuid5(NAMESPACE_DNS, "admission.self.fixture"))
CLAIM_PROPOSAL = CreateClaim(
    id="claim-1",
    basis="inferred",
    reasoning="deduced",
    confidence="high",
    scope=Scope("u"),
    citations=("item-1",),
    content={"text": "The fixture records an event."},
)
TOPIC = CreateEntity(
    id="topic", basis="inferred", scope=Scope("u"), reasoning="deduced",
    confidence="high", name="Generated topic",
)


def _about(source: str, target: str) -> Link:
    return Link(
        type="about", basis="inferred", source=source, target=target,
        reasoning="deduced", confidence="high",
    )


def _authority() -> tuple[Persons, Policy, LeakGuard]:
    persons = Persons({PERSON.person_id: PERSON}, {("signal", ACCOUNT): PERSON.person_id})
    policy = Policy(
        (
            Conversation("signal", frozenset({"room-1"}), None, primary_id="room-1", unit="u"),
            Conversation(
                "signal",
                frozenset({ACCOUNT}),
                frozenset({PERSON.person_id}),
                primary_id=ACCOUNT,
                unit="u",
            ),
            Conversation(
                "signal", frozenset({"room-2"}), None, primary_id="room-2", unit="affiliate"
            ),
        )
    )
    guard = LeakGuard(Doctrine((), DOCTRINE, DOCTRINE, "fixture-sha", "", 0), "fixture-canary")
    return persons, policy, guard


def _service(engine: AsyncEngine, *, content_checks: bool = False) -> AdmissionService:
    persons, policy, guard = _authority()
    return admission(
        engine,
        persons,
        policy,
        guard,
        content_checks=content_checks,
        room_slots=FakeRoomSlots({("u", "signal:room-1"): "signal:room-1"}),
        nora_accounts=(("signal", SELF_ACCOUNT),),
    )


def _fault_service(engine: AsyncEngine, writer: SqlCognitiveGraph) -> AdmissionService:
    persons, policy, guard = _authority()
    identity = AdmissionIdentity(persons, policy)
    store = SqlAdmissionStore(SqlAdmissionRows(engine, identity), writer, engine)
    return AdmissionService(
        store, identity, guard, content_checks=False, room_slots=FakeRoomSlots({}),
    )


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id="item-1", unit="u", kind="item"))
        await conn.execute(
            sa.insert(MESSAGES).values(
                graph_id="item-1",
                unit="u",
                platform="signal",
                conversation_id="room-1",
                origin_room="room-1",
                conversation_type="group",
                sender_id=ACCOUNT,
                ts=1000,
                person_id=PERSON.person_id,
                identities=[PERSON.person_id],
            )
        )
    try:
        yield engine
    finally:
        await engine.dispose()


async def _rows(engine: AsyncEngine, table: sa.Table) -> dict[str, sa.RowMapping]:
    async with engine.connect() as conn:
        return {row["id"]: row for row in (await conn.execute(sa.select(table))).mappings()}


@pytest.mark.parametrize(
    ("destination", "citation", "refusal"),
    [
        (None, "item-1", Refusal("unresolved_room", "origin_room")),
        ("missing", "item-1", Refusal("unresolved_room", "origin_room")),
        ("room-2", "item-1", Refusal("wrong_unit", "origin_room")),
        ("room-denied", "item-1", Refusal("scope_widening", "origin_room")),
        ("room-open", "item-1", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "dm-source", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "social-source", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "place-source", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "room-page", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "empty-section", Refusal("scope_widening", "origin_room")),
        ("room-allowed", "item-1", None),
        (ACCOUNT, "dm-source", None),
    ],
)
async def test_a_delivery_without_an_admitted_room_is_refused(
    engine, destination, citation, refusal,
) -> None:
    from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry
    from nora.persons import Life360Membership

    persons, policy, guard = _authority()
    people = frozenset({PERSON.person_id})
    other = PersonRef("fixture-second-person", "Fixture Second Person")
    persons = replace(
        persons, by_person={**persons.by_person, other.person_id: other},
        life360=(Life360Membership(PERSON.person_id, "fixture-member", "fixture-circle"),),
        _social_off=people if citation == "social-source" else frozenset(),
    )
    existing = tuple(replace(room, persons=people) if room.primary_id == "room-1" else room
                     for room in policy.rooms())
    rooms = tuple(Conversation("signal", frozenset({key}), members, primary_id=key, unit=PASS.unit)
                  for key, members in (("room-allowed", people), ("room-also-allowed", people),
                                       ("room-open", None),
                                       ("room-denied", people | {other.person_id})))
    service = admission(
        engine, persons, Policy((*existing, *rooms)), guard,
        content_checks=destination != ACCOUNT, room_slots=FakeRoomSlots({}),
    )
    at = datetime(2026, 11, 1, tzinfo=UTC)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values([
            {"id": key, "unit": PASS.unit, "kind": "item"}
            for key in ("dm-source", "social-source", "place-source", "room-page", "empty-section")
        ]))
        for key, lineage in (("room-page", {}), ("empty-section", {ROW: []})):
            await conn.execute(sa.insert(FETCHED_PAGES).values(
                graph_id=key, unit=PASS.unit, origin_room="room-1", lineage=lineage,
                conversation_id="room-1", url=f"https://example.test/{key}", blob_key="fixture",
                fetched_at=at, expires_at=at,
            ))
        await conn.execute(sa.insert(MESSAGES).values(
            graph_id="dm-source", unit=PASS.unit, platform="signal", conversation_id=ACCOUNT,
            conversation_type="dm", origin_room=ACCOUNT, sender_id=ACCOUNT, ts=2000,
            identities=[PERSON.person_id],
        ))
        place_lineage = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON.person_id),)})
        for key, lineage in (
            ("social-source", {}),
            ("place-source", place_lineage.to_json()),
        ):
            # The second source is a post with location lineage already recorded.
            await conn.execute(sa.insert(SOCIAL_ITEM).values(
                graph_id=key, unit=PASS.unit, network="instagram", item_id=key,
                account="fixture-social", source_kind="post", person=PERSON.person_id,
                identities=[PERSON.person_id], origin="poll", taken_at=at, seen_at=at,
                occurred_at=at, asserted_at=at, lineage=lineage,
            ))
    proposal = CreateIntention(
        content="Follow up on the generated commitment.",
        id="delivery", basis="committed", owner="nora", owed_to=PERSON.person_id, form="achieve",
        condition=Condition("act_event", {"own_delivery": True}), delivery_mode="choose_moment",
        trigger={"kind": "time", "at": "2099-11-01T12:00:00Z", "zone": "UTC"},
        scope=Scope(PASS.unit, origin_room=destination),
        citations=(citation,),
    )
    context = replace(PASS, room=None, occasion="called")
    result = await service.admit((proposal,), context, (citation,))
    if refusal is not None:
        assert result.outcomes == (refusal,)
        assert await _rows(engine, INTENTION) == {}
        return
    assert result.outcomes == (Stored(proposal.id),)
    moved = Revise(base=proposal.id, replacement=replace(
        proposal, id="moved", citations=(), scope=Scope(PASS.unit, origin_room="room-also-allowed"),
    ))
    result = await service.admit((moved,), context, (proposal.id,))
    assert result.outcomes == (Refusal("scope_widening", "origin_room"),)
    assert "moved" not in await _rows(engine, INTENTION)
    revision = Revise(base=proposal.id, replacement=replace(
        proposal, id="revision", citations=(), scope=Scope(PASS.unit),
    ))
    result = await service.admit((revision,), context, (proposal.id,))
    assert result.outcomes == (Stored("revision", proposal.id),)
    rows = await _rows(engine, INTENTION)
    assert rows["delivery"]["origin_room"] == f"signal:{destination}"
    assert rows["revision"]["origin_room"] == f"signal:{destination}"


async def _admit_trigger(engine, *, location: bool = True, about: str = PERSON.person_id,
                         **value: object):
    persons, policy, guard = _authority()
    def held(location: bool) -> Policy:
        return Policy(tuple(
            replace(room, persons=frozenset({PERSON.person_id}), location=location)
            if room.primary_id == "room-1" else room for room in policy.rooms()))

    live = LivePolicy(held(not location))
    service = admission(engine, persons, live, guard, content_checks=False,
                        room_slots=FakeRoomSlots({}))
    live.swap(held(location))  # The policy file reloads after start.
    proposal = CreateIntention(
        content="Say hello when they get home.", id="arrival", basis="committed", owner="nora",
        owed_to=PERSON.person_id, form="achieve", delivery_mode="choose_moment",
        condition=Condition("act_event", {"own_delivery": True}),
        trigger={"kind": "condition", "form": "item_match", "value": {
            "family": "presence", "about": about, "kind": "stay_began", **value}},
        scope=Scope(PASS.unit), citations=("item-1",),
    )
    result = await service.admit((proposal,), replace(PASS, occasion="called"), ("item-1",))
    return result.outcomes


@pytest.mark.parametrize("location", [True, False])
async def test_a_presence_trigger_delivers_only_to_a_room_with_location(engine, location) -> None:
    assert await _admit_trigger(engine, location=location, about=PERSON.person_id) == (
        (Stored("arrival"),) if location else (Refusal("scope_widening", "trigger.value.family"),))


async def test_a_trigger_names_the_identity_its_items_are_recorded_under(engine) -> None:
    """Items carry a canonical identity: a trigger naming anything else would never match."""
    assert await _admit_trigger(engine, location=True, about="nobody-generated") == (
        Refusal("unresolved_identity", "trigger.value.about"),)


async def _place(engine, graph_id: str, person: str) -> None:
    async with engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="superseded",
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=PASS.unit, kind="aggregate", table_name="presence_derived_places"))
        await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=person, circle_id="generated", lat=0.0, lng=0.0, radius_m=50.0,
            source_kind="home", place_confidence=1.0, first_seen_ts=1, last_seen_ts=1,
            build_id=build, build_lineage={}, graph_id=graph_id, unit=PASS.unit,
            identities=[person]))


@pytest.mark.parametrize(("value", "admitted"), [
    ("own-home", True), ("Generated Home", False), ("other-home", False), ("item-1", False),
], ids=["its-place", "a-name", "another-persons-place", "not-a-place"])
async def test_a_trigger_names_a_place_its_items_can_carry(engine, value, admitted) -> None:
    """Items carry a place's graph ID: a trigger naming its label was admitted and never fired."""
    await _place(engine, "own-home", PERSON.person_id)
    await _place(engine, "other-home", "generated-other")
    assert await _admit_trigger(engine, where=[
        {"field": "place", "op": "equals", "value": value}]) == (
        (Stored("arrival"),) if admitted
        else (Refusal("unresolved_match", "trigger.value.where"),))


async def test_a_watch_trigger_names_an_entity(engine) -> None:
    assert await _admit_trigger(engine, family="watch", kind="changed", about="The event page") == (
        Refusal("unresolved_match", "trigger.value.about"),)


async def test_a_delete_can_resolve_its_parent_written_without_a_unit(engine) -> None:
    async with engine.begin() as conn:
        parent = await conn.scalar(sa.insert(MESSAGES).values(
            platform="signal", conversation_id="room-1", conversation_type="group",
            sender_id=ACCOUNT, ts=3000,
        ).returning(MESSAGES.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id="delete-source", unit=PASS.unit, kind="item", table_name="message_delete",
        ))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=parent, sender_id=ACCOUNT, ts=4000, graph_id="delete-source",
            unit=PASS.unit, origin_room="room-1",
        ))
    persons, policy, _ = _authority()
    rows = await SqlAdmissionRows(engine, AdmissionIdentity(persons, policy)).read(
        PASS.unit, frozenset({"delete-source"}),
    )
    assert rows["delete-source"].origin_room == "signal:room-1"


@pytest.mark.parametrize("is_nora", [1, 0])
async def test_a_picture_or_delete_of_noras_own_message_loads_as_hers(engine, is_nora) -> None:
    async with engine.begin() as conn:
        parent = await conn.scalar(sa.insert(MESSAGES).values(
            platform="signal", conversation_id="room-1", conversation_type="group",
            sender_id=ACCOUNT, ts=3000, is_nora=is_nora,
        ).returning(MESSAGES.c.id))
        for graph_id, table in (("picture", "media_item"), ("removal", "message_delete")):
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=PASS.unit, kind="item", table_name=table,
            ))
        await conn.execute(sa.insert(MEDIA_ITEM).values(
            message_id=parent, sha256="0" * 64, media_type="image/png", graph_id="picture",
            unit=PASS.unit, origin_room="room-1",
        ))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=parent, sender_id=ACCOUNT, ts=4000, graph_id="removal",
            unit=PASS.unit, origin_room="room-1",
        ))
    persons, policy, _ = _authority()
    rows = await SqlAdmissionRows(engine, AdmissionIdentity(persons, policy)).read(
        PASS.unit, frozenset({"picture", "removal"}),
    )
    assert (rows["picture"].on_nora_message, rows["removal"].on_nora_message) == (
        bool(is_nora), bool(is_nora),
    )


async def test_interest_edge_type_is_refused(engine) -> None:
    proposal = AddEdge(
        id="old-interest", basis="inferred", scope=Scope("u"),
        type="interested_in", source="item-1", target="item-1",
        reasoning="deduced", confidence="high",
    )
    result = await _service(engine).admit((proposal,), PASS, ("item-1",))
    assert result.outcomes == (Refusal("unknown_edge_type", "type"),)


@pytest.mark.parametrize("text", ["The lantern needs a bracket.", "Measure the bracket at dusk."])
async def test_admission_checks_the_form_and_keeps_the_proposed_content(engine, text) -> None:
    proposal = replace(CLAIM_PROPOSAL, part="situation", content={"text": text})
    result = await _service(engine).admit((proposal,), PASS, ("item-1",))
    assert result.outcomes == (Stored(proposal.id),)
    row = (await _rows(engine, CLAIM))[proposal.id]
    assert row["part"] == "situation"
    assert row["content"] == {"text": text}


async def test_lesson_cannot_carry_a_prediction(engine) -> None:
    lesson = replace(
        CLAIM_PROPOSAL, part="lesson", prediction="The fixture recurs.",
        window_end=datetime(2099, 1, 1, tzinfo=UTC),
    )
    result = await _service(engine).admit((lesson,), PASS, ("item-1",))
    assert result.outcomes == (Refusal("invalid_field", "claim"),)


@pytest.mark.parametrize("topic_first", [True, False])
async def test_evidenced_about_admits_claim_and_new_topic(engine, topic_first) -> None:
    trait = replace(
        CLAIM_PROPOSAL, part="trait", links=(_about(CLAIM_PROPOSAL.id, TOPIC.id),),
    )
    proposals = (TOPIC, trait) if topic_first else (trait, TOPIC)
    result = await _service(engine).admit(proposals, PASS, ("item-1",))
    assert result.outcomes == tuple(Stored(proposal.id) for proposal in proposals)
    assert (await _rows(engine, ENTITY))[TOPIC.id]["name"] == TOPIC.name
    assert {(row["type"], row["src_id"], row["dst_id"]) for row in
            (await _rows(engine, EDGE)).values()} == {
        ("about", trait.id, TOPIC.id), ("cites", trait.id, "item-1"),
    }


async def test_topic_without_evidenced_about_is_refused(engine) -> None:
    result = await _service(engine).admit((TOPIC,), PASS, ("item-1",))
    assert result.outcomes == (Refusal("orphan_entity", "links"),)
    assert TOPIC.id not in await _rows(engine, ENTITY)


async def test_batch_commits_valid_sibling_and_returns_typed_refusal(engine) -> None:
    bad = replace(CLAIM_PROPOSAL, id="bad", citations=("not-shown",))
    result = await _service(engine).admit((bad, CLAIM_PROPOSAL), PASS, ("item-1",))
    assert result.outcomes == (Refusal("citation_not_shown", "citations"), Stored("claim-1"))
    assert set(await _rows(engine, CLAIM)) == {"claim-1"}
    registry = await _rows(engine, REGISTRY)
    edges = await _rows(engine, EDGE)
    support = graph_registration.aggregate_graph_id("claim_support", ("claim-1",), None)
    assert set(registry) == {"item-1", "claim-1", support, *edges}
    assert [(row["type"], row["src_id"], row["dst_id"]) for row in edges.values()] == [
        ("cites", "claim-1", "item-1"),
    ]


async def test_provenance_is_stamped_from_pass_on_claim_and_its_edge(engine) -> None:
    expected = {
        "writer": "admission",
        "occasion": "wake",
        "pass": "pass-1",
        "trace": "trace-1",
        "model": "model-1",
        "rev_code": "code-1",
        "rev_instruction": "instruction-1",
        "rev_skill": "skill-1",
        "rev_config": "config-1",
        "rev_identity": "identity-1",
        "rev_policy": "policy-1",
    }
    fake = dict.fromkeys(expected, "model-supplied")
    proposal = replace(CLAIM_PROPOSAL, provenance=fake)
    result = await _service(engine).admit((proposal,), PASS, ("item-1",))
    assert result.outcomes == (Stored("claim-1"),)
    claim = (await _rows(engine, CLAIM))["claim-1"]
    (edge,) = (await _rows(engine, EDGE)).values()
    for row in (claim, edge):
        assert {key: row[key] for key in expected} == expected


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"nested": ["sk" + "-" + "Q" * 25]}, "credential"),
        ({"nested": [DOCTRINE]}, "doctrine"),
    ],
)
async def test_always_on_protections_refuse_before_storage(engine, payload, reason) -> None:
    bad = replace(CLAIM_PROPOSAL, id="blocked", content=payload)
    result = await _service(engine).admit((bad, CLAIM_PROPOSAL), PASS, ("item-1",))
    assert result.outcomes == (Refusal(reason, "content"), Stored("claim-1"))
    assert set(await _rows(engine, CLAIM)) == {"claim-1"}
    assert all(row["src_id"] == "claim-1" for row in (await _rows(engine, EDGE)).values())
    assert "blocked" not in await _rows(engine, REGISTRY)


async def test_content_check_mode_screens_coordinates_and_identifiers(engine) -> None:
    coordinate = replace(CLAIM_PROPOSAL, content={"location": {"lat": 14.125, "lng": 18.254}})
    identifier = replace(coordinate, id="id-check", content={"text": ACCOUNT})
    on = await _service(engine, content_checks=True).admit(
        (coordinate, identifier), PASS, ("item-1",)
    )
    assert on.outcomes == (Refusal("content", "content"), Refusal("content", "content"))
    assert set(await _rows(engine, REGISTRY)) == {"item-1"}
    off = await _service(engine).admit((coordinate, identifier), PASS, ("item-1",))
    assert off.outcomes == (Stored("claim-1"), Stored("id-check"))


async def test_stale_revision_uses_the_stores_canonical_exception(engine) -> None:
    assert graph_registration.StaleBaseError is StaleBaseError
    svc = _service(engine)
    initial = await svc.admit((CLAIM_PROPOSAL,), PASS, ("item-1",))
    assert initial.outcomes == (Stored("claim-1"),)
    current = Revise(base="claim-1", replacement=replace(CLAIM_PROPOSAL, id="claim-2"))
    stale = Revise(base="claim-1", replacement=replace(CLAIM_PROPOSAL, id="stale"))
    still_current = Revise(base="claim-2", replacement=replace(CLAIM_PROPOSAL, id="claim-3"))
    result = await svc.admit((current, stale, still_current), PASS, ("claim-1", "item-1"))
    assert result.outcomes == (
        Stored("claim-2", "claim-1"),
        Refusal("stale_base", "base"),
        Stored("claim-3", "claim-2"),
    )

    copied = dict((await _rows(engine, CLAIM))["claim-3"])
    with pytest.raises(StaleBaseError):
        await SqlCognitiveGraph(engine).write_admission(
            CLAIM,
            dict(copied, id="direct-stale", replaces="claim-1"),
            (),
            base_state="superseded",
        )
    assert set(await _rows(engine, CLAIM)) == {"claim-1", "claim-2", "claim-3"}
    assert "direct-stale" not in await _rows(engine, REGISTRY)


async def test_returns_both_admitted_revision_and_retirement_ids(engine) -> None:
    revised = Revise(base="claim-1", replacement=replace(CLAIM_PROPOSAL, id="revision"))
    retired = Retire(
        id="retirement",
        base="revision",
        basis="inferred",
        scope=Scope("u"),
        reasoning="deduced",
        confidence="high",
    )
    result = await _service(engine).admit((CLAIM_PROPOSAL, revised, retired), PASS, ("item-1",))
    assert result.revisions == (Stored("revision", "claim-1"),)
    assert result.retirements == (Stored("retirement", "revision"),)
    rows = await _rows(engine, CLAIM)
    assert set(rows) == {"claim-1", "revision", "retirement"}
    assert rows["revision"]["state"] == "superseded"
    assert rows["retirement"]["state"] == "retired"
    assert rows["retirement"]["content"] == CLAIM_PROPOSAL.content


async def test_after_commit_failure_returns_unavailable_and_holds_dependants(engine) -> None:
    class MissingCommitReply:
        @asynccontextmanager
        async def begin(self):
            async with engine.begin() as conn:
                yield conn
            raise sa.exc.OperationalError(
                None, None, OSError("synthetic connection lost on commit")
            )

    writer = SqlCognitiveGraph(cast(AsyncEngine, MissingCommitReply()))
    revision = Revise(base="claim-1", replacement=replace(CLAIM_PROPOSAL, id="dependent"))
    result = await _fault_service(engine, writer).admit(
        (CLAIM_PROPOSAL, revision),
        PASS,
        ("item-1",),
    )
    assert result.outcomes == (Unavailable("claim-1", True), Unavailable("dependent", False))
    assert set(await _rows(engine, CLAIM)) == {"claim-1"}


async def test_definite_edge_failure_rolls_back_row_and_registry(engine) -> None:
    class BadEdge(SqlCognitiveGraph):
        async def write_admission(self, table, row, edges, **kwargs):
            broken = [dict(edge, type="rejected-by-postgres") for edge in edges]
            await super().write_admission(table, row, broken, **kwargs)

    svc = _fault_service(engine, BadEdge(engine))
    result = await svc.admit((CLAIM_PROPOSAL,), PASS, ("item-1",))
    assert result.outcomes == (Unavailable("claim-1", False),)
    assert set(await _rows(engine, REGISTRY)) == {"item-1"}
    assert not await _rows(engine, CLAIM)
    assert not await _rows(engine, EDGE)


@pytest.mark.parametrize("stale_endpoint", [None, "source", "survivor"])
async def test_merge_stores_relation_and_evidence_without_replacing_either_entity(
    engine, stale_endpoint: str | None,
) -> None:
    graph = SqlCognitiveGraph(engine)
    for id in ("source", "survivor"):
        await graph.create(
            ENTITY,
            {
                "id": id,
                "kind": "entity",
                "basis": "inferred",
                "unit": "u",
                "reasoning": "deduced",
                "confidence": "high",
                "state": "admitted",
                "exposure": "external",
                "writer": "fixture",
                "name": "a generated topic",
            },
        )
    merge = MergeEntities(
        id="merge",
        basis="inferred",
        scope=Scope("u"),
        source="source",
        survivor="survivor",
        citations=("item-1",),
        reasoning="deduced",
        confidence="high",
    )
    svc = _service(engine)
    shown = ("source", "survivor", "item-1")
    if stale_endpoint is not None:
        base = (await _rows(engine, ENTITY))[stale_endpoint]
        await graph.revise(
            ENTITY, dict(base, id="successor", replaces=stale_endpoint),
        )

    result = await svc.admit((merge,), PASS, shown)
    if stale_endpoint is not None:
        assert result.outcomes == (Refusal("stale_base", "base"),)
        assert not await _rows(engine, EDGE)
        assert (await _rows(engine, ENTITY))["source"]["state"] == "admitted"
        return

    assert result.outcomes == (Stored("merge", "source"),)
    rows = await _rows(engine, ENTITY)
    assert (rows["source"]["state"], rows["survivor"]["state"]) == ("merged", "admitted")
    assert rows["source"]["replaces"] is None and rows["survivor"]["replaces"] is None
    assert {
        (row["type"], row["src_id"], row["dst_id"], row["basis"])
        for row in (await _rows(engine, EDGE)).values()
    } == {
        ("merged_into", "source", "survivor", "inferred"),
        ("cites", "source", "item-1", "inferred"),
    }

    revisions = tuple(
        Revise(
            base=base,
            replacement=CreateEntity(
                id=f"refresh-{base}",
                basis="inferred",
                scope=Scope("u"),
                reasoning="deduced",
                confidence="high",
                citations=("item-1",),
                name="a revised topic",
            ),
        )
        for base in ("source", "survivor")
    )
    supporter = replace(CLAIM_PROPOSAL, links=tuple(
        _about(CLAIM_PROPOSAL.id, revision.replacement.id) for revision in revisions
    ))
    result = await svc.admit((*revisions, supporter), PASS, shown)
    assert result.revisions == (
        Stored("refresh-source", "source"),
        Stored("refresh-survivor", "survivor"),
    )


@pytest.mark.parametrize("managed", [False, True], ids=["file", "managed"])
async def test_reads_registered_edit_and_reaction_authors_and_preserves_dm_origin(
    engine, managed,
) -> None:
    persons, policy, guard = _authority()
    access = None
    if managed:
        from nora.domain.identity import Identifier
        from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
        from nora.infra.sql.managed_identity import SqlBindingStore
        from nora.people.app.managed import ManagedServices
        from nora.testing.grant_store import FakeGrantStore
        from nora.testing.managed import (
            FakeIdentityRegistry,
            FakeLinkRequests,
            FakeTopologySource,
        )
        from nora.testing.statement_record import FakeStatementRecord

        bindings = SqlBindingStore(engine)
        await bindings.register(
            person=ManagedPerson(PERSON.person_id, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                ACCOUNT, PERSON.person_id, "signal",
                frozenset({Identifier("signal", "uuid", ACCOUNT)}), AccountState.BOUND,
            ),
        )
        access = ManagedServices(
            bindings, FakeStatementRecord(), FakeGrantStore(), FakeTopologySource(),
            FakeIdentityRegistry(), FakeLinkRequests(),
        ).access
    service = admission(
        engine, None if managed else persons, policy, guard, content_checks=False,
        room_slots=FakeRoomSlots({}),
        nora_accounts=(("signal", SELF_ACCOUNT),), access=access,
    )
    async with engine.begin() as conn:
        source_id = await conn.scalar(
            sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == "item-1")
        )
        await conn.execute(
            sa.update(MESSAGES)
            .where(MESSAGES.c.id == source_id)
            .values(
                conversation_type="dm",
                conversation_id=ACCOUNT,
                origin_room=ACCOUNT,
            )
        )
        for key in ("edit", "reaction"):
            await conn.execute(sa.insert(REGISTRY).values(id=key, unit="u", kind="item"))
        await conn.execute(
            sa.insert(MESSAGE_EDIT).values(
                graph_id="edit",
                unit="u",
                message_id=source_id,
                ts=1002,
                origin_room=ACCOUNT,
            )
        )
        await conn.execute(
            sa.insert(MESSAGE_REACTION).values(
                graph_id="reaction",
                unit="u",
                message_id=source_id,
                ts=1001,
                origin_room=ACCOUNT,
                sender_id=SELF_ACCOUNT,
                emoji="fixture",
                identities=[PERSON.person_id],
            )
        )
    basis = replace(CLAIM_PROPOSAL, reasoning="told", scope=Scope("u", identities=("unknown",)))
    edit = replace(basis, id="by-edit", citations=("edit",))
    reaction = replace(basis, id="by-reaction", citations=("reaction",))
    result = await service.admit((edit, reaction), PASS, ("edit", "reaction"))
    assert result.outcomes == (Stored("by-edit"), Refusal("told_without_identity", "citations"))
    row = (await _rows(engine, CLAIM))["by-edit"]
    assert row["origin_room"] == f"signal:{ACCOUNT}" and row["identities"] == [None]
    other = replace(edit, id="affiliate", scope=Scope("affiliate"))
    result = await service.admit(
        (other,),
        replace(PASS, unit="affiliate", room="room-2"),
        ("edit",),
    )
    assert result.outcomes == (Refusal("citation_not_shown", "citations"),)



async def test_a_verdict_keeps_the_limits_of_what_closed_it(scenario):
    from nora.memory.domain.retrieval import ReadingRoom
    from nora.memory.wire import condition_matcher, intention_verifier
    from tests.infra.test_condition_matcher import _health, _intention
    from tests.infra.test_intention_verdict import _verdicts
    from tests.infra.test_retrieval_scope import (
        AT,
        BOUNDS,
        OTHER_ROOM,
        PERSON,
        READ,
        ROOM,
        UNIT,
        references,
    )

    body = "Generated closing message"
    condition = {"identity_id": PERSON, "platform": "signal", "room": ROOM, "text": body}
    await _intention(
        scenario.engine, "shared", "identity_event", condition,
        unit=UNIT, origin_room=None, asserted_at=AT,
    )
    await _health(scenario.engine, "signal", "up", unit=UNIT, at=AT)
    await scenario.item("closing-message", body)
    await scenario.claim("public-control", origin_room=None)
    await condition_matcher(scenario.engine).run_once()
    now = await scenario.now()
    await intention_verifier(
        scenario.engine, lambda: now, max_poll_gap_seconds=900, room_slots=FakeRoomSlots({}),
    ).run_once()

    [verdict] = (await _verdicts(scenario.engine)).values()
    assert (verdict["origin_room"], verdict["ending"], verdict["witness_id"]) == (
        None, "achieved", "closing-message",
    )
    request = references(verdict["graph_id"], "public-control")
    svc = scenario.service()
    for reading, expected in (
        (READ, {"public-control", verdict["graph_id"]}),
        (ReadingRoom("signal", OTHER_ROOM), {"public-control"}),
    ):
        result = await svc.retrieve(reading, request, replace(BOUNDS, depth=0))
        assert result.status == "ok"
        assert {row.graph_id for row in result.rows} == expected


async def test_a_room_is_found_by_the_name_she_is_shown_within_her_unit() -> None:
    persons, _, _ = _authority()
    policy = Policy((
        Conversation("signal", frozenset({"room-1"}), None, primary_id="room-1", unit="u",
                     label="Friends"),
        Conversation("signal", frozenset({"room-2"}), None, primary_id="room-2",
                     unit="affiliate", label="Work"),
    ))
    identity = AdmissionIdentity(persons, policy)
    found = await identity.room("Friends", "u")
    assert found is not None and found.id == "signal:room-1" and found.unit == "u"
    assert await identity.room("Work", "u") is None
    assert await identity.room("Nobody", "u") is None

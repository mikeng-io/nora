"""Read the SQL scope through the area's ordinary retrieval service."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.agent.lineage import LineagePolicy
from nora.doctrine.loader import Doctrine
from nora.domain.lineage import (
    PERCEPTION,
    PRESENCE,
    ROW,
    SOCIAL,
    Lineage,
    LineageEntry,
    LiveRoom,
    message,
    unresolved,
)
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGES,
    SOCIAL_ITEM,
    SOCIAL_ITEM_STATE,
)
from nora.memory.app.admission import Stored
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, Scope
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors, RetrievalBounds
from nora.memory.wire import admission, retrieval
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.memory_index import FakeQueryEmbedder
from nora.testing.room_slots import FakeRoomSlots

UNIT = "retrieval-unit"
ROOM = "retrieval-room"
OTHER_ROOM = "retrieval-other"
PERSON = "fixture-retrieval-member"
OTHER = "fixture-other-member"
DM = str(uuid5(NAMESPACE_DNS, "retrieval.direct.fixture"))
AT = datetime(2026, 11, 1, 12, tzinfo=UTC)
BOUNDS = RetrievalBounds(2, 8, 30, datetime(2026, 1, 1, tzinfo=UTC),
                         datetime(2099, 1, 1, tzinfo=UTC))
READ = ReadingRoom("signal", ROOM, LiveRoom(frozenset({PERSON})))


@dataclass
class Scenario:
    engine: AsyncEngine
    persons: Persons
    policy: Policy

    @property
    def graph(self) -> SqlCognitiveGraph:
        return SqlCognitiveGraph(self.engine)

    def service(
        self, *, access: IdentityAccess | None = None, fail: Exception | None = None,
        model: str | None = None,
    ) -> RetrievalService:
        chosen = access or IdentityAccess(file_persons=self.persons, file_policy=self.policy)
        from nora.agent.whereis import circles_from_persons

        lineage = LineagePolicy.from_policy(
            self.policy, access=chosen, circles=circles_from_persons(self.persons),
        )
        return retrieval(self.engine, chosen, lineage, FakeQueryEmbedder(fail=fail), model)

    async def item(
        self, graph_id: str, body: str = "Generated observation", *,
        unit: str = UNIT, room: str = ROOM, dm: bool = False,
        person: str = PERSON, at: datetime = AT, **fields,
    ) -> None:
        token = str(uuid5(NAMESPACE_DNS, graph_id))
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=unit, kind="item"))
            await conn.execute(sa.insert(MESSAGES).values(
                graph_id=graph_id, unit=unit, platform="signal", conversation_id=room,
                conversation_type="dm" if dm else "group",
                origin_room=fields.pop("origin_room", room),
                sender_id=token, ts=int(at.timestamp() * 1000), occurred_at=at,
                asserted_at=at, valid_from=at, person_id=person, identities=[person], body=body,
                **fields,
            ))

    async def exchange(
        self, graph_id: str, body: str = "Generated observation", *,
        unit: str = UNIT, room: str = ROOM, dm: bool = False,
        person: str = PERSON, at: datetime = AT, **fields,
    ) -> str:
        """Seed one live exchange and the delivered message it cites."""
        message_id = f"{graph_id}-message"
        await self.item(
            message_id, body, unit=unit, room=room, dm=dm, person=person, at=at, **fields,
        )
        async with self.engine.begin() as conn:
            native, ts = (await conn.execute(sa.select(MESSAGES.c.id, MESSAGES.c.ts).where(
                MESSAGES.c.unit == unit, MESSAGES.c.graph_id == message_id,
            ))).one()
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=unit, kind="aggregate", table_name="graph_exchange",
            ))
            await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
                graph_id=graph_id, unit=unit, platform="signal", conversation_id=room,
                first_ts=ts, first_id=native, last_ts=ts, last_id=native,
                text=f"{fields.get('sender_name') or 'Unknown'}: {body}", members=[message_id],
                kind="aggregate", basis="computed", writer="fixture", origin_room=room,
                identities=[person], excluded_identities=fields.get("excluded_identities", []),
                lineage=fields.get(
                    "lineage", Lineage.of({ROW: (message(f"signal:{room}"),)}).to_json(),
                ), exposure=fields.get("exposure", "external"),
                occurred_at=at, asserted_at=at, valid_from=at,
            ))
        await write_edge(self, graph_id, message_id, "cites")
        return message_id

    async def social(self, graph_id: str, person: str, *, location: str | None = None) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=UNIT, kind="item"))
            await conn.execute(sa.insert(SOCIAL_ITEM).values(
                graph_id=graph_id, unit=UNIT, network="instagram", item_id=graph_id,
                account="fixture-social", source_kind="post", person=person, identities=[person],
                origin="poll", taken_at=AT, seen_at=AT, occurred_at=AT,
                asserted_at=AT, caption="Generated social item", location=location,
            ))

    async def social_state(self, item_id: str, state: str, place: str | None = None) -> None:
        async with self.engine.begin() as conn:
            graph_id = (await conn.execute(sa.insert(REGISTRY).values(
                id=str(uuid4()), unit=UNIT, kind="item",
            ).returning(REGISTRY.c.id))).scalar_one()
            await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
                graph_id=graph_id, network="instagram", item_id=item_id, unit=UNIT,
                source_state=state, place=place, occurred_at=AT, asserted_at=AT,
            ))

    async def claim(self, graph_id: str, **fields) -> None:
        await self.graph.create(CLAIM, claim_values(graph_id, **fields))

    async def inferred_claim(self, graph_id: str, citation: str) -> None:
        guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), "fixture-canary")
        service = admission(
            self.engine, self.persons, self.policy, guard,
            room_slots=FakeRoomSlots({}), content_checks=False,
        )
        context = PassContext(
            UNIT, None, False, "wake", "fixture", "pass", "trace", "model",
            "code", "instruction", "skill", "config", "identity", "policy", clock=AT,
        )
        proposal = CreateClaim(
            id=graph_id, basis="inferred", reasoning="deduced", confidence="high",
            scope=Scope(UNIT, exposure=None), citations=(citation,), content={"text": graph_id},
        )
        result = await service.admit((proposal,), context, (citation,))
        assert result.outcomes == (Stored(graph_id),)

    async def entity(self, graph_id: str, **fields) -> None:
        await self.graph.create(ENTITY, {
            "id": graph_id, "unit": UNIT, "kind": "entity", "basis": "computed",
            "state": "admitted", "exposure": "internal", "writer": "fixture",
            "asserted_at": AT, "name": graph_id, **fields,
        })

    async def now(self) -> datetime:
        async with self.engine.connect() as conn:
            return (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()


def claim_values(graph_id: str, **fields) -> dict:
    return {
        "id": graph_id, "unit": UNIT, "kind": "claim", "basis": "inferred", "part": "fact",
        "reasoning": "deduced", "confidence": "high", "state": "live",
        "exposure": "internal", "writer": "fixture", "origin_room": ROOM, "asserted_at": AT,
        "content": {"text": graph_id}, **fields,
    }


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    engine = create_sql_engine(clean_pg_url)
    people = {
        PERSON: PersonRef(PERSON, "Fixture reader"),
        OTHER: PersonRef(OTHER, "Fixture other reader"),
    }
    rooms = tuple(
        Conversation("signal", frozenset({key}), frozenset({person}), primary_id=key, unit=UNIT)
        for key, person in ((ROOM, PERSON), (OTHER_ROOM, OTHER), (DM, OTHER))
    )
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    try:
        yield Scenario(engine, Persons(people, {("signal", DM): OTHER}), policy)
    finally:
        await engine.dispose()


async def write_edge(scenario: Scenario, source: str, target: str, kind: str) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:{kind}:{source}:{target}", "unit": UNIT, "kind": "edge",
        "basis": "computed", "state": "live", "exposure": "internal", "writer": "fixture",
        "type": kind, "src_id": source, "dst_id": target, "asserted_at": AT,
    })


def references(*keys: str) -> RetrievalAnchors:
    return RetrievalAnchors(graph_ids=keys)


async def test_other_unit_is_excluded(scenario) -> None:
    await scenario.item("in-unit")
    await scenario.item("other-unit", unit="affiliate")
    result = await scenario.service().retrieve(READ, references("other-unit", "in-unit"), BOUNDS)
    assert [row.graph_id for row in result.rows] == ["in-unit"]
    assert result.status == "ok"


async def test_operator_exposure_is_excluded(scenario) -> None:
    await scenario.item("visible-item", exposure="internal")
    await scenario.item("operator-item", exposure="operator")
    result = await scenario.service().retrieve(
        READ, references("operator-item", "visible-item"), BOUNDS,
    )
    assert [row.graph_id for row in result.rows] == ["visible-item"]
    assert result.status == "ok"


async def test_excluded_persons_apply_to_room_members_and_pass_subjects(scenario) -> None:
    await scenario.item("member-excluded", excluded_identities=[PERSON])
    await scenario.item("subject-excluded", excluded_identities=[OTHER])
    await scenario.item("audience-visible")
    anchors = references("member-excluded", "subject-excluded", "audience-visible")
    svc = scenario.service()
    room = await svc.retrieve(READ, anchors, BOUNDS)
    assert [row.graph_id for row in room.rows] == ["subject-excluded", "audience-visible"]
    pass_scope = await svc.retrieve(READ, anchors, BOUNDS, concerns=frozenset({OTHER}))
    assert [row.graph_id for row in pass_scope.rows] == ["audience-visible"]


async def test_dm_raw_item_is_visible_only_in_its_dm(scenario) -> None:
    await scenario.item("dm-evidence", room=DM, dm=True, person=OTHER)
    svc = scenario.service()
    denied = await svc.retrieve(READ, references("dm-evidence"), BOUNDS)
    assert denied.status == "nothing_found"
    allowed = await svc.retrieve(ReadingRoom("signal", DM), references("dm-evidence"), BOUNDS)
    assert [row.graph_id for row in allowed.rows] == ["dm-evidence"]


async def test_dm_claim_crosses_rooms_with_its_origin_and_without_the_raw_item(scenario) -> None:
    await scenario.item("dm-evidence", room=DM, dm=True, person=OTHER)
    await scenario.claim(
        "dm-claim", origin_room=f"signal:{DM}",
        lineage=Lineage.of({ROW: (unresolved(f"signal:{DM}"),)}).to_json(),
    )
    await scenario.claim(
        "mixed-dm-claim", origin_room=f"signal:{DM}",
        lineage=Lineage.of({ROW: (unresolved(f"signal:{DM}"), unresolved(ROOM))}).to_json(),
    )
    await write_edge(scenario, "dm-claim", "dm-evidence", "cites")
    result = await scenario.service().retrieve(
        READ, references("dm-claim", "mixed-dm-claim", "dm-evidence"), BOUNDS,
    )
    assert [row.graph_id for row in result.rows] == ["dm-claim"]
    assert result.rows[0].origin_room == f"signal:{DM}"
    direct = await scenario.service().retrieve(
        ReadingRoom("signal", DM), references("dm-claim", "mixed-dm-claim"), BOUNDS,
    )
    assert [row.graph_id for row in direct.rows if row.kind == "claim"] == ["dm-claim"]


@pytest.mark.parametrize("with_lineage", [True, False], ids=["with-lineage", "without-lineage"])
async def test_dm_exchange_is_visible_only_in_its_dm(scenario, with_lineage) -> None:
    lineage = Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json() if with_lineage else {}
    await scenario.item(
        "dm-exchange-message", "fixture sealed phrase", room=DM, dm=True, person=OTHER,
        lineage=lineage,
    )
    async with scenario.engine.begin() as conn:
        await SqlExchanges().rebuild_exchanges(conn)
    svc = scenario.service()
    request = RetrievalAnchors(kind="exchange", exact_terms=("sealed phrase",))
    async def search(room):
        return await svc.search(
            ReadingRoom("signal", room), request, BOUNDS,
            concerns=frozenset(), as_of=None, already_shown=frozenset(), now=AT,
        )
    allowed = await search(DM)
    assert allowed.match_count == 1 and "sealed phrase" in allowed.rows[0].content
    denied = await search(OTHER_ROOM)
    assert denied.status == "nothing_found" and denied.match_count == 0 and not denied.rows
    direct = await svc.retrieve(ReadingRoom("signal", OTHER_ROOM),
                                references(allowed.rows[0].graph_id), BOUNDS)
    assert direct.status == "nothing_found" and not direct.rows


async def test_social_opt_out_applies_inside_sql_scope(scenario) -> None:
    await scenario.social("opted-out", OTHER)
    await scenario.social("opted-in", PERSON)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
    result = await scenario.service().retrieve(READ, references("opted-out", "opted-in"), BOUNDS)
    assert [row.graph_id for row in result.rows] == ["opted-in"]


async def test_lineage_follows_existing_room_and_nested_entry_permits(scenario) -> None:
    good = Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json()
    denied = Lineage.of({ROW: (
        LineageEntry("perception", reads=(message(f"signal:{OTHER_ROOM}"),)),
    )}).to_json()
    await scenario.claim("same-room-lineage", lineage=good)
    await scenario.claim("other-room-lineage", lineage=denied)
    result = await scenario.service().retrieve(
        READ, references("other-room-lineage", "same-room-lineage"), BOUNDS,
    )
    assert [row.graph_id for row in result.rows] == ["same-room-lineage"]


@pytest.mark.parametrize("source", ["message", "exchange"])
async def test_a_claim_shows_where_the_speech_it_cites_may_show(scenario, source) -> None:
    subset = Conversation("signal", frozenset({"subset-room"}), frozenset({PERSON}),
                          primary_id="subset-room", unit=UNIT)
    scenario.policy = Policy((*scenario.policy.rooms(), subset))
    if source == "exchange":
        await scenario.exchange("spoken", lineage={})
    else:
        await scenario.item("spoken")
    await scenario.inferred_claim("from-speech", "spoken")
    await scenario.claim("control")
    request = references("from-speech", "control")
    service = scenario.service()
    for room, live, allowed in (
        (ROOM, {PERSON}, True),
        (subset.primary_id, {PERSON}, True),
        (subset.primary_id, {PERSON, OTHER}, False),
        (OTHER_ROOM, {OTHER}, False),
    ):
        result = await service.retrieve(
            ReadingRoom("signal", room, LiveRoom(frozenset(live))), request,
            replace(BOUNDS, depth=0),
        )
        assert result.status in ("ok", "partial") and result.cause is None, result
        assert {row.graph_id for row in result.rows} == (
            {"from-speech", "control"} if allowed else {"control"}
        )


@pytest.mark.parametrize("source", ["post", "nested-post", "place-change", "built-aggregate"])
async def test_a_claim_from_a_post_or_a_place_keeps_its_limits(scenario, source) -> None:
    from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_BUILD

    is_location = source in ("place-change", "built-aggregate")
    rooms = tuple(
        replace(
            room, location=room.primary_id == ROOM,
            persons=frozenset({PERSON})
            if is_location and room.primary_id == OTHER_ROOM else room.persons,
        )
        for room in scenario.policy.rooms()
    )
    scenario.policy = Policy(rooms)
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),
    ))
    key = "limited-source"
    if source == "post":
        await scenario.social(key, PERSON)
    elif source == "nested-post":
        entry = LineageEntry(PERCEPTION, reads=(
            LineageEntry(PERCEPTION, reads=(LineageEntry(SOCIAL, PERSON),)),
        ))
        await scenario.exchange(key, lineage=Lineage.of({ROW: (entry,)}).to_json())
    else:
        at_ms = int(AT.timestamp() * 1000)
        scope = {"unit": UNIT, "graph_id": key, "occurred_at": AT, "asserted_at": AT,
                 "identities": [PERSON]}
        subject = {"subject_id": PERSON, "person_id": PERSON, "circle_id": "generated-circle"}
        async with scenario.engine.begin() as conn:
            if source == "place-change":
                await conn.execute(sa.insert(REGISTRY).values(
                    id=key, unit=UNIT, kind="item", table_name=PRESENCE_EVENT.name,
                ))
                await conn.execute(sa.insert(PRESENCE_EVENT).values(
                    **scope, **subject, event="stay_began", episode_ts=at_ms, at_ts=at_ms,
                    source_healthy=True, proof_from_ts=at_ms - 1000, proof_to_ts=at_ms,
                ))
            else:
                await conn.execute(sa.insert(REGISTRY).values(id=key, unit=UNIT, kind="aggregate"))
                build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                    code_version="generated", params_sha256="generated", status="current",
                    through_ms=at_ms, detail={},
                ).returning(ROLLUP_BUILD.c.id))
                await conn.execute(sa.insert(PRESENCE_STAYS).values(
                    **scope, **subject, started_ts=at_ms - 1000, ended_ts=at_ms,
                    lat=1.0, lng=2.0, radius_m=5.0, fix_count=2, build_id=build,
                    build_lineage=Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json(),
                    valid_from=AT, valid_to=AT,
                ))
    await scenario.inferred_claim("limited-claim", key)
    await scenario.claim("control")
    request = references("limited-claim", "control")
    service = scenario.service()
    bounds = replace(BOUNDS, depth=0)
    allowed = await service.retrieve(READ, request, bounds)
    assert allowed.status in ("ok", "partial") and allowed.cause is None, allowed.cause
    assert {row.graph_id for row in allowed.rows} == {"limited-claim", "control"}
    other_live = LiveRoom(frozenset({PERSON if is_location else OTHER}))
    denied = await service.retrieve(ReadingRoom("signal", OTHER_ROOM, other_live), request, bounds)
    assert denied.status == "ok" and [row.graph_id for row in denied.rows] == ["control"]
    if source in ("post", "nested-post"):
        scenario.persons = replace(scenario.persons, _social_off=frozenset({PERSON}))
        opted_out = await scenario.service().retrieve(READ, request, bounds)
        assert opted_out.status == "ok" and [row.graph_id for row in opted_out.rows] == ["control"]


async def test_a_claim_citing_a_place_tagged_post_keeps_presence_limits(scenario) -> None:
    scenario.policy = Policy(tuple(
        replace(room, location=room.primary_id == ROOM, persons=frozenset({PERSON}))
        for room in scenario.policy.rooms() if room.primary_id in (ROOM, OTHER_ROOM)
    ))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),
    ))
    await scenario.social("tagged-post", PERSON, location="Generated Pier")
    await scenario.social("untagged-post", PERSON)
    # The pass read each tag; the source took it away before the claim was written.
    await scenario.social("removed-tag-post", PERSON, location="Generated Pier")
    await scenario.social_state("removed-tag-post", "place")
    await scenario.social("later-tag-post", PERSON)
    await scenario.social_state("later-tag-post", "place", "Generated Hill")
    await scenario.social_state("later-tag-post", "place", "")
    await scenario.social("hidden-post", PERSON, location="Generated Pier")
    await scenario.social_state("hidden-post", "hidden")
    limited = {"tagged", "removed-tag", "later-tag", "hidden"}
    for name in (*sorted(limited), "untagged"):
        await scenario.inferred_claim(f"{name}-claim", f"{name}-post")
    claims = {f"{name}-claim" for name in limited}
    request = references(*sorted(claims), "untagged-claim")

    async def shown(room):
        result = await scenario.service().retrieve(room, request, replace(BOUNDS, depth=0))
        assert result.status in ("ok", "partial") and result.cause is None, result
        return {row.graph_id for row in result.rows}

    assert await shown(READ) == {*claims, "untagged-claim"}
    assert await shown(replace(READ, conversation_id=OTHER_ROOM)) == {"untagged-claim"}
    scenario.persons = replace(scenario.persons, life360=())
    assert await shown(READ) == {"untagged-claim"}


async def test_a_unit_owned_row_shows_across_its_unit(scenario) -> None:
    from tests.infra.test_situation_staleness import intention

    outside = Conversation("signal", frozenset({"outside"}), frozenset({PERSON}),
                           primary_id="outside", unit="affiliate")
    scenario.policy = Policy((*scenario.policy.rooms(), outside))
    visible = {"unit-claim", "unit-intention", "unit-entity"}
    await scenario.claim("unit-claim", origin_room=None)
    await intention(scenario, "unit-intention", origin_room=None)
    await scenario.entity("unit-entity", origin_room=None, basis="inferred",
                          reasoning="deduced", confidence="high")
    limited = {
        "unresolved-room": unresolved(f"signal:{ROOM}"),
        "unresolved-no-room": unresolved(None),
        "legacy-room": LineageEntry("legacy", None, f"signal:{ROOM}"),
        "legacy-no-room": LineageEntry("legacy", None, None),
    }
    for key, entry in limited.items():
        await scenario.claim(key, origin_room=None, lineage=Lineage.of({ROW: (entry,)}).to_json())
    anchors = references(*sorted(visible | limited.keys()))
    other = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))
    direct = ReadingRoom("signal", DM)
    svc = scenario.service()
    for reading, expected in (
        (READ, visible | {"unresolved-room", "legacy-room"}),
        (other, visible),
        (direct, visible),
        (ReadingRoom("signal", "outside"), set()),
    ):
        result = await svc.retrieve(reading, anchors, BOUNDS)
        assert result.status != "unavailable"
        assert {row.graph_id for row in result.rows} == expected


class _UnavailableRoomMembership(IdentityAccess):
    @property
    def is_file_backend(self) -> bool:
        return False

    async def lineage_snapshot(self, scopes):
        raise OSError("fixture access view unavailable")


async def test_unavailable_access_view_cannot_substitute_an_empty_audience(scenario) -> None:
    await scenario.item("known-item")
    anchors = references("known-item")
    healthy = await scenario.service().retrieve(READ, anchors, BOUNDS)
    assert [row.graph_id for row in healthy.rows] == ["known-item"]
    denied = scenario.service(access=_UnavailableRoomMembership(
        file_persons=scenario.persons, file_policy=scenario.policy,
    ))
    result = await denied.retrieve(READ, anchors, BOUNDS)
    assert (result.status, result.cause) == ("unavailable", "access_view_unavailable")
    assert result.rows == ()


async def test_scope_precedes_the_lexical_candidate_bound(scenario) -> None:
    term = "Lantern celebration"
    for i in range(50):
        await scenario.claim(f"out-of-scope-{i}", content={"text": term},
                             excluded_identities=[PERSON])
    keep = [f"inside-{i}" for i in range(5)]
    for i, key in enumerate(keep):
        await scenario.claim(key, content={"text": f"{term} fixture extra context {i}"})
    bounds = RetrievalBounds(1, 3, 5, BOUNDS.since, BOUNDS.until)
    result = await scenario.service().retrieve(READ, RetrievalAnchors(query=term), bounds)
    assert result.status == "ok"
    assert {row.graph_id for row in result.rows} == set(keep)


async def test_an_exact_stay_label_is_found_through_the_stay_with_complete_coverage(
    scenario,
) -> None:
    from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_STAYS, ROLLUP_BUILD

    label = "generated-stay-only-label"
    stay_id = "generated-exact-stay"
    place_graph_id = "generated-exact-stay-place"
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=int(AT.timestamp() * 1000), detail={},
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=place_graph_id, unit=UNIT, kind="aggregate", table_name="presence_derived_places",
        ))
        place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=PERSON, circle_id="generated-circle", lat=1.0, lng=2.0, radius_m=5.0,
            source_kind="unlabeled", label=label, place_confidence=0.8,
            first_seen_ts=int(AT.timestamp() * 1000) - 1000,
            last_seen_ts=int(AT.timestamp() * 1000), build_id=build, build_lineage={},
            graph_id=place_graph_id, unit=UNIT, identities=[PERSON], occurred_at=AT,
            asserted_at=AT, valid_from=AT, valid_to=AT,
        ).returning(PRESENCE_DERIVED_PLACES.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=stay_id, unit=UNIT, kind="aggregate", table_name="presence_stays",
        ))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
            started_ts=int(AT.timestamp() * 1000) - 1000, ended_ts=int(AT.timestamp() * 1000),
            lat=1.0, lng=2.0, radius_m=5.0, fix_count=2, place_id=place,
            build_id=build, build_lineage={}, graph_id=stay_id, unit=UNIT,
            identities=[PERSON], occurred_at=AT, asserted_at=AT, valid_from=AT, valid_to=AT,
        ))

    result = await scenario.service().search(
        READ, RetrievalAnchors(exact_terms=(label,)), BOUNDS,
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=AT,
    )
    assert result.status == "ok" and result.coverage == "complete"
    assert result.match_count == 1 and [row.graph_id for row in result.rows] == [stay_id]


async def test_portal_keeps_the_own_claim_but_never_shows_dm_evidence_to_a_nonmember(scenario):
    from nora.agent.egress import scan_reply
    from nora.memory import wire
    from nora.web.memory import build_memory_payload

    origin = f"signal:{DM}"
    private = "generated-private-item"
    deleted = "generated-deleted-item"
    forgotten = "generated-forgotten-item"
    await scenario.item(private, "generated earlier private DM body", room=DM, dm=True,
                        person=OTHER, exposure="external")
    restricted = {
        "generated-internal-item": {"exposure": "internal"},
        "generated-excluded-item": {"exposure": "external", "excluded_identities": [PERSON]},
        deleted: {"exposure": "external"},
        forgotten: {"exposure": "external"},
    }
    for ref, options in restricted.items():
        await scenario.item(ref, f"body of {ref}", room=DM, dm=True, person=OTHER, **options)
    await scenario.claim("own-derived-claim", identities=[PERSON], origin_room=origin,
                         exposure="external",
                         lineage=Lineage.of({ROW: (message(origin),)}).to_json())
    await scenario.claim("foreign-subject", identities=[OTHER], origin_room=origin,
                         exposure="external")
    await scenario.claim("withdrawn-own", identities=[PERSON], state="hidden", origin_room=origin,
                         exposure="external")
    await scenario.claim("own-claim-in-another-unit", unit="another-unit", identities=[PERSON],
                         origin_room=origin, exposure="external")
    for ref in (private, *restricted):
        await write_edge(scenario, "own-derived-claim", ref, "cites")
    async with scenario.engine.begin() as conn:
        message_ids = dict((await conn.execute(sa.select(MESSAGES.c.graph_id, MESSAGES.c.id).where(
            MESSAGES.c.graph_id.in_((private, deleted)),
        ))).all())
        changed_at = int(AT.timestamp() * 1000) + 1
        await conn.execute(sa.insert(MESSAGE_EDIT).values(
            message_id=message_ids[private], ts=changed_at, body="generated private DM body",
        ))
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=message_ids[deleted], ts=changed_at, sender_id="generated-sender",
        ))
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-forget", unit=UNIT, kind="item",
        ))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="generated-forget", unit=UNIT, author=OTHER, targets=[forgotten],
            delete_now=False, asserted_at=AT,
        ))
    common = {
        "persons": scenario.persons, "person_id": PERSON, "screen": scan_reply,
        "profile": wire.subject_claims(scenario.engine).read,
        "profile_scopes_of": lambda _: ((UNIT, "generated-workspace"),),
    }
    [other_room] = await build_memory_payload(
        **common, rooms_of=lambda _: frozenset({("discord", DM), ("signal", ROOM)}),
    )
    assert [line["id"] for line in other_room["lines"]] == ["own-derived-claim"]
    [line] = other_room["lines"]
    assert (line["id"], line["text"], line["origin"]) == (
        "own-derived-claim", "own-derived-claim", "direct message",
    )
    bare = {
        ref: {"ref": ref, "kind": "unknown"}
        for ref in (private, *restricted) if ref != forgotten
    }
    assert {entry["ref"]: entry for entry in line["evidence"]} == bare
    [same_room] = await build_memory_payload(
        **common, rooms_of=lambda _: frozenset({("signal", DM)}),
    )
    assert same_room["lines"][0]["origin"] == origin
    by_ref = {entry["ref"]: entry for entry in same_room["lines"][0]["evidence"]}
    evidence = by_ref.pop(private)
    del bare[private]
    assert by_ref == bare
    assert evidence["text"] == "generated private DM body"
    assert evidence["by"] == scenario.persons.by_person[OTHER].name


@pytest.mark.parametrize(("viewer_in_origin", "visible_dm", "after_origin"), [
    (False, False, "private room"),
    (False, True, "direct message"),
    (True, False, f"signal:{DM}"),
])
async def test_portal_memory_omits_revoked_citations_and_uses_visible_origin(
    scenario, aiohttp_client, tmp_path, viewer_in_origin, visible_dm, after_origin,
):
    from aiohttp import web

    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.item_registration import (
        RegistrationScope,
        RuntimeRevisions,
        SqlItemRegistration,
    )
    from nora.memory import wire
    from nora.web.api import register_web_routes
    from tests.doctrine_helpers import build_test_doctrine_store

    forgotten = "portal-forgotten-dm"
    inaccessible = "portal-inaccessible-message"
    deleted = "portal-deleted-message"
    expired = "portal-expired-source"
    claim = "portal-visible-claim"
    await scenario.item(forgotten, "Generated DM to forget", room=DM, dm=True, person=OTHER,
                        exposure="external")
    if visible_dm:
        await scenario.item("portal-other-visible-dm", room=DM, dm=True)
    await scenario.item(inaccessible, room=OTHER_ROOM, exposure="external")
    viewer_room = DM if viewer_in_origin else ROOM
    await scenario.item(deleted, "Generated removed body", room=viewer_room, exposure="external")
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=expired, unit=UNIT, kind="item"))
        parent_id = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == deleted,
        ))
        marker = await registration.planes(
            conn, MESSAGE_DELETE, unit=UNIT, occurred_at=AT, identities=(OTHER,),
            room=f"signal:{viewer_room}",
        )
        await conn.execute(sa.insert(MESSAGE_DELETE).values(
            message_id=parent_id, sender_id="generated-sender", ts=int(AT.timestamp() * 1000),
            **marker,
        ))
    await scenario.claim(
        claim, identities=[PERSON], origin_room=f"signal:{DM}", exposure="external",
    )
    for cited in (forgotten, inaccessible, deleted, expired):
        await write_edge(scenario, claim, cited, "cites")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(
            REGISTRY.c.id == expired, REGISTRY.c.unit == UNIT,
        ).values(state="tombstoned", tombstoned_at=AT, content_hash="generated-retained-hash"))

    app = web.Application()
    register_web_routes(
        app, store=SqlRecordStore(scenario.engine), persons=scenario.persons, started_at=0.0,
        presence=None, presence_circles=(), skills_dir=tmp_path,
        doctrine_store=build_test_doctrine_store(),
        profile=wire.subject_claims(scenario.engine).read,
        profile_scopes_of=lambda _: ((UNIT, "generated-workspace"),),
        rooms_of=lambda _: frozenset({("signal", viewer_room)}),
    )
    client = await aiohttp_client(app)

    async def visible_line():
        response = await client.get("/app/v1/memory", params={"personId": PERSON})
        assert response.status == 200
        [account] = await response.json()
        [line] = account["lines"]
        assert line["id"] == claim
        return line

    before = await visible_line()
    assert before["origin"] == (f"signal:{DM}" if viewer_in_origin else "direct message")
    before_refs = {entry["ref"]: entry for entry in before["evidence"]}
    assert set(before_refs) == {forgotten, inaccessible, deleted, expired}
    for ref in (inaccessible, deleted, expired):
        assert before_refs[ref] == {"ref": ref, "kind": "unknown"}
    await wire.memory_intake(scenario.engine, registration).forget(
        unit=UNIT, author=OTHER, targets=(forgotten, marker["graph_id"]), at=AT,
    )

    after = await visible_line()
    retained = [entry for entry in before["evidence"] if entry["ref"] != forgotten]
    assert (after["origin"], after["evidence"]) == (after_origin, retained)
    assert forgotten not in str(after) and "Generated DM to forget" not in str(after)
    assert marker["graph_id"] not in str(after) and "Generated removed body" not in str(after)


async def test_portal_subject_page_withholds_internal_and_operator_claims(scenario):
    from nora.agent.egress import scan_reply
    from nora.memory import wire
    from nora.web.memory import build_memory_payload

    for exposure in ("external", "internal", "operator"):
        await scenario.claim(f"{exposure}-claim", identities=[PERSON], exposure=exposure)
    [account] = await build_memory_payload(
        persons=scenario.persons, person_id=PERSON, screen=scan_reply,
        profile=wire.subject_claims(scenario.engine).read,
        profile_scopes_of=lambda _: ((UNIT, "generated-workspace"),),
        rooms_of=lambda _: frozenset({("signal", ROOM)}),
    )
    assert [line["id"] for line in account["lines"]] == ["external-claim"]


async def test_portal_subject_page_withholds_a_claim_that_excludes_its_viewer(scenario):
    from nora.agent.egress import scan_reply
    from nora.memory import wire
    from nora.web.memory import build_memory_payload

    await scenario.claim("visible-claim", identities=[PERSON], exposure="external")
    await scenario.claim("excluding-claim", identities=[PERSON], exposure="external",
                         excluded_identities=[PERSON])
    [account] = await build_memory_payload(
        persons=scenario.persons, person_id=PERSON, screen=scan_reply,
        profile=wire.subject_claims(scenario.engine).read,
        profile_scopes_of=lambda _: ((UNIT, "generated-workspace"),),
        rooms_of=lambda _: frozenset({("signal", ROOM)}),
    )
    assert [line["id"] for line in account["lines"]] == ["visible-claim"]


async def test_portal_guess_verdict_uses_only_a_visible_grade_for_the_same_subject(scenario):
    from nora.memory import wire

    for guess in ("own-graded-guess", "other-graded-guess"):
        await scenario.claim(guess, part="guess", identities=[PERSON], prediction="Observed later",
                             window_end=AT, exposure="external")
    await scenario.claim("own-grade", part="grade", identities=[PERSON], grade="confirmed",
                         exposure="external")
    await scenario.claim("other-grade", part="grade", identities=[OTHER], grade="refuted",
                         exposure="external")
    await write_edge(scenario, "own-grade", "own-graded-guess", "grades")
    await write_edge(scenario, "other-grade", "other-graded-guess", "grades")

    claims = await wire.subject_claims(scenario.engine).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}),
    )
    assert {claim["id"]: claim["grade"] for claim in claims} == {
        "own-graded-guess": "confirmed", "other-graded-guess": None, "own-grade": "confirmed",
    }


async def test_profile_snapshot_keeps_visible_graph_heads_in_the_requested_room(scenario):
    from nora.memory import wire

    origin = f"signal:{ROOM}"
    await scenario.claim("profile-kept", exposure="external", origin_room=origin)
    await scenario.claim("profile-replaced", exposure="external", origin_room=origin,
                         state="superseded")
    await scenario.claim("profile-internal", exposure="internal", origin_room=origin)
    await scenario.claim("profile-other-room", exposure="external",
                         origin_room=f"signal:{OTHER_ROOM}")
    await scenario.claim("profile-excluded", exposure="external", origin_room=origin,
                         excluded_identities=[PERSON])
    async with scenario.engine.connect() as conn:
        [head] = await wire.profile_snapshot(conn, unit=UNIT, rooms=(origin,))
        assert head["id"] == "profile-kept"
        assert set(head) == set(wire.PROFILE_METADATA)


async def test_a_wake_reads_every_room_of_its_unit(scenario):
    for key, room in (("first-room-message", ROOM), ("second-room-message", OTHER_ROOM)):
        await scenario.item(key, room=room)
    result = await scenario.service().retrieve(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True),
        RetrievalAnchors(graph_ids=("first-room-message", "second-room-message")), BOUNDS)
    assert {row.graph_id for row in result.rows} == {"first-room-message", "second-room-message"}


async def test_a_unit_read_shows_where_a_post_was_taken(scenario):
    scenario.policy = Policy(tuple(
        replace(room, location=False) for room in scenario.policy.rooms()
    ))
    await scenario.social("tagged-post", PERSON, location="Generated Pier")

    async def content(room):
        result = await scenario.service().retrieve(room, references("tagged-post"), BOUNDS)
        (row,) = result.rows
        return row.content

    unit = await content(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
    assert unit["location"] == "Generated Pier"
    assert "location" not in await content(READ)


async def test_a_unit_read_never_opens_a_direct_room(scenario):
    await scenario.item("fixture-group")
    await scenario.item("fixture-foreign", unit="another-unit")
    await scenario.item("fixture-direct", room=DM, dm=True, person=OTHER)
    await scenario.item("fixture-unplaced", room="unplaced-fixture")
    await scenario.item("fixture-operator", exposure="operator")
    await scenario.exchange("fixture-direct-exchange", room=DM, dm=True, person=OTHER)
    await scenario.claim("fixture-removed", state="hidden")
    await scenario.inferred_claim("fixture-derived", "fixture-direct")
    await scenario.social("fixture-opted-out", OTHER)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
    refs = "group direct direct-exchange unplaced operator removed derived foreign opted-out"
    result = await scenario.service().retrieve(
        ReadingRoom("", "", expected_unit=UNIT, whole_unit=True),
        references(*(f"fixture-{ref}" for ref in refs.split())), BOUNDS)
    assert {row.graph_id for row in result.rows} == {"fixture-group", "fixture-derived"}


async def test_a_settled_intention_keeps_its_scope(scenario):
    from nora.memory.domain.pass_inputs import AnchorItem, CalledInput
    from tests.infra.test_pass_anchors import NOW, SCOPE
    from tests.infra.test_pass_assembly import _assembler
    from tests.infra.test_situation_staleness import intention

    for key, fields in (
        ("settled-visible", {}),
        ("settled-excluded", {"excluded_identities": [PERSON]}),
        ("settled-private", {"origin_room": DM, "exposure": "operator"}),
    ):
        await intention(scenario, key, state="ended", ending="dropped", ended_at=AT, **fields)
    result = await _assembler(scenario).assemble(
        "called", CalledInput(AnchorItem(None, "")), (), SCOPE, NOW,
    )
    assert "settled-visible" in result.shown
    assert not result.shown & {"settled-excluded", "settled-private"}

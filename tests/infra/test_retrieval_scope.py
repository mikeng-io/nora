"""Read the SQL scope through the area's ordinary retrieval service."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_DNS, uuid5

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
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGES, SOCIAL_ITEM
from nora.memory.app.admission import Stored
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, Scope
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors, RetrievalBounds
from nora.memory.wire import admission, retrieval
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.query_embedder import FakeQueryEmbedder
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
#: What a row made from words in `ROOM` carries.
SPOKEN = Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json()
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
        person: str = PERSON, at: datetime = AT, platform: str = "signal", **fields,
    ) -> None:
        token = str(uuid5(NAMESPACE_DNS, graph_id))
        # Received when sent: an as-of read leaves out what arrived after its instant.
        fields.setdefault("created_at", at.isoformat())
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=unit, kind="item"))
            await conn.execute(sa.insert(MESSAGES).values(
                graph_id=graph_id, unit=unit, platform=platform, conversation_id=room,
                conversation_type="dm" if dm else "group",
                origin_room=fields.pop("origin_room", room),
                sender_id=token, ts=int(at.timestamp() * 1000), occurred_at=at,
                asserted_at=at, valid_from=at, person_id=person, identities=[person], body=body,
                **fields,
            ))

    async def exchange(
        self, graph_id: str, body: str = "Generated observation", *,
        unit: str = UNIT, room: str = ROOM, dm: bool = False,
        person: str = PERSON, at: datetime = AT, platform: str = "signal", **fields,
    ) -> str:
        """Seed one live exchange and the delivered message it cites."""
        message_id = f"{graph_id}-message"
        await self.item(
            message_id, body, unit=unit, room=room, dm=dm, person=person, at=at,
            platform=platform, **fields,
        )
        async with self.engine.begin() as conn:
            native, ts = (await conn.execute(sa.select(MESSAGES.c.id, MESSAGES.c.ts).where(
                MESSAGES.c.unit == unit, MESSAGES.c.graph_id == message_id,
            ))).one()
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=unit, kind="aggregate", table_name="graph_exchange",
            ))
            await conn.execute(sa.insert(GRAPH_EXCHANGE).values(
                graph_id=graph_id, unit=unit, platform=platform, conversation_id=room,
                first_ts=ts, first_id=native, last_ts=ts, last_id=native,
                text=f"{fields.get('sender_name') or 'Unknown'}: {body}", members=[message_id],
                kind="aggregate", basis="computed", writer="fixture",
                origin_room=fields.get("origin_room", room),
                identities=[person],
                lineage=fields.get(
                    "lineage", Lineage.of({ROW: (message(f"{platform}:{room}"),)}).to_json(),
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
            "asserted_at": AT, "name": graph_id,
            **({} if fields.get("pointer_kind") else {"lineage": SPOKEN}), **fields,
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
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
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


async def write_edge(
    scenario: Scenario, source: str, target: str, kind: str, **fields,
) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:{kind}:{source}:{target}", "unit": UNIT, "kind": "edge",
        "basis": "computed", "state": "live", "exposure": "internal", "writer": "fixture",
        "type": kind, "src_id": source, "dst_id": target, "asserted_at": AT, **fields,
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


async def test_dm_raw_item_is_visible_only_in_its_dm(scenario) -> None:
    await scenario.item("dm-evidence", room=DM, dm=True, person=OTHER)
    svc = scenario.service()
    denied = await svc.retrieve(READ, references("dm-evidence"), BOUNDS)
    assert denied.status == "nothing_found"
    allowed = await svc.retrieve(ReadingRoom("signal", DM), references("dm-evidence"), BOUNDS)
    assert [row.graph_id for row in allowed.rows] == ["dm-evidence"]


async def test_words_said_in_private_stay_so_when_their_address_is_nobodys_now(scenario) -> None:
    await scenario.item("once-private", room=ROOM, dm=True)
    await scenario.item("spoken")
    result = await scenario.service().retrieve(
        READ, references("once-private", "spoken"), BOUNDS)
    assert [row.graph_id for row in result.rows] == ["spoken"]


async def test_a_claim_from_a_dm_stays_in_that_dm(scenario) -> None:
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
    assert result.status == "nothing_found" and not result.rows
    direct = await scenario.service().retrieve(
        ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))),
        references("dm-claim", "mixed-dm-claim"), BOUNDS,
    )
    assert [row.graph_id for row in direct.rows if row.kind == "claim"] == ["dm-claim"]


async def test_a_claim_names_every_room_its_lineage_reached(scenario) -> None:
    lineage = Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json()
    await scenario.claim("null-origin", origin_room=None, lineage=lineage, exposure="external")
    await scenario.claim("group-origin", origin_room=f"signal:{OTHER_ROOM}", lineage=lineage,
                         exposure="external")
    result = await scenario.service().retrieve(
        ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER}))),
        references("null-origin", "group-origin"), BOUNDS,
    )
    assert {row.graph_id: row.source_rooms for row in result.rows} == {
        "null-origin": frozenset({f"signal:{DM}"}),
        "group-origin": frozenset({f"signal:{DM}", f"signal:{OTHER_ROOM}"}),
    }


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
    rooms = (ROOM, subset.primary_id, OTHER_ROOM)
    for room in rooms:
        await scenario.claim(f"of-{room}", origin_room=f"signal:{room}")
    request = references("from-speech", *(f"of-{room}" for room in rooms))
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
        shown = {row.graph_id for row in result.rows}
        assert f"of-{room}" in shown and ("from-speech" in shown) is allowed
        # What was written in a room follows its people, a label or none.
        assert (f"of-{ROOM}" in shown) is allowed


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
    await scenario.claim("control-there", origin_room=OTHER_ROOM)
    request = references("limited-claim", "control", "control-there")
    service = scenario.service()
    bounds = replace(BOUNDS, depth=0)
    allowed = await service.retrieve(READ, request, bounds)
    assert allowed.status in ("ok", "partial") and allowed.cause is None, allowed.cause
    assert {"limited-claim", "control"} <= {row.graph_id for row in allowed.rows}
    other_live = LiveRoom(frozenset({PERSON if is_location else OTHER}))
    denied = await service.retrieve(ReadingRoom("signal", OTHER_ROOM, other_live), request, bounds)
    there = {row.graph_id for row in denied.rows}
    # A post is the unit's. What was said of one stays with its room, and where somebody was is
    # told only where location is on.
    assert "control-there" in there and ("limited-claim" in there) is (source == "post")
    if source in ("post", "nested-post"):
        scenario.persons = replace(scenario.persons, _social_off=frozenset({PERSON}))
        opted_out = await scenario.service().retrieve(READ, request, bounds)
        shown = {row.graph_id for row in opted_out.rows}
        assert "control" in shown and "limited-claim" not in shown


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
                             exposure="operator")
    keep = [f"inside-{i}" for i in range(5)]
    for i, key in enumerate(keep):
        await scenario.claim(key, content={"text": f"{term} fixture extra context {i}"})
    bounds = RetrievalBounds(1, 3, 5, BOUNDS.since, BOUNDS.until)
    result = await scenario.service().retrieve(READ, RetrievalAnchors(query=term), bounds)
    assert result.status == "ok"
    assert {row.graph_id for row in result.rows} == set(keep)


async def test_words_of_closed_rooms_take_no_place_in_a_search(scenario, monkeypatch) -> None:
    """What is said names no source of its own, only the room; an entity may just name one."""
    monkeypatch.setattr("nora.memory.adapters.query_engine_search.LEXICAL_SCOPE_ROWS", 6)
    term = "Lantern celebration"
    await scenario.exchange("here", term)
    await scenario.entity("names-it", name=term, pointer_kind="room", pointer_ref=OTHER_ROOM,
                          origin_room=OTHER_ROOM)
    for i in range(8):
        await scenario.exchange(f"elsewhere-{i}", term, room=OTHER_ROOM, person=OTHER,
                                at=AT + timedelta(minutes=i + 1), lineage={})
    result = await scenario.service().retrieve(READ, RetrievalAnchors(query=term), BOUNDS)
    assert result.status == "ok", result
    assert {"here", "names-it"} <= {row.graph_id for row in result.rows}
    assert not any(row.graph_id.startswith("elsewhere") for row in result.rows)


async def test_exact_words_are_looked_for_in_every_room_the_readers_are_in(scenario) -> None:
    """A search that looked in one room and said that it was complete told of nothing."""
    await scenario.exchange("said-there", "The brass lantern", room=OTHER_ROOM, person=OTHER,
                            lineage=[["message", None, f"signal:{OTHER_ROOM}"]])
    await scenario.exchange("said-elsewhere", "The brass lantern", person=PERSON)
    chat = ReadingRoom("signal", DM, LiveRoom(frozenset({OTHER})))
    service = scenario.service()

    async def found(kind, **limit) -> set[str]:
        asked = RetrievalAnchors(exact_terms=("brass lantern",), kind=kind, **limit)
        result = await service.search(chat, asked, replace(BOUNDS, depth=0), concerns=frozenset(),
                                      as_of=None, already_shown=frozenset(), now=AT)
        return {row.graph_id for row in result.rows}

    for kind, row in ((None, "said-there"), ("message", "said-there-message")):
        assert await found(kind) == {row}
        assert not await found(kind, this_room=True)


async def test_an_exact_stay_label_is_found_through_the_stay_with_complete_coverage(
    scenario,
) -> None:
    from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_STAYS, ROLLUP_BUILD

    scenario.policy = Policy(tuple(
        replace(room, location=True) for room in scenario.policy.rooms()))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),
    ))
    whose = Lineage.of({ROW: (LineageEntry(PRESENCE, PERSON),)}).to_json()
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
            last_seen_ts=int(AT.timestamp() * 1000), build_id=build, build_lineage=whose,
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
            build_id=build, build_lineage=whose, graph_id=stay_id, unit=UNIT,
            identities=[PERSON], occurred_at=AT, asserted_at=AT, valid_from=AT, valid_to=AT,
        ))

    result = await scenario.service().search(
        READ, RetrievalAnchors(exact_terms=(label,)), BOUNDS,
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=AT,
    )
    assert result.status == "ok" and result.coverage == "complete"
    assert result.match_count == 1 and [row.graph_id for row in result.rows] == [stay_id]


async def test_portal_keeps_the_own_claim_but_never_shows_dm_evidence_to_a_nonmember(scenario):
    from nora.memory import wire

    origin = f"signal:{DM}"
    private = "generated-private-item"
    deleted = "generated-deleted-item"
    forgotten = "generated-forgotten-item"
    await scenario.item(private, "generated earlier private DM body", room=DM, dm=True,
                        person=OTHER, exposure="external")
    restricted = {
        "generated-internal-item": {"exposure": "internal"},
        deleted: {"exposure": "external"},
        forgotten: {"exposure": "external"},
    }
    for ref, options in restricted.items():
        await scenario.item(ref, f"body of {ref}", room=DM, dm=True, person=OTHER, **options)
    await scenario.claim("own-derived-claim", identities=[OTHER], origin_room=origin,
                         exposure="external",
                         lineage=Lineage.of({ROW: (message(origin),)}).to_json())
    await scenario.claim("other-dm-about-person", identities=[PERSON], origin_room=origin,
                         exposure="external",
                         lineage=Lineage.of({ROW: (message(origin),)}).to_json())
    await scenario.claim("withdrawn-own", identities=[OTHER], state="hidden", origin_room=origin,
                         exposure="external")
    await scenario.claim("own-claim-in-another-unit", unit="another-unit", identities=[OTHER],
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
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    read = wire.subject_claims(scenario.engine, access=access).read
    assert await read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", DM)})) == ()
    [claim] = await read(
        unit=UNIT, viewer=OTHER, viewer_rooms=frozenset({("discord", DM), ("signal", ROOM)}))
    assert (claim["id"], claim["content"], claim["origin_room"]) == (
        "own-derived-claim", "own-derived-claim", "direct message",
    )
    bare = {
        ref: {"ref": ref, "kind": "unknown"}
        for ref in (private, *restricted) if ref != forgotten
    }
    assert {entry["ref"]: entry for entry in claim["evidence"]} == bare
    [same_room] = await read(
        unit=UNIT, viewer=OTHER, viewer_rooms=frozenset({("signal", DM)}))
    assert same_room["origin_room"] == origin
    by_ref = {entry["ref"]: entry for entry in same_room["evidence"]}
    evidence = by_ref.pop(private)
    del bare[private]
    assert by_ref == bare
    assert evidence["text"] == "generated private DM body"
    assert evidence["person_id"] == OTHER


@pytest.mark.parametrize(
    ("origin_room", "viewer", "viewer_in_origin", "visible_dm", "after_origin"),
    [
        (OTHER_ROOM, PERSON, False, False, "private room"),
        (DM, OTHER, False, True, "direct message"),
        (DM, OTHER, True, False, f"signal:{DM}"),
    ],
)
async def test_portal_memory_omits_revoked_citations_and_uses_visible_origin(
    scenario, origin_room, viewer, viewer_in_origin, visible_dm, after_origin,
):
    from nora.infra.sql.item_registration import (
        RegistrationScope,
        RuntimeRevisions,
        SqlItemRegistration,
    )
    from nora.memory import wire

    forgotten = "portal-forgotten-dm"
    inaccessible = "portal-inaccessible-message"
    deleted = "portal-deleted-message"
    expired = "portal-expired-source"
    claim = "portal-visible-claim"
    is_dm = origin_room == DM
    await scenario.item(forgotten, "Generated DM to forget", room=origin_room, dm=is_dm,
                        person=OTHER, exposure="external")
    if visible_dm:
        await scenario.item("portal-other-visible-dm", room=DM, dm=True, person=OTHER)
    await scenario.item(inaccessible, room=OTHER_ROOM, exposure="external")
    viewer_room = origin_room if viewer_in_origin else ROOM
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
        claim, identities=[viewer], origin_room=f"signal:{origin_room}", exposure="external",
    )
    for cited in (forgotten, inaccessible, deleted, expired):
        await write_edge(scenario, claim, cited, "cites")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(
            REGISTRY.c.id == expired, REGISTRY.c.unit == UNIT,
        ).values(state="tombstoned", tombstoned_at=AT, content_hash="generated-retained-hash"))

    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    claims = wire.subject_claims(scenario.engine, access=access)

    async def visible_line():
        [line] = await claims.read(
            unit=UNIT, viewer=viewer, viewer_rooms=frozenset({("signal", viewer_room)}))
        assert line["id"] == claim
        return line

    before = await visible_line()
    assert before["origin_room"] == (f"signal:{origin_room}" if viewer_in_origin else after_origin)
    before_refs = {entry["ref"]: entry for entry in before["evidence"]}
    assert set(before_refs) == {forgotten, inaccessible, deleted, expired}
    for ref in (inaccessible, deleted, expired):
        assert before_refs[ref] == {"ref": ref, "kind": "unknown"}
    await wire.memory_intake(scenario.engine, registration).forget(
        unit=UNIT, author=OTHER, targets=(forgotten, marker["graph_id"]), at=AT,
    )

    after = await visible_line()
    retained = [entry for entry in before["evidence"] if entry["ref"] != forgotten]
    assert (after["origin_room"], tuple(after["evidence"])) == (after_origin, tuple(retained))
    assert forgotten not in str(after) and "Generated DM to forget" not in str(after)
    assert marker["graph_id"] not in str(after) and "Generated removed body" not in str(after)


async def test_portal_subject_page_withholds_internal_and_operator_claims(scenario):
    from nora.memory import wire

    for exposure in ("external", "internal", "operator"):
        await scenario.claim(f"{exposure}-claim", identities=[PERSON], exposure=exposure,
                             origin_room=f"signal:{ROOM}")
    claims = await wire.subject_claims(scenario.engine).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}))
    assert [claim["id"] for claim in claims] == ["external-claim"]


async def test_portal_guess_verdict_uses_only_a_visible_grade_for_the_same_subject(scenario):
    from nora.memory import wire

    origin = f"signal:{ROOM}"
    for guess in ("own-graded-guess", "other-graded-guess"):
        await scenario.claim(guess, part="guess", identities=[PERSON], prediction="Observed later",
                             window_end=AT, exposure="external", origin_room=origin)
    await scenario.claim("own-grade", part="grade", identities=[PERSON], grade="confirmed",
                         exposure="external", origin_room=origin)
    await scenario.claim("other-grade", part="grade", identities=[OTHER], grade="refuted",
                         exposure="external", origin_room=origin)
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
    async with scenario.engine.connect() as conn:
        [head] = await wire.profile_snapshot(conn, unit=UNIT, rooms=(origin,))
        assert head["id"] == "profile-kept"
        assert set(head) == set(wire.PROFILE_METADATA)


async def test_a_settled_intention_keeps_its_scope(scenario):
    from nora.memory.domain.pass_inputs import AnchorItem, CalledInput
    from tests.infra.test_pass_anchors import NOW, SCOPE
    from tests.infra.test_pass_assembly import _assembler
    from tests.infra.test_situation_staleness import intention

    for key, fields in (
        ("settled-visible", {}),
        ("settled-private", {"origin_room": DM, "exposure": "operator"}),
    ):
        await intention(scenario, key, state="ended", ending="dropped", ended_at=AT, **fields)
    result = await _assembler(scenario).assemble(
        "called", CalledInput(AnchorItem(None, "")), (), SCOPE, NOW,
    )
    assert "settled-visible" in result.shown
    assert "settled-private" not in result.shown

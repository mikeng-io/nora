"""Exercise gathering anchors and their rows in a scripted wake."""

from dataclasses import replace
from datetime import timedelta
from itertools import permutations

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    MEDIA_ITEM,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.graph_revocation_schema import GRAPH_AGGREGATE_REVOCATION
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.presence_events import cite_colocation_events, cite_episode_events
from nora.infra.sql.schema import (
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    ROLLUP_OUTING,
    SOCIAL_ITEM,
)
from nora.memory import WakeClaim, WakeClosed
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_propose import claim_payload
from tests.infra.test_media_items import blob, visual_message
from tests.infra.test_pass_anchors import NOW, pointers, reader
from tests.infra.test_presence_places_read import place
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    PERSON,
    READ,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN
from tests.infra.test_wake_runner import (
    WakeModel,
    _prompt_blocks,
    _stored_message,
    claim,
    observation,
    runner,
)


def _presence_lineage(people):
    return Lineage.of({ROW: tuple(LineageEntry(PRESENCE, person) for person in people)}).to_json()


async def _gathering_build(scenario, *, status="current"):
    async with scenario.engine.begin() as conn:
        return await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status=status,
        ).returning(ROLLUP_BUILD.c.id))


async def _gathering_spans(scenario, build, key, people, start, end=None, *, home=False, unit=UNIT):
    start_ms = int(start.timestamp() * 1000)
    end_ms = int((end or start).timestamp() * 1000)
    stays = tuple(f"{key}-stay-{i}" for i in range(len(people)))
    lineage = _presence_lineage(people)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": id_, "unit": unit, "kind": "aggregate", "table_name": table.name}
            for table, ids in ((PRESENCE_STAYS, stays), (ROLLUP_COLOCATION, (key,))) for id_ in ids
        ])
        await conn.execute(sa.insert(PRESENCE_STAYS), [
            {"graph_id": id_, "subject_id": person, "person_id": person, "identities": [person],
             "unit": unit, "circle_id": "fixture-circle", "started_ts": start_ms,
             "ended_ts": end_ms,
             "lat": 1.0, "lng": 2.0, "radius_m": 5.0, "fix_count": 3, "build_id": build,
             "build_lineage": _presence_lineage((person,)), "occurred_at": start,
             "asserted_at": start, "valid_from": start, "valid_to": end}
            for id_, person in zip(stays, people, strict=True)
        ])
        await conn.execute(sa.insert(ROLLUP_COLOCATION).values(
            graph_id=key, unit=unit, persons=list(people), build_id=build, build_lineage=lineage,
            lat=1.0, lng=2.0, radius_m=5.0, stay_count=len(people), place_label=key,
            at_home_of=[people[0]] if home else [], open=int(end is None), occurred_at=start,
            asserted_at=start, valid_from=start, valid_to=end or start, valid_from_ms=start_ms,
            valid_to_ms=end_ms, as_of_ms=end_ms,
        ))
    return stays


async def _taken_back_stay(scenario):
    """A real stay of the current build, one of whose inputs was taken back since."""
    build = await _gathering_build(scenario)
    key, = await _gathering_spans(
        scenario, build, "walk", (PERSON,), AT - timedelta(hours=1), AT)
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(
            sa.select(PRESENCE_STAYS.c.id).where(PRESENCE_STAYS.c.graph_id == key))
        await conn.execute(sa.insert(GRAPH_AGGREGATE_REVOCATION).values(
            unit=UNIT, family="presence_stays", native_key=str(native),
            build_id=build, revoked_at=AT, restored=False,
        ))
    return key


async def _gathering_post(scenario, key, at=AT):
    await scenario.social(key, PERSON)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(SOCIAL_ITEM).where(SOCIAL_ITEM.c.graph_id == key).values(
            source_kind="story_frame", caption="Generated gathering story",
            taken_at=at, seen_at=at, occurred_at=at, asserted_at=at,
            expires_at=at + timedelta(hours=24),
        ))
    return GraphStimulus(UNIT, "new_item", key, at, "social_item", identity=PERSON)


async def _trip(scenario, build, key, start, end, *, person=PERSON, unit=UNIT):
    lineage = _presence_lineage((person,))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=unit, kind="aggregate", table_name=PRESENCE_TRIPS.name,
        ))
        await conn.execute(sa.insert(PRESENCE_TRIPS).values(
            graph_id=key, unit=unit, subject_id=person, person_id=person, identities=[person],
            lineage=lineage, build_lineage=lineage, circle_id="fixture-circle",
            started_ts=int(start.timestamp() * 1000), ended_ts=int(end.timestamp() * 1000),
            distance_m=800, avg_speed_kmh=5, fix_count=3, build_id=build,
            occurred_at=start, asserted_at=end, valid_from=start, valid_to=end,
        ))
    return key


async def test_a_photo_brings_the_preceding_trip_and_its_places(scenario):
    await pointers(scenario)
    build = await _gathering_build(scenario)
    start, end = AT - timedelta(minutes=40), AT - timedelta(minutes=20)
    before = start - timedelta(minutes=5)
    after = end + timedelta(minutes=5)
    [departure] = await _gathering_spans(
        scenario, build, "generated-origin", (PERSON,), before - timedelta(minutes=30), before,
    )
    arrival, _ = await _gathering_spans(
        scenario, build, "generated-destination", (PERSON, OTHER), after, AT,
    )
    trip = await _trip(scenario, build, "generated-trip", start, end)
    await _trip(scenario, build, "unrelated-trip", start, end, person=OTHER)
    old_build = await _gathering_build(scenario, status="superseded")
    await _trip(scenario, old_build, "obsolete-trip", start, end)
    outing = "generated-between-stays-outing"
    async with scenario.engine.begin() as conn:
        for key, address in ((departure, "Generated Maple Pier"), (arrival, "Generated Quarry")):
            await conn.execute(sa.update(PRESENCE_STAYS).where(
                PRESENCE_STAYS.c.graph_id == key,
            ).values(address=address, lineage=_presence_lineage((PERSON,))))
        await conn.execute(sa.insert(REGISTRY).values(
            id=outing, unit=UNIT, kind="aggregate", table_name=ROLLUP_OUTING.name,
        ))
        await conn.execute(sa.insert(ROLLUP_OUTING).values(
            graph_id=outing, unit=UNIT, persons=[PERSON, OTHER], build_id=build,
            build_lineage=_presence_lineage((PERSON, OTHER)), lat=1.0, lng=2.0,
            valid_from_ms=int(after.timestamp() * 1000), valid_to_ms=int(AT.timestamp() * 1000),
            as_of_ms=int(AT.timestamp() * 1000), occurred_at=after, asserted_at=after,
            valid_from=after, valid_to=AT, place_label="Generated outing",
        ))
        message = await visual_message(conn, "fixture-trip-photo", at=AT, stimulus=None)
        await write_media_items(conn, message, (blob("fixture-trip-photo"),))
        photo = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id))
    assert photo is not None
    model = WakeModel([])
    picture = replace(observation(photo), source="media_item")
    assert await runner(scenario, model).run(claim(picture)) == WakeClosed()
    related = _prompt_blocks(model).findtext("connected_records") or ""
    lines = related.splitlines()
    trip_line = next(line for line in lines if f"[{trip}]" in line)
    assert "Do not share" in trip_line
    assert f"[{outing}]" in related
    assert "unrelated-trip" not in related and "obsolete-trip" not in related
    for stay, address in ((departure, "Generated Maple Pier"), (arrival, "Generated Quarry")):
        stay_line = next(line for line in lines if f"[{stay}]" in line)
        assert f"Stay at {address}" in stay_line
        assert address not in trip_line

    scope = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
    service = scenario.service()
    for kind, expected in (("trip", ()), ("stay", (departure,))):
        result = await service.search(
            scope, RetrievalAnchors(exact_terms=("Generated Maple Pier",), kind=kind),
            replace(BOUNDS, depth=0), concerns=frozenset(), as_of=None,
            already_shown=frozenset(), now=AT,
        )
        assert result.coverage == "complete"
        assert tuple(row.graph_id for row in result.rows) == expected


async def test_a_post_brings_the_gathering_it_belongs_to(scenario):
    await pointers(scenario)
    await scenario.social("generated-peer-post", OTHER)
    await write_edge(scenario, "generated-peer-post", "person-other", "about")
    build = await _gathering_build(scenario)
    people = (PERSON, OTHER)
    home = AT - timedelta(minutes=20)
    dinner = AT - timedelta(hours=4)
    earlier = AT - timedelta(days=4)
    for key, start, end in (
        ("home", home, None), ("dinner", dinner, dinner + timedelta(hours=1)),
        ("earlier", earlier, earlier + timedelta(hours=1)),
        ("fourth", AT - timedelta(days=7), AT - timedelta(days=7) + timedelta(hours=1)),
        ("future", AT + timedelta(minutes=5), None),
    ):
        await _gathering_spans(scenario, build, key, people, start, end, home=key == "home")
    post = await _gathering_post(scenario, "generated-dinner-post")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(post)) == WakeClosed()
    prompt = _prompt_blocks(model)
    related = prompt.findtext("connected_records") or ""
    for key in ("home", "dinner", "earlier"):
        assert f"[{key}]" in related
        assert f"[{key}-stay-0]" in related
    assert "open since" in related and OTHER in related
    assert "generated-peer-post" in related
    assert "fourth" not in related and "future" not in related
    assert "person-other" not in {block.get("subject_id") for block in prompt.iter("profile")}

    restricted = await reader(scenario).build(
        declaration("wake"), WakeInput((post,)), PassScope(READ, UNIT), NOW,
    )
    assert restricted.cause is None
    assert restricted.anchors.graph_ids == (post.graph_id, "person-here")

    async with scenario.engine.begin() as conn:
        message = await visual_message(conn, "fixture-gathering-photo", at=AT, stimulus=None)
        await write_media_items(conn, message, (blob("fixture-gathering-photo"),))
        photo = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id))
    assert photo is not None
    picture_wake = WakeModel([])
    picture = replace(observation(photo), source="media_item")
    assert await runner(scenario, picture_wake).run(claim(picture)) == WakeClosed()
    records = _prompt_blocks(picture_wake).findtext("connected_records") or ""
    assert "[dinner]" in records

    # More than 80 exact seeds, with room to retain all posts and Standing.
    posts = [post]
    for i in range(13):
        at = AT - timedelta(days=10 + i)
        posts.append(await _gathering_post(scenario, f"generated-post-{i:02}", at))
        for j in range(3):
            start = at - timedelta(hours=j + 1)
            await _gathering_spans(scenario, build, f"bound-{i}-{j}", people, start, start)
    await intention(scenario, "generated-standing", origin_room=ORIGIN)
    crowded = WakeModel([])
    assert await runner(scenario, crowded).run(claim(*posts)) == WakeClosed()
    packed = _prompt_blocks(crowded)
    assert {item.text.split()[0] for item in packed.findall("changes/item")} == {
        f"[{stimulus.graph_id}]" for stimulus in posts
    }
    assert "generated-standing" in (packed.findtext("intentions_and_situations") or "")
    assert "rows" in packed.find("connected_records").get("limit", "")


async def _gathering_changes(scenario, build, people, start, at, event):
    start_ms, at_ms = int(start.timestamp() * 1000), int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        for n, person in enumerate(people):
            key = f"generated-{event}-{n}"
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="item", table_name=PRESENCE_EVENT.name,
            ))
            await conn.execute(sa.insert(PRESENCE_EVENT).values(
                graph_id=key, unit=UNIT, subject_id=person, person_id=person, identities=[person],
                lineage=_presence_lineage((person,)), circle_id="fixture-circle", event=event,
                episode_ts=start_ms, at_ts=at_ms, source_healthy=True, proof_from_ts=at_ms,
                proof_to_ts=at_ms, occurred_at=at, asserted_at=at,
            ))
            await cite_episode_events(conn, PRESENCE_STAYS, build=build, subject=person,
                                      starts=(start_ms,))
        await cite_colocation_events(conn, build=build, unit=UNIT)
    return tuple(GraphStimulus(UNIT, "presence_change", f"generated-{event}-{n}", at,
                               PRESENCE_EVENT.name, identity=person)
                 for n, person in enumerate(people))


@pytest.mark.parametrize("order", tuple(permutations(("stay_began", "story", "stay_ended"))))
@pytest.mark.parametrize("write_claim", [False, True])
async def test_a_gathering_is_whole_in_any_order(scenario, order, write_claim):
    silent = "fixture-silent-member"
    scenario.persons = replace(scenario.persons, by_person={
        **scenario.persons.by_person, silent: PersonRef(silent, "Fixture silent reader"),
    })
    await pointers(scenario)
    await scenario.entity("person-silent", pointer_kind="identity", pointer_ref=silent)
    start, end = AT - timedelta(minutes=30), AT + timedelta(minutes=30)
    await _stored_message(scenario, "generated-plan", "Meet at the generated pier.",
                          at=start - timedelta(minutes=10))
    await write_edge(scenario, "generated-plan", "person-here", "about")
    people = (PERSON, OTHER, silent)
    build = await _gathering_build(scenario)
    gathering = "generated-pier-gathering"
    stays = await _gathering_spans(scenario, build, gathering, people, start, end)
    conclusion = "The fixture members gathered at the pier."
    for i, part in enumerate(order):
        if part == "story":
            changes = (await _gathering_post(scenario, "generated-story"),)
            await write_edge(scenario, "generated-story", "person-here", "about")
        else:
            changes = await _gathering_changes(scenario, build, people, start,
                                               start if part == "stay_began" else end, part)
        # Each departure wakes separately. The last member neither wrote nor posted.
        batches = [(change,) for change in changes] if part == "stay_ended" else [changes]
        for j, batch in enumerate(batches):
            first = i == 0 and j == 0
            turns = [ScriptedTurn(tool_calls=[("graph_propose", {"operations": [claim_payload(
                citations=[gathering], content=conclusion,
            )]})])] if first and write_claim else []
            model = WakeModel(turns)
            # Live admission timestamps the claim on the database clock.
            wake = WakeClaim(GROUP, tuple(batch), await scenario.now(), "settled")
            assert await runner(scenario, model).run(wake) == WakeClosed()
            prompt = model.prompt()
            if first and write_claim:
                async with scenario.engine.connect() as conn:
                    assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
                        EDGE.c.type == "cites", EDGE.c.dst_id == gathering,
                    )) == gathering
            if not first and write_claim:
                assert conclusion in prompt
        if i == len(order) - 1:
            assert "Meet at the generated pier." in prompt
            assert "Generated gathering story" in prompt
            assert all(f"[{key}]" in prompt for key in (*stays, gathering))
    async with scenario.engine.connect() as conn:
        citations = tuple(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.type == "cites", EDGE.c.dst_id == gathering,
        )))
    assert citations == ((gathering,) if write_claim else ())


async def test_a_wake_past_its_row_bound_still_carries_its_peoples_home(scenario):
    await pointers(scenario)
    build = await _gathering_build(scenario)
    await place(scenario, build, "generated-crowded-home", label="Generated crowded home",
                located=True)
    posts = []
    for i in range(14):
        at = AT - timedelta(days=10 + i)
        posts.append(await _gathering_post(scenario, f"generated-crowded-post-{i:02}", at))
        for j in range(3):
            start = at - timedelta(hours=j + 1)
            await _gathering_spans(scenario, build, f"crowd-{i}-{j}", (PERSON, OTHER), start)
    model = WakeModel([])

    assert await runner(scenario, model).run(claim(*posts)) == WakeClosed()

    related = _prompt_blocks(model).find("connected_records")
    assert "rows" in related.get("limit", ""), "the gatherings fill the row bound"
    assert "[generated-crowded-home]" in (related.text or "")

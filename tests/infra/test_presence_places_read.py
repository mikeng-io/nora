"""A presence place reads as whose home or workplace it is, only where its owner may be placed."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, RoomFacts
from nora.infra.sql.cognitive_graph_schema import CLAIM_SUPPORT, REGISTRY
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
)
from nora.memory import WakeClosed
from nora.memory.adapters.graph_row_render import render_graph_rows
from nora.memory.adapters.pass_anchors import SqlPassAnchors
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievedRow
from nora.persons import Life360Membership
from nora.policy import Policy
from tests.infra.test_clock_projection import _held_since, _read
from tests.infra.test_pass_anchors import NOW, pointers, reader
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_runner import WakeModel, _prompt_blocks, claim, runner

ROOM_FACTS = RoomFacts("signal", frozenset({ROOM}), UNIT, None)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def presence(person: str) -> object:
    return Lineage.of({ROW: (LineageEntry(PRESENCE, person),)}).to_json()


def _rooms(scenario, *, together: bool) -> Policy:
    """Location is on in every room; the other room holds both members or OTHER alone."""
    people = frozenset({PERSON, OTHER}) if together else frozenset({OTHER})
    return Policy(tuple(
        replace(room, location=True, persons=people if room.primary_id == OTHER_ROOM
                else room.persons) for room in scenario.policy.rooms()))


def share(scenario) -> None:
    """Both members share where they are, and are in one room together that may tell it."""
    scenario.policy = _rooms(scenario, together=True)
    scenario.persons = replace(scenario.persons, life360=tuple(
        Life360Membership(person, f"generated-{person}", "generated-circle")
        for person in (PERSON, OTHER)))


async def build(scenario) -> int:
    async with scenario.engine.begin() as conn:
        return await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=_ms(AT), detail={},
        ).returning(ROLLUP_BUILD.c.id))


async def place(
    scenario, build_id: int, key: str, *, subject: str = PERSON, kind: str = "home",
    label: str | None = "Generated place label", at: tuple[float, float] = (1.0, 2.0),
    radius: float = 50.0, confidence: float = 0.9, first: datetime = AT, last: datetime = AT,
    whose: str | None = None,
) -> int:
    """A derived place of `subject`, or one that the whereabouts of `whose` made."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="presence_derived_places",
        ))
        return await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=subject, circle_id="generated-circle", lat=at[0], lng=at[1],
            radius_m=radius, source_kind=kind, label=label, place_confidence=confidence,
            first_seen_ts=_ms(first), last_seen_ts=_ms(last), build_id=build_id,
            build_lineage={}, lineage=presence(whose or subject), graph_id=key,
            unit=UNIT, identities=[subject],
            exposure="location", occurred_at=first, asserted_at=last, valid_from=first,
            valid_to=last,
        ).returning(PRESENCE_DERIVED_PLACES.c.id))


async def stay(
    scenario, build_id: int, key: str, *, subject: str = PERSON, place_id: int | None = None,
    at: tuple[float, float] = (1.0, 2.0),
) -> int:
    start = AT - timedelta(hours=1)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind="aggregate", table_name="presence_stays",
        ))
        return await conn.scalar(sa.insert(PRESENCE_STAYS).values(
            subject_id=subject, person_id=subject, circle_id="generated-circle",
            started_ts=_ms(start), ended_ts=_ms(AT), lat=at[0], lng=at[1], radius_m=5.0,
            fix_count=2, place_id=place_id, build_id=build_id, build_lineage={},
            lineage=presence(subject), graph_id=key, unit=UNIT,
            identities=[subject], exposure="location", occurred_at=start, asserted_at=AT,
            valid_from=start, valid_to=AT,
        ).returning(PRESENCE_STAYS.c.id))


def lines(rows: tuple[RetrievedRow, ...]) -> dict[str, str]:
    rendered = render_graph_rows(
        rows, now=AT, reading_room=ROOM_FACTS, dm_rooms=frozenset(),
    )
    return {row.graph_id: line for row, line in zip(rows, rendered.splitlines(), strict=True)}


async def test_a_place_renders_as_its_kind_and_label_and_a_home_as_names_the_read_may_show(
    scenario,
) -> None:
    share(scenario)
    built = await build(scenario)
    await place(scenario, built, "generated-home-place", label="Generated home label")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-together", unit=UNIT, kind="aggregate", table_name="rollup_colocation",
        ))
        await conn.execute(sa.insert(ROLLUP_COLOCATION).values(
            build_id=built, unit=UNIT, build_lineage=presence(PERSON), valid_from_ms=_ms(AT),
            valid_to_ms=_ms(AT), as_of_ms=_ms(AT), persons=[PERSON, OTHER], lat=1.0, lng=2.0,
            radius_m=5.0, place_label="Generated meeting label", stay_count=2,
            at_home_of=[OTHER, "fixture-unnamed-member"], homes_unknown=[],
            graph_id="generated-together", occurred_at=AT, asserted_at=AT, valid_from=AT,
            valid_to=AT,
        ))

    result = await scenario.service().retrieve(
        READ, references("generated-home-place", "generated-together"), BOUNDS,
    )

    assert result.status == "ok", result
    rows = {row.graph_id: row for row in result.rows}
    shown = lines(tuple(rows.values()))
    assert rows["generated-home-place"].content == {
        "kind": "place", "place_kind": "home", "label": "Generated home label",
    }
    assert f"Participant {PERSON}" in shown["generated-home-place"]
    assert "presence_derived_places" not in shown["generated-home-place"]
    assert rows["generated-together"].content["at_home_of"] == [OTHER]
    assert "fixture-unnamed-member" not in shown["generated-together"]


async def test_a_colocation_names_no_home_when_the_read_can_name_no_one(scenario) -> None:
    share(scenario)
    built = await build(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-unnamed-home", unit=UNIT, kind="aggregate",
            table_name="rollup_colocation",
        ))
        await conn.execute(sa.insert(ROLLUP_COLOCATION).values(
            build_id=built, unit=UNIT, build_lineage=presence(PERSON), valid_from_ms=_ms(AT),
            valid_to_ms=_ms(AT), as_of_ms=_ms(AT), persons=[PERSON], lat=1.0, lng=2.0,
            radius_m=5.0, stay_count=2, at_home_of=["fixture-unnamed-member"],
            homes_unknown=[], graph_id="generated-unnamed-home", occurred_at=AT,
            asserted_at=AT, valid_from=AT, valid_to=AT,
        ))

    result = await scenario.service().retrieve(READ, references("generated-unnamed-home"), BOUNDS)

    assert result.status == "ok" and "at_home_of" not in result.rows[0].content
    assert "fixture-unnamed-member" not in lines(result.rows)["generated-unnamed-home"]


@pytest.mark.beside_closed_rows("query_engine_places._member_places")
async def test_a_stay_says_whose_home_or_workplace_it_stands_at(scenario) -> None:
    share(scenario)
    built = await build(scenario)
    own = await place(scenario, built, "generated-own-home", kind="home")
    plain = await place(scenario, built, "generated-plain-place", kind="unlabeled",
                        at=(1.2, 2.2))
    await place(scenario, built, "generated-other-work", subject=OTHER, kind="work",
                at=(1.1, 2.1))
    # 100 m north of the other member's workplace: inside its 50 m radius and 150 m more.
    await stay(scenario, built, "generated-stay-home", place_id=own)
    await stay(scenario, built, "generated-stay-work", at=(1.1009, 2.1))
    await stay(scenario, built, "generated-stay-plain", place_id=plain, at=(1.2, 2.2))

    result = await scenario.service().retrieve(READ, references(
        "generated-stay-home", "generated-stay-work", "generated-stay-plain",
    ), BOUNDS)

    assert result.status == "ok", result
    rows = {row.graph_id: row for row in result.rows}
    assert rows["generated-stay-home"].content["place_kind"] == "home"
    assert "home_of" not in rows["generated-stay-home"].content
    assert rows["generated-stay-work"].content["work_of"] == [OTHER]
    assert "place_kind" not in rows["generated-stay-work"].content
    plain_row = rows["generated-stay-plain"].content
    assert not {"place_kind", "home_of", "work_of"} & plain_row.keys(), plain_row
    shown = lines(result.rows)
    assert f"Workplace of {OTHER}" in shown["generated-stay-work"]


@pytest.mark.parametrize("together", [False, True], ids=["apart", "together"])
async def test_a_room_that_may_place_one_member_never_marks_their_stay_at_anothers_home(
    scenario, together,
) -> None:
    share(scenario)
    scenario.policy = _rooms(scenario, together=together)
    built = await build(scenario)
    await place(scenario, built, "generated-their-home", subject=OTHER)
    await stay(scenario, built, "generated-visit")

    result = await scenario.service().retrieve(
        READ, references("generated-visit", "generated-their-home"), BOUNDS,
    )

    assert result.status == "ok", result
    rows = {row.graph_id: row for row in result.rows}
    assert "generated-visit" in rows
    if together:
        assert "generated-their-home" in rows
        assert rows["generated-visit"].content["home_of"] == [OTHER]
    else:
        assert "generated-their-home" not in rows
        assert "home_of" not in rows["generated-visit"].content
        assert "Fixture other reader" not in lines(result.rows)["generated-visit"]


async def _post_by(scenario, key: str, person: str) -> GraphStimulus:
    await scenario.social(key, person)
    return GraphStimulus(UNIT, "new_item", key, AT, "social_item", identity=person)


async def _homes_and_workplaces(scenario) -> tuple[GraphStimulus, ...]:
    """Three homes and an unlabeled place for one person, a workplace and one for another."""
    await pointers(scenario)
    built = await build(scenario)
    long_ago = AT - timedelta(days=400)
    for key, subject, kind, confidence, first in (
        ("generated-home-first", PERSON, "home", 0.95, long_ago),
        ("generated-home-second", PERSON, "home", 0.9, AT),
        ("generated-home-third", PERSON, "home", 0.5, AT),
        ("generated-own-unlabeled", PERSON, "unlabeled", 0.99, AT),
        ("generated-their-work", OTHER, "work", 0.8, AT),
        ("generated-their-unlabeled", OTHER, "unlabeled", 0.99, AT),
    ):
        await place(scenario, built, key, subject=subject, kind=kind, confidence=confidence,
                    first=first, label=f"Generated {key}")
    return (await _post_by(scenario, "generated-own-post", PERSON),
            await _post_by(scenario, "generated-their-post", OTHER))


@pytest.mark.beside_closed_rows("pass_anchors.places")
async def test_a_wake_prefetches_its_peoples_most_confident_homes_and_workplaces(scenario):
    posts = await _homes_and_workplaces(scenario)
    model = WakeModel([])

    assert await runner(scenario, model).run(claim(*posts)) == WakeClosed()

    related = _prompt_blocks(model).findtext("connected_records") or ""
    for key in ("generated-home-first", "generated-home-second", "generated-their-work"):
        assert f"[{key}]" in related, key
    for key in ("generated-home-third", "generated-own-unlabeled",
                "generated-their-unlabeled"):
        assert key not in related, key
    assert "Place type home" in related and "Place type unlabeled" not in related


@pytest.mark.parametrize("located", [False, True], ids=["room-off", "room-on"])
async def test_a_room_wake_prefetches_places_only_where_the_room_may_place_people(
    scenario, located,
):
    if located:
        scenario.policy = Policy(tuple(
            replace(room, location=room.primary_id == ROOM) for room in scenario.policy.rooms()
        ))
        scenario.persons = replace(scenario.persons, life360=(
            Life360Membership(PERSON, "generated-member", "generated-circle"),
        ))
    own, _ = await _homes_and_workplaces(scenario)

    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    anchors = SqlPassAnchors(scenario.engine, access, LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles_from_persons(scenario.persons),
    ))

    read = await anchors.build(declaration("wake"), WakeInput((own,)), PassScope(READ, UNIT), NOW)

    assert read.cause is None
    prefetched = {"generated-home-first", "generated-home-second"} & set(read.anchors.graph_ids)
    assert prefetched == ({"generated-home-first", "generated-home-second"} if located else set())


async def _places_around_a_clock(scenario, clock: datetime) -> None:
    """A home revised after `clock`, one captured only after it and one first seen after it."""
    await pointers(scenario)
    built = await build(scenario)
    held_end = clock - timedelta(days=1)
    revised = await place(scenario, built, "generated-revised-home", first=clock - timedelta(
        days=30), last=held_end, label="Generated held label")
    await _held_since(scenario, held_end, ("presence_derived_places", revised))
    later = clock + timedelta(days=5)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(PRESENCE_DERIVED_PLACES).where(
            PRESENCE_DERIVED_PLACES.c.id == revised,
        ).values(source_kind="unlabeled", label="Generated later label",
                 last_seen_ts=_ms(later), valid_to=later, asserted_at=later))
    await place(scenario, built, "generated-captured-later", first=clock - timedelta(days=30),
                last=held_end, label="Generated captured label")
    seen_later = await place(scenario, built, "generated-seen-later", first=later, last=later,
                             label="Generated seen label")
    await _held_since(scenario, later, ("presence_derived_places", seen_later))


async def test_a_place_at_a_past_clock_reads_only_its_version_held_then(scenario):
    share(scenario)
    clock = AT + timedelta(hours=1)
    await _places_around_a_clock(scenario, clock)
    keys = ("generated-revised-home", "generated-captured-later", "generated-seen-later")

    at_clock = await _read(scenario, clock, *keys)
    live = await _read(scenario, None, "generated-revised-home")
    search = await scenario.service().search(
        READ, RetrievalAnchors(kind="place", exact_terms=("home",)),
        declaration("wake").bounds(clock, clock=clock),
        concerns=frozenset(), as_of=None, already_shown=frozenset(), now=clock,
    )

    assert at_clock.status == "ok", at_clock
    assert [row.graph_id for row in at_clock.rows] == ["generated-revised-home"]
    [row] = at_clock.rows
    assert row.content == {
        "kind": "place", "place_kind": "home", "label": "Generated held label",
    }
    assert row.valid_to == clock - timedelta(days=1)
    rendered = lines(at_clock.rows)["generated-revised-home"]
    assert "later" not in rendered and "2026-11-06" not in rendered, rendered
    assert [row.graph_id for row in search.rows] == ["generated-revised-home"], search
    assert live.rows[0].content["place_kind"] == "unlabeled"


async def test_a_stay_at_a_past_clock_names_its_place_only_where_the_place_may_show(scenario):
    share(scenario)
    built = await build(scenario)
    shown = await place(scenario, built, "generated-shown-home")
    hidden = await place(scenario, built, "generated-hidden-home", at=(1.3, 2.3), whose="outsider")
    at_shown = await stay(scenario, built, "generated-stay-shown", place_id=shown)
    at_hidden = await stay(scenario, built, "generated-stay-hidden", place_id=hidden,
                           at=(1.3, 2.3))
    await _held_since(scenario, AT, ("presence_derived_places", shown),
                      ("presence_derived_places", hidden), ("presence_stays", at_shown),
                      ("presence_stays", at_hidden))

    read = await _read(scenario, AT + timedelta(hours=1), "generated-stay-shown",
                       "generated-stay-hidden")

    assert read.status == "ok", read
    rows = {row.graph_id: row.content for row in read.rows}
    assert rows["generated-stay-shown"]["place_kind"] == "home"
    assert rows["generated-stay-shown"]["place_label"] == "Generated place label"
    assert "place_kind" not in rows["generated-stay-hidden"], rows
    assert rows["generated-stay-hidden"]["place_label"] == "unlabelled place"


async def test_a_wake_at_a_past_clock_prefetches_the_places_held_then(scenario):
    share(scenario)
    clock = AT + timedelta(hours=1)
    await _places_around_a_clock(scenario, clock)
    post = await _post_by(scenario, "generated-own-post", PERSON)

    read = await reader(scenario).build(
        declaration("wake"), WakeInput((post,)), PassScope(READ, UNIT), clock, ceiling=clock,
    )

    assert read.cause is None
    placed = {key for key in read.anchors.graph_ids if key.startswith("generated-")} - {
        post.graph_id,
    }
    assert placed == {"generated-revised-home"}


async def test_a_fact_citing_a_home_place_is_admitted_with_its_support(scenario):
    await place(scenario, await build(scenario), "generated-cited-home")

    await scenario.inferred_claim("generated-lives-here", "generated-cited-home")

    async with scenario.engine.connect() as conn:
        support = (await conn.execute(sa.select(
            CLAIM_SUPPORT.c.support_count, CLAIM_SUPPORT.c.last_evidenced_at,
        ).where(CLAIM_SUPPORT.c.claim_id == "generated-lives-here"))).one()
    assert support == (1, AT)

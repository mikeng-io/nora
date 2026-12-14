"""A unit copy that registration makes of a place or stay is held at each moment as its source.

The source: a home revised at TU; a stay backfilled at T1, proven by a stay captured at TU with
no place and linked to the home at TL."""

import json
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.engine import make_url

from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import ENTITY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROW_HISTORY,
)
from nora.infra.sql.snapshot_at import seed
from nora.memory import wire
from nora.memory.adapters.query_engine_held import held_at
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import RegisteredTemplates
from tests.integration.subject.eval_runner_support import evidence_run

PERSON = "fixture-copied-member"
UNITS = ("generated-first-unit", "generated-second-unit")
T1 = datetime(2026, 8, 4, tzinfo=UTC)
T2 = T1 + timedelta(seconds=1)
SEEN_MS = int(T1.timestamp() * 1000) - 60_000


def _two_units() -> tuple[Policy, Persons]:
    rooms = tuple(
        Conversation("signal", frozenset({f"room-{unit}"}), frozenset({PERSON}),
                     primary_id=f"room-{unit}", unit=unit)
        for unit in UNITS
    )
    member = Life360Membership(PERSON, "generated-member", "generated-circle")
    people = {PERSON: PersonRef(PERSON, "Fixture member")}
    return Policy(rooms), Persons(people, {}, life360=(member,))


T0 = T1 - timedelta(seconds=1)
TU = T1 + timedelta(milliseconds=500)
TL = T1 + timedelta(milliseconds=750)
#: The fields a copy's versions take from the copy rather than from its source.
OWN = ("id", "unit", "graph_id", "kind", "place_id")


async def _held(conn, table: sa.Table, at: datetime) -> dict[int, dict]:
    history = ROW_HISTORY.c
    held = await conn.execute(sa.select(history.row_key, history.image).where(
        held_at(table.name, at), history.op != "delete",
    ))
    return {int(key["id"]): image for key, image in held.all()}


async def _source_with_history(clean_pg_url: str) -> None:
    source = create_sql_engine(clean_pg_url)
    try:
        async with source.begin() as conn:
            build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                code_version="generated", params_sha256="", status="current", created_at=T1,
            ).returning(ROLLUP_BUILD.c.id))
            place = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id=PERSON, circle_id="generated-circle", build_id=build,
                build_lineage={}, lat=1.0, lng=2.0, radius_m=50, source_kind="home",
                label="Generated home", place_confidence=0.9, first_seen_ts=SEEN_MS,
                last_seen_ts=SEEN_MS, recorded_at=T1,
            ).returning(PRESENCE_DERIVED_PLACES.c.id))
            stays = [await conn.scalar(sa.insert(PRESENCE_STAYS).values(
                subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
                build_id=build, build_lineage={}, place_id=link, started_ts=SEEN_MS + offset,
                ended_ts=SEEN_MS + offset, recorded_at=T1, lat=1.0, lng=2.0, radius_m=5,
                fix_count=3,
            ).returning(PRESENCE_STAYS.c.id)) for offset, link in ((0, place), (1, None))]
        async with source.begin() as conn:
            await conn.execute(sa.update(PRESENCE_DERIVED_PLACES).values(label="Generated revised"))
            await conn.execute(sa.update(PRESENCE_STAYS).where(
                PRESENCE_STAYS.c.id == stays[1]).values(place_id=place))
            h = ROW_HISTORY.c
            stay_id = h.row_key["id"].as_integer()
            await conn.execute(sa.update(ROW_HISTORY).values(recorded_at=sa.case(
                (sa.and_(h.table_name == "presence_stays", h.op == "update"), TL),
                (sa.or_(h.op == "update", sa.and_(
                    h.table_name == "presence_stays", stay_id == stays[1])), TU),
                else_=T1,
            )))
            await conn.execute(sa.update(ROW_HISTORY).where(
                h.table_name == "presence_stays", stay_id == stays[0]).values(op="backfill"))
            later = ROW_HISTORY.alias("later")
            await conn.execute(sa.update(ROW_HISTORY).where(
                h.superseded_by == later.c.id).values(superseded_at=later.c.recorded_at))
    finally:
        await source.dispose()


def _own_less(image: dict) -> dict:
    return {key: value for key, value in image.items() if key not in OWN}


async def test_every_unit_copy_of_a_place_and_stay_is_held_at_each_moment(
    clean_pg_url: str, pg_template: str, tmp_path,
) -> None:
    await _source_with_history(clean_pg_url)
    async with AsyncExitStack() as stack:
        template_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template))
        template = create_sql_engine(template_url)
        stack.push_async_callback(template.dispose)
        await seed(create_sql_engine(clean_pg_url), template, T2)
        policy, persons = _two_units()
        await wire.register_rows(template, policy=policy, persons=persons)
        await template.dispose()
        root_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=template.url.database))
        root = make_url(root_url).database

        with evidence_run(tmp_path):
            moments = await RegisteredTemplates(stack).rewind_moments(root_url, root, (T2, T1))
            for name, cut in zip(moments, (T2, T1), strict=True):
                url = await stack.enter_async_context(
                    sandbox_database(root_url, template=name))
                engine = create_sql_engine(url)
                stack.push_async_callback(engine.dispose)
                async with engine.connect() as conn:
                    await _assert_copies_held_as_sources(conn, cut)


async def _assert_copies_held_as_sources(conn, cut: datetime) -> None:
    place, stay = PRESENCE_DERIVED_PLACES.c, PRESENCE_STAYS.c
    units = dict((await conn.execute(sa.select(place.id, place.unit))).all())
    pairs = {
        PRESENCE_DERIVED_PLACES: (await conn.execute(sa.select(
            sa.func.min(place.id), sa.func.max(place.id),
        ).group_by(place.first_seen_ts).having(sa.func.count() == 2))).all(),
        PRESENCE_STAYS: (await conn.execute(sa.select(
            sa.func.min(stay.id), sa.func.max(stay.id),
        ).group_by(stay.started_ts).having(sa.func.count() == 2))).all(),
    }
    links = (await conn.execute(sa.select(stay.id, stay.unit, stay.place_id))).all()
    assert sorted(units.values()) == sorted(UNITS), units
    assert pairs[PRESENCE_DERIVED_PLACES] and pairs[PRESENCE_STAYS], pairs
    assert all(units[link] == unit for _, unit, link in links), (links, units)
    stay_units = {key: unit for key, unit, _ in links}
    for clock in (T0, T1, TU, TL, T2):
        if clock > cut:
            continue
        for table, matched in pairs.items():
            held = await _held(conn, table, clock)
            for source, copy in matched:
                assert (source in held) == (copy in held), (table.name, clock, held)
                if copy in held:
                    assert _own_less(held[copy]) == _own_less(held[source]), (table.name, clock)
                    assert held[copy]["id"] == copy
                    unlinked = held[source].get("place_id", 0) is None
                    assert unlinked == (held[copy].get("place_id", 0) is None), (clock, held)
            if clock == T0:
                assert not held, (table.name, held)
        for key, image in (await _held(conn, PRESENCE_STAYS, clock)).items():
            if image["place_id"] is not None:
                assert units[image["place_id"]] == stay_units[key], (clock, key, image)
    if cut == T2:
        assert (await _held(conn, PRESENCE_DERIVED_PLACES, T2)).keys() == units.keys()
        assert {i["label"] for i in (await _held(conn, PRESENCE_DERIVED_PLACES, TU)).values()} \
            == {"Generated revised"}
        assert not await _held(conn, PRESENCE_STAYS, T1), "a backfill is held only from TU"
        at_tu = (await _held(conn, PRESENCE_STAYS, TU)).values()
        unlinked = [image for image in at_tu if image["place_id"] is None]
        assert len(unlinked) == 2, unlinked
        assert len(await _held(conn, PRESENCE_STAYS, T2)) == 4
    h = ROW_HISTORY.c
    chains = (await conn.execute(sa.select(
        h.table_name, h.row_key, sa.func.count().filter(h.superseded_at.is_(None)),
    ).where(h.table_name.in_((
        "presence_derived_places", "presence_stays",
    ))).group_by(h.table_name, h.row_key))).all()
    assert all(open_versions == 1 for _, _, open_versions in chains), chains
    later = ROW_HISTORY.alias("later")
    broken = await conn.scalar(sa.select(sa.func.count()).select_from(
        ROW_HISTORY.join(later, h.superseded_by == later.c.id),
    ).where(sa.or_(later.c.row_key != h.row_key, later.c.table_name != h.table_name)))
    assert broken == 0


async def _sandbox(stack: AsyncExitStack, clean_pg_url: str, pg_template: str):
    url = await stack.enter_async_context(sandbox_database(clean_pg_url, template=pg_template))
    engine = create_sql_engine(url)
    stack.push_async_callback(engine.dispose)
    return engine


def _planes(table: sa.Table) -> list[str]:
    """The graph planes migration 0165 added to `table`; an earlier image has none of them."""
    return sorted(set(table.c.keys()) & (set(ENTITY.c.keys()) - {"id"}) | {"graph_id"})


async def _before_0165(conn, *tables: sa.Table) -> None:
    h = ROW_HISTORY.c
    for table in tables:
        planes = sa.literal(_planes(table), type_=ARRAY(sa.Text))
        await conn.execute(sa.update(ROW_HISTORY).where(
            h.table_name == table.name, h.recorded_at == T1,
        ).values(image=h.image.op("-", return_type=JSONB)(planes)))


async def _history_keys(conn, table: sa.Table) -> tuple[set[int], set[int]]:
    """The ids `table`'s versions name, and the ids its rows hold."""
    named = await conn.scalars(sa.select(ROW_HISTORY.c.row_key["id"].as_integer()).where(
        ROW_HISTORY.c.table_name == table.name))
    return set(named), set(await conn.scalars(sa.select(table.c.id)))


async def test_a_seed_before_registration_restores_only_the_unregistered_rows(
    clean_pg_url: str, pg_template: str,
) -> None:
    async with AsyncExitStack() as stack:
        source = await _sandbox(stack, clean_pg_url, pg_template)
        async with source.begin() as conn:
            build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                code_version="generated", params_sha256="", status="current", created_at=T1,
            ).returning(ROLLUP_BUILD.c.id))
            await conn.execute(sa.insert(PRESENCE_PLACES).values(
                circle_id="generated-circle", place_id="generated-saved-place",
                name="Generated saved place", lat=1.0, lng=2.0, radius_m=50, updated_ms=SEEN_MS,
            ))
            await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id=PERSON, circle_id="generated-circle", build_id=build,
                build_lineage={}, lat=1.0, lng=2.0, radius_m=50, source_kind="home",
                place_confidence=0.9, first_seen_ts=SEEN_MS, last_seen_ts=SEEN_MS,
                recorded_at=T1,
            ))
            await conn.execute(sa.update(ROW_HISTORY).values(recorded_at=T1))
            await _before_0165(conn, PRESENCE_DERIVED_PLACES)
        policy, persons = _two_units()
        await wire.register_rows(source, policy=policy, persons=persons)
        async with source.connect() as conn:
            assert await conn.scalar(sa.select(sa.func.count()).select_from(
                PRESENCE_DERIVED_PLACES)) == len(UNITS)
            copied, _ = await _history_keys(conn, PRESENCE_DERIVED_PLACES)
        target = await _sandbox(stack, clean_pg_url, pg_template)

        await seed(source, target, T2)

        async with target.connect() as conn:
            places = (await conn.execute(sa.select(
                PRESENCE_DERIVED_PLACES.c.unit, PRESENCE_DERIVED_PLACES.c.graph_id,
            ))).all()
            saved = (await conn.execute(sa.select(
                PRESENCE_PLACES.c.unit, PRESENCE_PLACES.c.graph_id,
            ))).all()
            seeded = await _history_keys(conn, PRESENCE_DERIVED_PLACES)
        await wire.register_rows(target, policy=policy, persons=persons)
        async with target.connect() as conn:
            registered = await _history_keys(conn, PRESENCE_DERIVED_PLACES)
    assert places == [(None, None)], places
    assert saved == [(None, None)], saved
    assert len(copied) == len(UNITS), "the copy's versions were written at registration"
    assert seeded[0] == seeded[1] and len(seeded[1]) == 1, seeded
    assert registered[0] == registered[1] and len(registered[1]) == len(UNITS), registered


HOME_MS, WORK_MS = SEEN_MS, SEEN_MS + 1
STAY_A, STAY_B = SEEN_MS + 10, SEEN_MS + 11


async def _dated(conn, *tables: sa.Table) -> None:
    """Date `tables`' inserts T1 and their updates TU."""
    h = ROW_HISTORY.c
    dated = h.table_name.in_([table.name for table in tables])
    await conn.execute(sa.update(ROW_HISTORY).where(dated).values(
        recorded_at=sa.case((h.op == "insert", T1), else_=TU)))
    later = ROW_HISTORY.alias("later")
    await conn.execute(sa.update(ROW_HISTORY).where(dated, h.superseded_by == later.c.id).values(
        superseded_at=later.c.recorded_at))


async def _home_and_work(engine) -> tuple[int, list[int]]:
    """A build and its home and work places, seen at T1, recorded before migration 0165."""
    async with engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        places = [await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=PERSON, circle_id="generated-circle", build_id=build, build_lineage={},
            lat=1.0, lng=2.0, radius_m=50, source_kind=kind, place_confidence=0.9,
            first_seen_ts=seen, last_seen_ts=seen, recorded_at=T1,
        ).returning(PRESENCE_DERIVED_PLACES.c.id)) for kind, seen in (
            ("home", HOME_MS), ("work", WORK_MS))]
        await _dated(conn, ROLLUP_BUILD, PRESENCE_DERIVED_PLACES)
        await _before_0165(conn, PRESENCE_DERIVED_PLACES)
    return build, places


async def _stays_at_home(engine, build: int, places: list[int]) -> None:
    """Stays A and B at home from T1, before migration 0165; at TU A unplaced, B at work."""
    async with engine.begin() as conn:
        stays = [await conn.scalar(sa.insert(PRESENCE_STAYS).values(
            subject_id=PERSON, person_id=PERSON, circle_id="generated-circle", build_id=build,
            build_lineage={}, place_id=places[0], started_ts=start, ended_ts=start,
            recorded_at=T1, lat=1.0, lng=2.0, radius_m=5, fix_count=3,
        ).returning(PRESENCE_STAYS.c.id)) for start in (STAY_A, STAY_B)]
    async with engine.begin() as conn:
        for stay, place in zip(stays, (None, places[1]), strict=True):
            await conn.execute(sa.update(PRESENCE_STAYS).where(
                PRESENCE_STAYS.c.id == stay).values(place_id=place))
        await _dated(conn, PRESENCE_STAYS)
        await _before_0165(conn, PRESENCE_STAYS)


async def _held_view(conn) -> dict[datetime, tuple[set, set]]:
    """Per clock: held places as (unit, image); stays as (unit, start, place unit and seen)."""
    p = PRESENCE_DERIVED_PLACES.c
    named = {key: (unit, seen) for key, unit, seen in (await conn.execute(
        sa.select(p.id, p.unit, p.first_seen_ts))).all()}
    view = {}
    for clock in (T0, T1, TU, T2):
        places = await _held(conn, PRESENCE_DERIVED_PLACES, clock)
        stays = await _held(conn, PRESENCE_STAYS, clock)
        assert all(i["id"] == key for held in (places, stays) for key, i in held.items())
        view[clock] = (
            {(i.get("unit"), json.dumps(_own_less(i), sort_keys=True)) for i in places.values()},
            {(i.get("unit"), i["started_ts"], named.get(i["place_id"])) for i in stays.values()},
        )
    return view


def _assert_held_exactly(view: dict[datetime, tuple[set, set]]) -> None:
    first = next(place[0] for unit, _, place in view[T1][1] if unit is None)
    (second,) = set(UNITS) - {first}
    assert view[T0] == (set(), set()), view[T0]
    assert view[T1][1] == {
        (None, STAY_A, (first, HOME_MS)), (None, STAY_B, (first, HOME_MS)),
        (second, STAY_A, (second, HOME_MS)), (second, STAY_B, (second, HOME_MS)),
    }, view[T1][1]
    for clock in (TU, T2):
        assert view[clock][1] == {
            (None, STAY_A, None), (None, STAY_B, (first, WORK_MS)),
            (second, STAY_A, None), (second, STAY_B, (second, WORK_MS)),
        }, (clock, view[clock][1])
    for clock in (T1, TU, T2):
        images = {unit: {i for u, i in view[clock][0] if u == unit} for unit in (None, second)}
        assert len(images[None]) == 2 and images[None] == images[second], (clock, images)


async def test_unit_copies_hold_their_sources_and_own_links_through_registration_and_a_reseed(
    clean_pg_url: str, pg_template: str,
) -> None:
    policy, persons = _two_units()
    async with AsyncExitStack() as stack:
        source = await _sandbox(stack, clean_pg_url, pg_template)
        await _stays_at_home(source, *await _home_and_work(source))
        await wire.register_rows(source, policy=policy, persons=persons)
        async with source.connect() as conn:
            registered = await _held_view(conn)
        target = await _sandbox(stack, clean_pg_url, pg_template)
        await seed(source, target, T2)
        await wire.register_rows(target, policy=policy, persons=persons)
        async with target.connect() as conn:
            reseeded = await _held_view(conn)
    _assert_held_exactly(registered)
    assert reseeded == registered


async def test_a_stay_copied_after_its_places_names_their_unit_copies_at_each_clock(
    clean_pg_url: str, pg_template: str,
) -> None:
    policy, persons = _two_units()
    async with AsyncExitStack() as stack:
        source = await _sandbox(stack, clean_pg_url, pg_template)
        build, places = await _home_and_work(source)
        await wire.register_rows(source, policy=policy, persons=persons)
        await _stays_at_home(source, build, places)
        await wire.register_rows(source, policy=policy, persons=persons)
        async with source.connect() as conn:
            view = await _held_view(conn)
    _assert_held_exactly(view)

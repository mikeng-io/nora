"""Places, hours and habits are computed for the units a person is in now, and for no other."""

from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.domain.mobility import Trip
from nora.domain.presence import SavedPlace
from nora.infra.sql.aggregate_writes import COMPUTED_TABLES
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import METADATA, PRESENCE_PLACES
from nora.memory.adapters.graph_store import SqlCognitiveGraph
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from tests.infra.rollup_fixtures import RollupFixture

PERSON, STAYS = "generated-person", ("presence_stays", "presence_derived_places",
                                     "presence_occupancy", "presence_place_rhythm")
START, HOUR = 1_795_000_000_000, 3_600_000
DAY = 24 * HOUR
#: The unit that stays, and the other one: whichever of the two has the first key.
ORDERS = [("a-stays", "z-other"), ("z-stays", "a-other")]


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


class Rollup(RollupFixture):
    """The record of one person, computed for the units `now`; the daybooks are of `unit`."""

    def __init__(self, engine, unit, *now):
        self.unit = unit
        super().__init__(engine)
        self.registration.scope = RegistrationScope(_policy(*now), self.persons)

    async def days(self, first, last):
        for day in range(first, last):
            for hour, lat in ((day % 3, 22.40), (day % 3 + 6, 22.50)):
                for part in range(9):
                    await self.fix(PERSON, START + day * DAY + hour * HOUR + part * HOUR // 6,
                                   lat=lat)

    async def run(self, day):
        build = await self.runner.ensure_build(through_ms=START + day * DAY)
        return await self.runner.run(build_id=build, through_ms=START + day * DAY)


def _policy(*units):
    rooms = tuple(Conversation("signal", frozenset({f"room-{unit}"}), frozenset({PERSON}),
                               primary_id=f"room-{unit}", unit=unit) for unit in sorted(units))
    return Policy(rooms, _by_id={(room.platform, room.primary_id): room for room in rooms})


async def held(engine, unit, *, tables=COMPUTED_TABLES, but=()):
    """Every computed row of the unit, and the state of each in the registry."""
    found = {}
    async with engine.connect() as conn:
        for name in tables:
            table = METADATA.tables[name]
            rows = (await conn.execute(sa.select(table).where(table.c.unit == unit))).mappings()
            found[name] = sorted(str({key: row[key] for key in row if key not in but})
                                 for row in rows)
        found["registry"] = sorted((await conn.execute(sa.select(
            REGISTRY.c.id, REGISTRY.c.state).where(REGISTRY.c.unit == unit))).tuples())
    return found


async def live(engine, unit):
    async with engine.connect() as conn:
        return {name: await conn.scalar(sa.select(sa.func.count()).where(
            table.c.unit.is_not_distinct_from(unit), table.c.state == "live"))
            for name in STAYS for table in (METADATA.tables[name],)}


async def place_ids(engine, unit):
    place = METADATA.tables["presence_derived_places"].c
    async with engine.connect() as conn:
        return sorted((await conn.execute(sa.select(place.id, place.state).where(
            place.unit == unit))).tuples())


async def _both(engine, stays, other):
    both = Rollup(engine, other, stays, other)
    await both.days(0, 6)
    await both.run(6)
    has = await held(engine, other)
    assert all(has[name] for name in (*STAYS, "rollup_daybook"))
    return both


@pytest.mark.parametrize(("stays", "other"), ORDERS)
async def test_a_unit_that_is_off_is_left_as_it_was_and_the_other_goes_on(engine, stays, other):
    await _both(engine, stays, other)
    before, had = await held(engine, other), await live(engine, stays)

    alone = Rollup(engine, stays, stays)
    await alone.days(6, 10)
    await alone.run(11)

    assert await held(engine, other) == before
    has = await live(engine, stays)
    assert has["presence_stays"] > had["presence_stays"]
    assert has["presence_occupancy"] > had["presence_occupancy"]


@pytest.mark.parametrize(("stays", "other"), ORDERS)
async def test_a_rebuild_keeps_what_a_unit_that_is_off_has_until_it_is_put_back(
    engine, stays, other,
):
    await _both(engine, stays, other)
    before = await held(engine, other, but={"build_id"})
    alone = Rollup(engine, stays, stays)
    await alone.days(6, 8)
    await alone.run(9)
    for _ in range(2):
        build = await alone.runner.rebuild(through_ms=START + 9 * DAY)
    assert await held(engine, other, but={"build_id"}) == before

    back = Rollup(engine, other, stays, other)
    places = await back.mobility.for_audience(other).places_for_subject(subject_id=PERSON)
    assert len(places) == len(before["presence_derived_places"])
    had = await live(engine, stays)
    await back.days(9, 10)
    await back.run(11)
    assert (await back.store.current_build()).id == build
    for unit, least in ((stays, had), (other, {name: len(before[name]) for name in STAYS})):
        has = await live(engine, unit)
        assert all(has[name] >= least[name] for name in STAYS), (unit, least, has)


@pytest.mark.parametrize(("stays", "added"), ORDERS)
async def test_a_new_unit_takes_nothing_from_the_one_a_person_is_in(engine, stays, added):
    alone = Rollup(engine, stays, stays)
    await alone.days(0, 6)
    await alone.run(6)
    had, places = await live(engine, stays), await place_ids(engine, stays)

    both = Rollup(engine, added, stays, added)
    for day in (6, 7):
        await both.days(day, day + 1)
        await both.run(day + 1)

    has = await live(engine, stays)
    assert await place_ids(engine, stays) == places and len(places) == 2
    assert has["presence_occupancy"] > had["presence_occupancy"]
    # Each of its stays lies at a place of its own unit.
    stay, place = METADATA.tables["presence_stays"].c, METADATA.tables["presence_derived_places"].c
    async with engine.connect() as conn:
        units = (await conn.scalars(sa.select(place.unit).select_from(
            stay.id.table.outerjoin(place.id.table, stay.place_id == place.id),
        ).where(stay.unit == stays, stay.state == "live"))).all()
    assert set(units) == {stays}
    assert (await live(engine, added))["presence_stays"]


async def test_saved_places_of_a_unit_that_is_off_stay_and_are_no_ones_places_now(engine):
    def rollup(*units):
        made = Rollup(engine, "a-stays", *units)
        made.persons = replace(made.persons, life360=(
            Life360Membership(PERSON, "generated-member", made.circle),))
        made.registration.scope = RegistrationScope(_policy(*units), made.persons)
        return made, PresenceStore(engine, registration=made.registration,
                                   aggregate_graph=SqlCognitiveGraph(engine))

    async def states(unit):
        async with engine.connect() as conn:
            return dict((await conn.execute(sa.select(
                PRESENCE_PLACES.c.place_id, PRESENCE_PLACES.c.state,
            ).where(PRESENCE_PLACES.c.unit == unit))).tuples().all())

    places = [SavedPlace("generated-circle", key, "Generated", 1.0, 2.0, START, radius_m=5.0)
              for key in ("kept", "gone")]
    _, store = rollup("a-stays", "z-other")
    await store.replace_places(circle_id="generated-circle", places=places)
    alone, store = rollup("a-stays")
    await store.replace_places(circle_id="generated-circle", places=places[:1])

    assert await states("a-stays") == {"kept": "live", "gone": "tombstoned"}
    assert await states("z-other") == {"kept": "live", "gone": "live"}
    assert [place.place_id for place in await alone.mobility.tagged_places()] == ["kept"]


async def test_nothing_is_computed_while_it_is_unknown_who_is_in_which_unit(engine):
    alone = Rollup(engine, "a-stays", "a-stays")
    await alone.days(0, 6)
    await alone.run(6)

    async def unread(person):
        return None

    alone.registration.scope.known_person_units = unread
    await alone.days(6, 7)
    await alone.run(7)
    # Its new stays are of no unit yet; no place, hour or habit is worked out from half of them.
    assert (await live(engine, None))["presence_stays"]
    assert not (await live(engine, None))["presence_occupancy"]


async def test_routes_of_a_unit_that_is_off_are_neither_changed_nor_deleted(engine):
    both = Rollup(engine, "a-other", "a-other", "z-stays")
    build = await both.mobility._seed_build_for_test(current=True)
    roads = ("Generated Road", "Generated Street")
    await both.mobility.scoped(build)._seed_trips_for_test([Trip(
        subject_id=PERSON, person_id=PERSON, circle_id=both.circle, started_ts=START,
        ended_ts=START + HOUR, distance_m=5_000.0, avg_speed_kmh=30.0, fix_count=9,
        corridor=roads)])

    async def save(writer, route, count):
        return await writer.save_corridor(
            subject_id=PERSON, corridor_id=route, sequence=roads, sample_count=count,
            first_seen_ts=START, last_seen_ts=START)

    route = await save(both.mobility.scoped(build), None, 2)
    await both.mobility.scoped(build).relink_trips(subject_id=PERSON, links={START: route})
    before = await held(engine, "a-other")
    assert before["presence_corridors"] and before["presence_trips"]

    alone = Rollup(engine, "z-stays", "z-stays").mobility.scoped(build)
    [mine] = await alone.corridors_for_subject(subject_id=PERSON)
    assert await save(alone, mine.id, 3) == mine.id
    await alone.relink_trips(subject_id=PERSON, links={START: None})
    await alone.delete_corridors(subject_id=PERSON, corridor_ids=[mine.id])
    assert await alone.corridors_for_subject(subject_id=PERSON) == []
    assert await held(engine, "a-other") == before

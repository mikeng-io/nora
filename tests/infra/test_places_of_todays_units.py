"""Places, hours and habits are computed for the units a person is in now, and for no other."""

import time
from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.app.ride_check import past_trips
from nora.domain.mobility import Trip
from nora.domain.presence import SavedPlace
from nora.infra.sql.aggregate_crossings import SqlAggregateCrossings
from nora.infra.sql.aggregate_writes import COMPUTED_TABLES
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import METADATA, PRESENCE_PLACES, ROLLUP_FOLD_STATE
from nora.location.adapters.place_store import SqlPlaceStore
from nora.location.app.place_ids import place_names
from nora.memory.adapters.graph_store import SqlCognitiveGraph
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from tests.builders import HONG_KONG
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


async def live(engine, unit, *tables):
    async with engine.connect() as conn:
        return {name: await conn.scalar(sa.select(sa.func.count()).where(
            table.c.unit.is_not_distinct_from(unit), table.c.state == "live"))
            for name in tables or STAYS for table in (METADATA.tables[name],)}


async def worked_out(engine, unit):
    """What the unit has in its newest build, but for what only says when and as what it was
    written."""
    found, but = {}, {"id", "graph_id", "place_id", "build_id", "unit", "recorded_at",
                      "asserted_at", "occurred_at", "rev_policy"}
    async with engine.connect() as conn:
        for name in COMPUTED_TABLES:
            table = METADATA.tables[name]
            rows = (await conn.execute(sa.select(table).where(
                table.c.unit == unit, table.c.state == "live", table.c.build_id == sa.select(
                    sa.func.max(ROLLUP_FOLD_STATE.c.build_id)).scalar_subquery()))).mappings()
            found[name] = sorted(str({key: row[key] for key in row if key not in but})
                                 for row in rows)
    return found


async def place_ids(engine, unit):
    place = METADATA.tables["presence_derived_places"].c
    async with engine.connect() as conn:
        return sorted((await conn.execute(sa.select(place.id, place.state).where(
            place.unit == unit))).tuples())


def in_a_circle(engine, *units):
    """The record of the person, who shares with a circle, and the store of the circle's places."""
    made = Rollup(engine, units[0], *units)
    made.persons = replace(made.persons, life360=(
        Life360Membership(PERSON, "generated-member", made.circle),))
    made.registration.scope = RegistrationScope(_policy(*units), made.persons)
    return made, PresenceStore(engine, registration=made.registration,
                               aggregate_graph=SqlCognitiveGraph(engine))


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

    # The one added learns places from its own stays, and has all once all is worked out anew.
    await both.days(8, 10)
    await both.run(10)
    assert (await live(engine, added))["presence_derived_places"] == 2
    await both.runner.rebuild(through_ms=START + 10 * DAY)
    old, new = await worked_out(engine, stays), await worked_out(engine, added)
    assert {name: new[name] for name in STAYS} == {name: old[name] for name in STAYS}


async def test_saved_places_of_a_unit_that_is_off_stay_and_are_no_ones_places_now(engine):
    async def states(unit):
        async with engine.connect() as conn:
            return dict((await conn.execute(sa.select(
                PRESENCE_PLACES.c.place_id, PRESENCE_PLACES.c.state,
            ).where(PRESENCE_PLACES.c.unit == unit))).tuples().all())

    places = [SavedPlace("generated-circle", key, "Generated", 1.0, 2.0, START, radius_m=5.0)
              for key in ("kept", "gone")]
    _, store = in_a_circle(engine, "a-stays", "z-other")
    await store.replace_places(circle_id="generated-circle", places=places)
    alone, store = in_a_circle(engine, "a-stays")
    await store.replace_places(circle_id="generated-circle", places=places[:1])

    assert await states("a-stays") == {"kept": "live", "gone": "tombstoned"}
    assert await states("z-other") == {"kept": "live", "gone": "live"}
    assert [place.place_id for place in await alone.mobility.tagged_places()] == ["kept"]


@pytest.mark.parametrize(("lives", "joined"), ORDERS)
async def test_a_home_known_in_one_unit_is_named_in_none(engine, lives, joined):
    alone, store = in_a_circle(engine, lives)
    await alone.days(0, 6)
    await alone.run(6)
    places = [SavedPlace("generated-circle", *(
        ("lived", "Our Home") if place.kind == "home" else ("other", "Office")),
        place.lat, place.lng, START, radius_m=100.0)
        for place in await alone.mobility.places_for_subject(subject_id=PERSON)]
    await store.replace_places(circle_id="generated-circle", places=places)
    await alone.days(6, 7)
    await alone.run(7)

    async def named(unit):
        found = await place_names(SqlPlaceStore(engine, tz_name=HONG_KONG.key))(
            unit, {"generated-circle": [PERSON]}, ["Our Home", "Office"])
        return {name: place for name, (_, place) in found.items()}

    withheld = {"Our Home": "", "Office": "other"}
    assert await named(lives) == withheld

    both, store = in_a_circle(engine, lives, joined)
    await store.replace_places(circle_id="generated-circle", places=places)
    for day in (7, 8, 9):  # It learns where they are before it can say that they live there.
        await both.days(day, day + 1)
        await both.run(day + 1)
        assert (await named(lives), await named(joined)) == (withheld, withheld), day
    has = await both.mobility.for_audience(joined).places_for_subject(subject_id=PERSON)
    assert {place.saved_place_id for place in has} == {"lived", "other"}


async def test_a_trip_two_units_hold_is_checked_once(engine, clean_pg_url):
    both = Rollup(engine, "a-other", "a-other", "z-stays")
    build = await both.mobility._seed_build_for_test(current=True)
    at = int(time.time() * 1000) - DAY
    await both.mobility.scoped(build)._seed_trips_for_test([Trip(
        subject_id=PERSON, person_id=PERSON, circle_id=both.circle, started_ts=at,
        ended_ts=at + HOUR, distance_m=5_000.0, avg_speed_kmh=30.0, fix_count=9,
        corridor=())])
    assert (await live(engine, "a-other", "presence_trips"),
            await live(engine, "z-stays", "presence_trips")) == (
        {"presence_trips": 1}, {"presence_trips": 1})
    assert len(await past_trips(clean_pg_url, 60, tz_name="Asia/Hong_Kong")) == 1


async def test_hours_and_habits_of_a_place_are_written_only_by_its_unit(engine):
    both = await _both(engine, "z-stays", "a-other")
    before = await held(engine, "a-other")
    [theirs, _] = await both.mobility.for_audience("a-other").places_for_subject(
        subject_id=PERSON)
    build = (await both.store.current_build()).id
    writers = dict(await both.mobility.scoped(build).for_each_unit(subject_id=PERSON))
    with pytest.raises(ValueError, match="no registered place"):
        await writers["z-stays"].replace_occupancy(
            subject_id=PERSON, place_id=theirs.id, bins={1: HOUR}, now_ms=START)
    with pytest.raises(ValueError, match="no registered place"):
        await writers["z-stays"].upsert_rhythm(
            subject_id=PERSON, place_id=theirs.id, mean_arrival_minute=1.0,
            mean_departure_minute=2.0, duration_median_ms=3, duration_mad_ms=4, sample_count=5,
            now_ms=START)
    assert await held(engine, "a-other") == before


async def test_a_day_nobody_could_place_is_worked_out_as_soon_as_it_can_be(engine):
    alone = Rollup(engine, "a-stays", "a-stays")
    await alone.days(0, 6)
    await alone.run(6)
    before, scope = await worked_out(engine, "a-stays"), alone.registration.scope

    async def unread(person):
        return None

    known, scope.known_person_units = scope.known_person_units, unread
    await alone.days(6, 7)
    assert (await alone.run(7)).failed == (PERSON,)
    assert set((await live(engine, None)).values()) == {0}
    for name in STAYS:
        assert (await worked_out(engine, "a-stays"))[name] == before[name]

    scope.known_person_units = known
    await alone.days(7, 8)
    assert (await alone.run(8)).failed == ()
    has = await worked_out(engine, "a-stays")
    assert len(has["presence_stays"]) == len(before["presence_stays"]) + 4
    await alone.runner.rebuild(through_ms=START + 8 * DAY)
    assert await worked_out(engine, "a-stays") == has


async def test_a_day_is_worked_out_again_when_who_is_in_a_unit_is_lost_after_the_fold(engine):
    alone = Rollup(engine, "a-stays", "a-stays")
    await alone.days(0, 6)
    await alone.run(6)
    before, scope = await worked_out(engine, "a-stays"), alone.registration.scope
    known, commit = scope.known_person_units, SqlMobilityStore.commit_fold

    async def unread(person):
        return None

    async def commit_then_lose(self, **fold):
        await commit(self, **fold)
        scope.known_person_units = unread

    await alone.days(6, 7)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SqlMobilityStore, "commit_fold", commit_then_lose)
        await alone.run(7)
    has = await worked_out(engine, "a-stays")
    assert len(has["presence_stays"]) == len(before["presence_stays"]) + 2
    assert has["presence_occupancy"] == before["presence_occupancy"]
    assert set((await live(engine, None)).values()) == {0}

    scope.known_person_units = known
    await alone.run(8)
    has = await worked_out(engine, "a-stays")
    assert len(has["presence_occupancy"]) > len(before["presence_occupancy"])


@pytest.mark.parametrize(("stays", "other"), ORDERS)
async def test_a_unit_put_back_keeps_its_places_beside_one_with_fewer_or_later_stays(
    engine, stays, other,
):
    both = Rollup(engine, stays, stays, other)
    await both.days(0, 1)
    await both.run(1)
    alone = Rollup(engine, stays, stays)
    await alone.days(1, 6)
    await alone.run(6)
    long = await worked_out(engine, stays)
    alone = Rollup(engine, other, other)
    await alone.days(6, 9)
    await alone.run(9)
    late = await worked_out(engine, other)
    assert len(late["presence_stays"]) < len(long["presence_stays"])
    assert all(late[name] and long[name] for name in STAYS)

    both = Rollup(engine, stays, stays, other)
    async with engine.begin() as conn:  # So that places are worked out though no stay is new.
        await conn.execute(sa.insert(PRESENCE_PLACES).values(
            circle_id=both.circle, place_id="saved", name="Generated", lat=50.0, lng=50.0,
            radius_m=5.0, updated_ms=START))
        await conn.execute(sa.update(ROLLUP_FOLD_STATE).values(tags_sha256=None))
    await both.run(9)
    for unit, had in ((stays, long), (other, late)):
        has = await worked_out(engine, unit)
        assert {name: has[name] for name in STAYS} == {name: had[name] for name in STAYS}

    await both.days(9, 11)
    await both.run(11)
    for unit, had in ((stays, long), (other, late)):
        has = await worked_out(engine, unit)
        assert len(has["presence_stays"]) >= len(had["presence_stays"]) + 3
        assert len(has["presence_occupancy"]) >= len(had["presence_occupancy"])
        assert len(has["presence_derived_places"]) == 2, "no place twice"


@pytest.mark.parametrize(("stays", "added"), ORDERS)
async def test_what_is_taken_back_in_one_unit_costs_no_unit_its_places(engine, stays, added):
    alone = Rollup(engine, stays, stays)
    await alone.days(0, 6)
    await alone.run(6)
    both = Rollup(engine, stays, stays, added)
    await both.days(6, 7)
    await both.run(7)
    stay = METADATA.tables["presence_stays"].c
    async with engine.begin() as conn:
        newest = await conn.scalar(sa.select(stay.id).where(
            stay.unit == stays).order_by(stay.started_ts.desc()).limit(1))
        await conn.execute(sa.update(stay.id.table).where(stay.id == newest).values(
            state="tombstoned"))
        await conn.execute(sa.update(ROLLUP_FOLD_STATE).values(tags_sha256=None))
    had = await worked_out(engine, added)

    await both.run(7)
    assert (await live(engine, stays))["presence_derived_places"] == 2
    assert (await live(engine, stays))["presence_occupancy"] >= 12
    assert await worked_out(engine, added) == had


async def test_an_unusual_stay_is_told_only_where_it_is_unusual(engine):
    both = Rollup(engine, "a-stays", "a-stays", "z-other")
    await both.days(0, 1)
    await both.run(1)
    [stay, *_] = await both.mobility.stays_for_subject(subject_id=PERSON)
    build = (await both.store.current_build()).id
    await SqlAggregateCrossings(engine).publish_crossings(build, [("z-other", stay)])
    told = {unit: [one.kind for one in await SqlGraphStimuli(engine).read(unit)
                   if one.kind == "aggregate_crossing"] for unit in ("a-stays", "z-other")}
    assert told == {"a-stays": [], "z-other": ["aggregate_crossing"]}


async def test_what_is_of_no_unit_is_not_carried_over_when_no_unit_is_on(engine):
    nowhere = Rollup(engine, "a-stays")
    await nowhere.days(0, 4)
    await nowhere.run(4)
    had = await live(engine, None)
    assert had["presence_derived_places"] == 2
    build = await nowhere.runner.rebuild(through_ms=START + 4 * DAY)
    place = METADATA.tables["presence_derived_places"].c
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).where(
            place.unit.is_(None), place.build_id == build)) == 2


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

    for _, own in await both.mobility.scoped(build).for_each_unit(subject_id=PERSON):
        await own.relink_trips(subject_id=PERSON, links={START: await save(own, None, 2)})
    before = await held(engine, "a-other")
    assert before["presence_corridors"] and before["presence_trips"]
    [theirs] = await both.mobility.for_audience("a-other").corridors_for_subject(
        subject_id=PERSON)

    [(_, alone)] = await Rollup(
        engine, "z-stays", "z-stays").mobility.scoped(build).for_each_unit(subject_id=PERSON)
    [mine] = await alone.corridors_for_subject(subject_id=PERSON)
    assert await save(alone, mine.id, 3) == mine.id
    await alone.relink_trips(subject_id=PERSON, links={START: None})
    await alone.delete_corridors(subject_id=PERSON, corridor_ids=[mine.id])
    assert await alone.corridors_for_subject(subject_id=PERSON) == []
    await alone.delete_corridors(subject_id=PERSON, corridor_ids=[theirs.id])
    with pytest.raises(ValueError, match="another unit"):
        await save(alone, theirs.id, 4)
    with pytest.raises(RuntimeError):
        await save(both.mobility.scoped(build), None, 4)
    assert await held(engine, "a-other") == before

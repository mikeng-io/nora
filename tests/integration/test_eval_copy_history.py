"""A unit copy that registration makes of a place or stay is held at each moment as its source."""

from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.domain.models import PersonRef
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROW_HISTORY,
)
from nora.infra.sql.snapshot_at import seed
from nora.memory import wire
from nora.memory.adapters.query_engine_held import held_at
from nora.persons import Persons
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
    return Policy(rooms), Persons({PERSON: PersonRef(PERSON, "Fixture member")}, {})


async def _held(conn, table: sa.Table, at: datetime) -> dict[int, dict]:
    history = ROW_HISTORY.c
    held = await conn.execute(sa.select(history.row_key, history.image).where(
        held_at(table.name, at), history.op != "delete",
    ))
    return {int(key["id"]): image for key, image in held.all()}


async def test_every_unit_copy_of_a_place_and_stay_is_held_at_each_moment(
    clean_pg_url: str, pg_template: str, tmp_path,
) -> None:
    async with AsyncExitStack() as stack:
        source = create_sql_engine(clean_pg_url)
        stack.push_async_callback(source.dispose)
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
            await conn.execute(sa.insert(PRESENCE_STAYS).values(
                subject_id=PERSON, person_id=PERSON, circle_id="generated-circle",
                build_id=build, build_lineage={}, place_id=place, started_ts=SEEN_MS,
                ended_ts=SEEN_MS, recorded_at=T1, lat=1.0, lng=2.0, radius_m=5, fix_count=3,
            ))
            await conn.execute(sa.update(ROW_HISTORY).values(recorded_at=T1))
        template_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template))
        template = create_sql_engine(template_url)
        stack.push_async_callback(template.dispose)
        await seed(source, template, T2)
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
                    places = dict((await conn.execute(sa.select(
                        PRESENCE_DERIVED_PLACES.c.id, PRESENCE_DERIVED_PLACES.c.unit,
                    ))).all())
                    stays = dict((await conn.execute(sa.select(
                        PRESENCE_STAYS.c.id, PRESENCE_STAYS.c.place_id,
                    ))).all())
                    held_places = await _held(conn, PRESENCE_DERIVED_PLACES, cut)
                    held_stays = await _held(conn, PRESENCE_STAYS, cut)

                assert sorted(places.values()) == sorted(UNITS), places
                assert held_places.keys() == places.keys(), (cut, held_places, places)
                assert all(held_places[key]["id"] == key for key in places)
                assert len(stays) == 2 and held_stays.keys() == stays.keys(), (cut, held_stays)
                assert {key: held_stays[key]["place_id"] for key in stays} == stays

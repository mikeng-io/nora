"""Hold exact search scopes fixed as another unit's history grows."""

from dataclasses import replace
from datetime import timedelta
from functools import partial
from inspect import getsource
from pathlib import Path

import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import _analyze_graph_query_tables, head_revision
from nora.memory import GraphReadBudget, GraphReadTime, wire
from nora.memory.domain.query_engine import LEXICAL_SCOPE_ROWS, SeedWindow
from tests.builders import HONG_KONG
from tests.fixtures.graph_query_shapes import _seed_request_messages, seed_review_probe
from tests.fixtures.graph_query_templates import populated_template, retained_template
from tests.fixtures.graph_query_word_oracle import word_oracle
from tests.infra import test_graph_query_lexical as lexical_fixture
from tests.infra.test_retrieval_scope import AT, READ, ROOM, UNIT

_RESTRICTED_ROWS = 681
_MODEL_SIZES = (_RESTRICTED_ROWS, 3_000, 7_655)
_BACKGROUND = 1_400
_OTHER_UNIT = "exact-scope-background"
_VECTOR = [1.0, *([0.0] * 2047)]
_BUDGET = GraphReadBudget(32, 128, 128, 32, 12)
_COMMON_TERM = "shared orchard delivery note"
_RECIPE = Path(__file__).read_text() + getsource(lexical_fixture._fill)


async def _embed(conn, *, unit, low, high, size, prefix):
    await conn.execute(sa.text("""
        UPDATE graph_search AS s
           SET embedding = (ARRAY[1::real, ((n - :low) * 0.001)::real]
                   || array_fill(0::real, ARRAY[2046]))::halfvec(2048),
               embedding_model = :model
          FROM generate_series(CAST(:low AS integer), CAST(:high AS integer)) n
         WHERE s.unit = :unit AND s.graph_id = :prefix || n
    """), {"unit": unit, "low": low, "high": high, "model": f"exact-{size}", "prefix": prefix})


async def _shape(scenario):
    await lexical_fixture._fill(scenario, LEXICAL_SCOPE_ROWS, varied=True, spaced=True)
    async with scenario.engine.begin() as conn:
        await seed_review_probe(conn, UNIT, 1, _RESTRICTED_ROWS)
        room = f"signal:{ROOM}"
        await conn.execute(sa.update(CLAIM).where(
            CLAIM.c.unit == UNIT, CLAIM.c.id.startswith("fixture-guess:"),
        ).values(
            asserted_at=AT, occurred_at=AT, origin_room=room,
            lineage=Lineage.of({ROW: (message(room),)}).to_json(),
        ))
        await _embed(conn, unit=UNIT, low=1, high=_RESTRICTED_ROWS, size=_RESTRICTED_ROWS,
                     prefix="fixture-guess:")
    low = 1
    for size in _MODEL_SIZES[1:]:
        async with scenario.engine.begin() as conn:
            await _embed(conn, unit=UNIT, low=low, high=low + size - 1, size=size,
                         prefix="unmatched-")
        low += size


async def _grow_background(engine, low, high):
    for first in range(low, high + 1, 500):
        last = min(first + 499, high)
        async with engine.begin() as conn:
            await _seed_request_messages(conn, {"unit": _OTHER_UNIT, "first": first, "last": last})
            model = _MODEL_SIZES[first % len(_MODEL_SIZES)]
            await _embed(conn, unit=_OTHER_UNIT, low=first, high=last, size=model,
                         prefix="unrelated-message:")


async def exact_scope_templates(scenario):
    retained = {scale: await retained_template(f"exact-scope-{scale}") for scale in (1, 10)}
    if any(retained.values()):
        assert all(retained.values()), "retain both scales of the fixed-scope pair"
        return retained

    async def populate(url, scale):
        engine = create_sql_engine(url)
        try:
            if scale == 1:
                await _shape(replace(scenario, engine=engine))
            start = 1 if scale == 1 else _BACKGROUND + 1
            await _grow_background(engine, start, _BACKGROUND * scale)
            await _analyze_graph_query_tables(engine, reader_indexes=True)
            async with engine.connect() as conn:
                placement = (await conn.execute(sa.text("""
                    SELECT count(*) AS foreground_rows,
                           count(DISTINCT split_part(ctid::text, ',', 1)) AS foreground_pages,
                           md5(string_agg(graph_id || ':' || ctid::text, ',' ORDER BY graph_id))
                               AS foreground_placement,
                           count(*) FILTER (WHERE lineage_room IS DISTINCT FROM
                                           nora_graph_lineage_room(lineage)) AS bad_room_keys
                      FROM graph_search WHERE unit = :unit
                """), {"unit": UNIT})).mappings().one()
                assert placement["foreground_rows"] == LEXICAL_SCOPE_ROWS + _RESTRICTED_ROWS
                assert placement["bad_room_keys"] == 0, placement
                return dict(placement)
        finally:
            await engine.dispose()

    one = await populated_template("exact-scope-1", head_revision(), partial(populate, scale=1),
                                   recipe=_RECIPE)
    ten = await populated_template("exact-scope-10", head_revision(), partial(populate, scale=10),
                                   base=one, recipe=one.digest)
    assert one.foreground == ten.foreground, (one.foreground, ten.foreground)
    return {1: one, 10: ten}


async def exact_scope_requests(world):
    access = IdentityAccess(file_persons=world.persons, file_policy=world.policy)
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    graph = wire.graph_query_engine(world.engine, access, lineage, zone=HONG_KONG)
    cases, oracle = {}, {}
    since = AT - timedelta(days=180)
    vector_time = GraphReadTime(AT, event_ceiling=AT, seed_window=SeedWindow(since, AT))

    async def vector(model, expected):
        async with graph.open_audience(READ, frozenset(), vector_time, _BUDGET) as read:
            answer = await read.vector(_VECTOR, model)
        assert answer.status == "ok"
        assert tuple(row.graph_id for row in answer.values) == expected

    async def lexical(at, expected, *, audience):
        time = GraphReadTime(AT, event_ceiling=at, seed_window=SeedWindow(since, at))
        opened = (graph.open_audience(READ, frozenset(), time, _BUDGET) if audience else
                  graph.open_mechanical(UNIT, GraphReadTime(AT, event_ceiling=at), _BUDGET))
        async with opened as read:
            answer = await read.lexical(_COMMON_TERM)
        assert answer.status == "ok"
        assert tuple(row.graph_id for row in answer.values) == expected

    async with world.engine.connect() as conn:
        for size in _MODEL_SIZES:
            model = f"exact-{size}"
            label = (f"vector_restricted_derived_{size}" if size == _RESTRICTED_ROWS
                     else f"vector_exact_{size}")
            expected = tuple(await conn.scalars(sa.text("""
                SELECT graph_id FROM graph_search WHERE unit=:unit AND embedding_model=:model
                ORDER BY (embedding <=> (ARRAY[1::real] ||
                    array_fill(0::real, ARRAY[2047]))::halfvec(2048)) + 0, graph_id LIMIT :slots
            """), {"unit": UNIT, "model": model, "slots": _BUDGET.rows}))
            oracle[label] = expected
            cases[label] = partial(vector, model, expected)
        for size in (7_655, LEXICAL_SCOPE_ROWS):
            label = f"lexical_exact_{size}"
            at = AT - timedelta(days=2) + timedelta(seconds=size)
            scope = tuple(await conn.scalars(sa.text("""
                SELECT graph_id FROM graph_search WHERE unit=:unit AND occurred_at <= :at
            """), {"unit": UNIT, "at": at}))
            expected = await word_oracle(conn, _COMMON_TERM, scope, unit=UNIT, at=at,
                                         slots=_BUDGET.rows)
            oracle[label] = expected
            cases[label] = partial(lexical, at, expected, audience=True)
        # Without an audience the words are weighed in every room.
        expected = await word_oracle(conn, _COMMON_TERM, scope, unit=UNIT, at=at,
                                     slots=_BUDGET.rows, every_room=True)
        oracle["lexical_common_all_rooms"] = expected
        cases["lexical_common_all_rooms"] = partial(lexical, at, expected, audience=False)
    return cases, oracle

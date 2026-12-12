"""Synthetic cutover cohort. No fixture rows are captured from a deployment."""

from datetime import UTC, date, datetime, timedelta
from itertools import batched
from math import sqrt
from random import Random

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH
from nora.infra.sql.schema import METADATA
from nora.memory.domain.query_engine import EXACT_VECTOR_SCOPE_ROWS
from tests.integration.snapshot_rows import ROWS

HEALTH_ROWS = 2_340_000
REGISTRY_ROWS = 2_400_000
MESSAGE_ROWS = 29_960


async def _registered_health(conn: AsyncConnection, rows: int) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'health:' || n, 'cutover-' ||
            CASE WHEN n % 10 < 6 THEN 1 WHEN n % 10 < 9 THEN 2 ELSE 3 END, 'item'
          FROM generate_series(1, :rows) n
    """), {"rows": rows})
    await conn.execute(sa.text("""
        INSERT INTO source_health (
            source, scope, event, outcome, at_ms, graph_id, unit, occurred_at, asserted_at
        )
        SELECT 'presence', 'scope-' || (n % 12), 'poll', 'ok', 1760000000000+n,
            'health:' || n, 'cutover-' ||
            CASE WHEN n % 10 < 6 THEN 1 WHEN n % 10 < 9 THEN 2 ELSE 3 END,
            to_timestamp((1760000000000+n)/1000.0), to_timestamp((1760000000000+n)/1000.0)
          FROM generate_series(1, :rows) n
    """), {"rows": rows})


async def _messages(conn: AsyncConnection, count: int) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'message:' || n, 'cutover-' || (1+n%3), 'item' FROM generate_series(1, :n) n
    """), {"n": count})
    await conn.execute(sa.text("""
        INSERT INTO messages (
            platform, conversation_id, conversation_type, sender_id, body, ts,
            graph_id, unit, origin_room, identities, occurred_at, asserted_at
        )
        SELECT 'signal', 'generated-cutover-' || n%9, 'group', 'fixture-' || n%50,
            'generated conversation ' || n%40 || ' indexed text ' || n,
            1760000000000+n, 'message:' || n, 'cutover-' || (1+n%3),
            'generated-cutover-' || n%9, ARRAY['fixture-' || n%50],
            to_timestamp((1760000000000+n)/1000.0), to_timestamp((1760000000000+n)/1000.0)
          FROM generate_series(1, :n) n
    """), {"n": count})


async def _legacy_touches(conn: AsyncConnection) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        SELECT 'touch:' || n, m.unit, 'item'
          FROM generate_series(1, 40) n JOIN messages m ON m.id = n
    """))
    await conn.execute(sa.text("""
        INSERT INTO message_reaction (message_id, sender_id, emoji, ts, graph_id, unit)
        SELECT m.id, 'historical-sender', 'ok', m.ts+1, 'touch:' || m.id, m.unit
          FROM messages m WHERE m.id BETWEEN 1 AND 20
    """))
    await conn.execute(sa.text("""
        INSERT INTO message_delete (message_id, sender_id, ts, graph_id, unit)
        SELECT m.id, 'historical-sender', m.ts+2, 'touch:' || m.id, m.unit
          FROM messages m WHERE m.id BETWEEN 21 AND 40
    """))


async def _kind_rows(conn: AsyncConnection, name: str, count: int) -> None:
    table = METADATA.tables[name]
    registry = METADATA.tables["registry"]
    for batch in batched(range(count), 500):
        rows = [{**ROWS[name](n), "unit": "cutover-1"} for n in batch]
        await conn.execute(sa.insert(registry), [
            {"id": row["id"], "unit": row["unit"], "kind": name} for row in rows
        ])
        await conn.execute(sa.insert(table), rows)


async def _aggregates(conn: AsyncConnection, count: int) -> None:
    await conn.execute(sa.insert(METADATA.tables["rollup_build"]).values(ROWS["rollup_build"](0)))
    registry = METADATA.tables["registry"]
    for batch in batched(range(count), 500):
        rows = []
        for n in batch:
            sample = ROWS["rollup_tie"](n)
            rows.append({**sample, "build_id": ROWS["rollup_build"](0)["id"],
                         "graph_id": f"aggregate:{n}", "unit": "cutover-1"})
        await conn.execute(sa.insert(registry), [
            {"id": row["graph_id"], "unit": row["unit"], "kind": "aggregate"} for row in rows
        ])
        await conn.execute(sa.insert(METADATA.tables["rollup_tie"]), rows)


async def populate_cutover_fixture(conn: AsyncConnection) -> None:
    """A skewed 2.4M-row registry, with matching held source rows and history."""
    await _registered_health(conn, HEALTH_ROWS)
    await _messages(conn, MESSAGE_ROWS)
    await _legacy_touches(conn)
    await _kind_rows(conn, "claim", 5_000)
    await _kind_rows(conn, "entity", 5_000)
    await _aggregates(conn, 20_000)
    await conn.execute(sa.text("""
        INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
        SELECT 'cutover-' || (1 + n % 3), 'initial:' || n, clock_timestamp(),
               jsonb_build_object('message:' || n, 'messages')
          FROM generate_series(1, 2000) n
    """))
    await conn.execute(sa.text("""
        UPDATE claim SET state = 'retired'
         WHERE id IN (SELECT id FROM claim ORDER BY id LIMIT 500)
    """))
    await conn.execute(sa.text("""
        UPDATE graph_search
           SET embedding = (ARRAY[1::real] || array_fill(0::real, ARRAY[2047]))::halfvec(2048),
               embedding_model = 'generated', embedded_at = 1760000000000,
               embed_attempts = 1, embed_error = 'fixture', embed_input = 'text'
         WHERE graph_id IN (SELECT graph_id FROM graph_search ORDER BY graph_id LIMIT 500)
    """))


REVIEW_PROBE_NOW = datetime(2027, 1, 1, tzinfo=UTC)
COMMON_REVIEW_TERM = "generated repeated review token"
RECALL_MODEL = "fixture-recall-model"
DENSE_FIXTURE_ROWS = EXACT_VECTOR_SCOPE_ROWS + 512
_RECALL_WIDTH = 64
_RECALL_QUERIES = 30


async def seed_review_probe(conn: AsyncConnection, unit: str, first: int, last: int) -> None:
    params = {"unit": unit, "first": first, "last": last,
              "phrase": COMMON_REVIEW_TERM, "now": REVIEW_PROBE_NOW}
    await conn.execute(
        sa.text("""
        INSERT INTO registry(id, unit, kind, table_name)
        SELECT 'fixture-guess:' || n, :unit, 'claim', 'claim'
        FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
    """),
        params,
    )
    await conn.execute(
        sa.text("""
        INSERT INTO claim(id, unit, kind, basis, state, writer, part,
                          reasoning, confidence, exposure, content, prediction, asserted_at,
                          window_end, origin_room)
        SELECT 'fixture-guess:' || n, :unit, 'claim', 'inferred', 'live', 'synthetic', 'guess',
               'abduced', 'low', 'internal', jsonb_build_object('text', CAST(:phrase AS text)),
               'generated prediction', CAST(:now AS timestamptz) - interval '2 days',
               CAST(:now AS timestamptz)
               + CASE WHEN n = 1 THEN interval '-1 day' ELSE interval '1 day' END,
               'signal:retrieval-room'
          FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
    """),
        params,
    )
    await conn.execute(sa.text("ANALYZE claim"))
    await conn.execute(sa.text("ANALYZE registry"))
    await conn.execute(sa.text("ANALYZE graph_search"))


async def seed_ann_probe(
    conn: AsyncConnection, unit: str, excluded_people: str | tuple[str, ...], *, nearer: int = 19,
    total: int = 700, after: int = 0, diverse: bool = False, embeddings: bool = True,
) -> None:
    await seed_review_probe(conn, unit, after + 1, total)
    if after == 0:
        people = (excluded_people,) if isinstance(excluded_people, str) else excluded_people
        await conn.execute(sa.text("""
            UPDATE claim SET excluded_identities = CAST(:people AS text[])
            WHERE unit = :unit AND id IN (
                SELECT 'fixture-guess:' || n
                FROM generate_series(2, CAST(:last_nearer AS integer)) n
            )
        """), {"unit": unit, "people": list(people), "last_nearer": nearer + 1})
    if not embeddings:
        return
    await conn.execute(sa.text("""
        WITH sample AS (
            SELECT graph_id, split_part(graph_id, ':', 2)::integer AS n
              FROM graph_search
             WHERE unit = :unit AND table_name = 'claim' AND graph_id LIKE 'fixture-guess:%'
        )
        UPDATE graph_search AS search SET embedding = (
            CASE
                WHEN n = 1 THEN ARRAY[0.99::real, 0.01::real, 0::real, 0::real]
                WHEN n <= :last_nearer THEN ARRAY[1::real, 0::real, 0::real, 0::real]
                WHEN :diverse THEN ARRAY[0::real, 1::real,
                    sin(n * 1.23)::real, cos(n * 4.56)::real]
                ELSE ARRAY[0::real, 1::real, 0::real, 0::real]
            END || array_fill(0::real, ARRAY[2044])
        )::halfvec(2048), embedding_model = 'fixture-model'
        FROM sample WHERE search.unit = :unit AND search.graph_id = sample.graph_id AND n > :after
    """), {"unit": unit, "last_nearer": nearer + 1, "after": after, "diverse": diverse})
    await conn.execute(sa.text("ANALYZE graph_search"))


REQUEST_SHAPES = {"small": (3_398, 0, 0), "large": (8_400, 1_200_000, 20_562)}
REAL_UNIT_MESSAGES = 14_000


async def seed_request_history(
    engine: AsyncEngine, unit: str, size: str, *, multiplier: int = 1, after: int = 0,
    vectors: bool = False, real_unit_growth: bool = False,
) -> None:
    messages, health, daybooks = REQUEST_SHAPES[size]
    if real_unit_growth:
        messages = REAL_UNIT_MESSAGES
    last_message = messages * multiplier
    # Let the message triggers release the per-item locks between batches.
    for first in range(1 + messages * after, last_message + 1, 1_000):
        query = {"unit": unit, "first": first, "last": min(last_message, first + 999)}
        async with engine.begin() as conn:
            await _seed_request_messages(conn, query, room_lineage=not real_unit_growth)
            if vectors:
                await _embed_unrelated_messages(conn, query, clustered=True)
    last_health = health * multiplier
    for first in range(1 + health * after, last_health + 1, 20_000):
        async with engine.begin() as conn:
            await _seed_request_health(conn, unit, first, min(last_health, first + 19_999))
    for first in range(daybooks * after, daybooks * multiplier, 500):
        async with engine.begin() as conn:
            await _seed_request_daybooks(conn, unit, first, min(daybooks * multiplier, first + 500))
    last_graph = messages // 16 * multiplier
    for first in range(messages // 16 * after, last_graph, 500):
        async with engine.begin() as conn:
            await _seed_unrelated_graph(
                conn, unit, first, min(last_graph, first + 500),
                room_lineage=not real_unit_growth,
            )
    if not vectors:
        async with engine.begin() as conn:
            for table in ("registry", "messages", "graph_search"):
                await conn.execute(sa.text(f"ANALYZE {table}"))


async def _seed_request_messages(
    conn: AsyncConnection, query: dict, *, room_lineage: bool = False,
) -> None:
    await conn.execute(sa.text("""
        INSERT INTO registry(id, unit, kind, table_name)
        SELECT 'unrelated-message:' || n, :unit, 'item', 'messages'
          FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
    """), query)
    await conn.execute(sa.text("""
        INSERT INTO registry(id, unit, kind, table_name)
        SELECT 'unrelated-exchange:' || n, :unit, 'aggregate', 'graph_exchange'
          FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
    """), query)
    await conn.execute(sa.text("""
        WITH source AS (
            SELECT n, 'signal:unrelated-room-' || n % 40 AS room_key,
                   'Generated unrelated transcript ' || n AS body,
                   1764000000000 + n AS ts,
                   CASE WHEN :room_lineage THEN jsonb_build_object('row', jsonb_build_array(
                       jsonb_build_array('message'::text, NULL::text,
                                         'signal:unrelated-room-' || n % 40)
                   )) ELSE '{}'::jsonb END AS lineage
              FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
        ), inserted AS (
            INSERT INTO messages(platform, conversation_id, conversation_type, sender_id, body, ts,
                                 unit, graph_id, origin_room, occurred_at, lineage)
            SELECT 'signal', 'unrelated-room-' || n % 40, 'group', 'fixture-sender-' || n % 130,
                   body, ts, :unit, 'unrelated-message:' || n, room_key,
                   to_timestamp(ts / 1000.0), lineage
              FROM source
            RETURNING id, graph_id, ts, unit
        )
        INSERT INTO graph_exchange(unit, graph_id, platform, conversation_id, text,
                                   first_ts, first_id, last_ts, last_id, members,
                                   origin_room, lineage, occurred_at, asserted_at, valid_from,
                                   valid_to)
        SELECT inserted.unit, 'unrelated-exchange:' || substring(inserted.graph_id from 19),
               'signal', 'unrelated-room-' || substring(inserted.graph_id from 19)::integer % 40,
               'Unknown: ' || source.body, inserted.ts, inserted.id, inserted.ts, inserted.id,
               ARRAY[inserted.graph_id], source.room_key, source.lineage,
               to_timestamp(inserted.ts / 1000.0), to_timestamp(inserted.ts / 1000.0),
               to_timestamp(inserted.ts / 1000.0), to_timestamp(inserted.ts / 1000.0)
          FROM inserted JOIN source ON inserted.graph_id = 'unrelated-message:' || source.n
    """), {**query, "room_lineage": room_lineage})


async def _embed_unrelated_messages(
    conn: AsyncConnection, bounds: dict, *, clustered: bool = False,
) -> None:
    await conn.execute(sa.text("""
        WITH positions AS (
            SELECT n, n % 40 AS room, CASE WHEN n % 160 = 1 THEN 0.004 + 0.003 * abs(sin(n))
                   ELSE 0.12 + 0.02 * (n % 40) + 0.16 * abs(sin(n * 0.735)) END AS angle
            FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
        )
        UPDATE graph_search AS search
        SET embedding = (CASE WHEN :clustered THEN ARRAY[
            cos(angle)::real, (sin(angle) * cos(room * 0.615))::real,
            (sin(angle) * sin(room * 0.615))::real]
            || ARRAY(SELECT ((CASE WHEN n % 160 = 1 THEN 0.0002 ELSE 0.02 END)
                             * sin(room * d + n * 0.0007))::real
                       FROM generate_series(1, 13) d)
            || array_fill(0::real, ARRAY[2032])
            ELSE ARRAY[0::real, -1::real, sin(n * 1.23)::real, cos(n * 4.56)::real]
                 || array_fill(0::real, ARRAY[2044]) END)::halfvec(2048),
            embedding_model = 'fixture-model'
        FROM positions
        WHERE search.unit = :unit AND search.graph_id = 'unrelated-exchange:' || n
    """), {**bounds, "clustered": clustered})


async def cluster_foreground_vectors(conn: AsyncConnection, unit: str, total: int = 700, *,
                                     wide_tie: bool = False, first: int = 21) -> None:
    await conn.execute(sa.text("""
        WITH positions AS (
            SELECT n,
                   CASE WHEN n BETWEEN 701 AND :tie_end
                        THEN 0.0103 + (n - 701) * CAST(:tie_step AS double precision)
                        ELSE 0.025 + 0.01 * (n % 5) + 0.15 * abs(sin(n * 0.29)) END AS angle,
                   CASE WHEN n BETWEEN 701 AND :tie_end THEN (n - 701) * 0.0004
                        ELSE n * 0.625 END AS direction,
                   CASE WHEN n BETWEEN 701 AND :tie_end THEN 0.0001 ELSE 0.01 END AS jitter
            FROM generate_series(CAST(:first AS integer), CAST(:total AS integer)) n
        )
        UPDATE graph_search AS search
        SET embedding = (CASE WHEN n = 1 THEN ARRAY[0.99::real, 0.01::real]
                || array_fill(0::real, ARRAY[2046])
            WHEN n <= 20 THEN ARRAY[1::real] || array_fill(0::real, ARRAY[2047])
            ELSE ARRAY[cos(angle)::real, (sin(angle) * cos(direction))::real,
                               (sin(angle) * sin(direction))::real]
                         || ARRAY(SELECT (jitter * sin(n * 0.001 * d))::real
                                    FROM generate_series(1, 13) d)
                         || array_fill(0::real, ARRAY[2032]) END)::halfvec(2048),
            embedding_model = 'fixture-model'
        FROM positions WHERE search.unit = :unit AND search.graph_id = 'fixture-guess:' || n
    """), {"unit": unit, "first": first, "total": total, "tie_end": 860 if wide_tie else 760,
           "tie_step": 0.00006 if wide_tie else 0.0003})


def _normal(values):
    length = sqrt(sum(value * value for value in values))
    return [value / length for value in values]


def _full_recall_vector(leading):
    # Keep the leading order informative while giving the full-vector score real tail signal.
    trailing = [0.08 * value for value in leading[:16]]
    return [*leading, *([0.0] * 192), *trailing, *([0.0] * 1776)]


async def seed_distinguishable_recall(conn, unit):
    """Thirty non-axis queries surrounded by neighbours with graded distances."""
    rng = Random(312_941)
    centers = [_normal([rng.gauss(0, 1) for _ in range(_RECALL_WIDTH)])
               for _ in range(_RECALL_QUERIES)]
    first = 701
    count = 100 * _RECALL_QUERIES
    await seed_review_probe(conn, unit, first, first + count - 1)
    search = GRAPH_SEARCH.c
    statement = (sa.update(GRAPH_SEARCH)
                 .where(search.unit == unit, search.graph_id == sa.bindparam("sample_id"))
                 .values(embedding=sa.bindparam("sample_vector"), embedding_model=RECALL_MODEL))
    for batch in batched(range(count), 100):
        rows = []
        for position in batch:
            ring, cluster = divmod(position, _RECALL_QUERIES)
            center = centers[cluster]
            noise = [rng.gauss(0, 1) for _ in center]
            dot = sum(x * y for x, y in zip(noise, center, strict=True))
            direction = _normal([x - dot * y for x, y in zip(noise, center, strict=True)])
            radius = 0.060 + ring * 0.0055
            vector = _normal([a + radius * b for a, b in zip(center, direction, strict=True)])
            rows.append({"sample_id": f"fixture-guess:{position + first}",
                         "sample_vector": _full_recall_vector(vector)})
        await conn.execute(statement, rows)
    return [_full_recall_vector(center) for center in centers]


async def grow_distinguishable_recall_scope(conn, unit, total, *, after=3000):
    """Add in-scope vectors outside the original query neighbourhoods."""
    first, last = 701 + after, 700 + total
    await seed_review_probe(conn, unit, first, last)
    await conn.execute(sa.text("""
        UPDATE graph_search AS search
        SET embedding = (ARRAY(
            SELECT (sin(d * (1.21 + n * 0.00072)) + cos(d * n * 0.0319))::real
            FROM generate_series(1, 64) d
        ) || array_fill(0::real, ARRAY[1984]))::halfvec(2048),
        embedding_model = :model
        FROM generate_series(CAST(:first AS integer), CAST(:last AS integer)) n
        WHERE search.unit = :unit AND search.graph_id = 'fixture-guess:' || n
    """), {"unit": unit, "first": first, "last": last, "model": RECALL_MODEL})


async def _seed_unrelated_graph(
    conn: AsyncConnection, unit: str, start: int, end: int, *, room_lineage: bool = True,
) -> None:
    registry = METADATA.tables["registry"]
    for batch in batched(range(start, end), 500):
        planes = {n: _unrelated_room_planes(unit, n, room_lineage) for n in batch}
        entity = [{**ROWS["entity"](n), **planes[n], "id": f"unrelated-entity:{n}"} for n in batch]
        prior = [{**ROWS["claim"](n), **planes[n], "id": f"unrelated-prior:{n}"} for n in batch]
        claims = [{**ROWS["claim"](n), **planes[n], "id": f"unrelated-claim:{n}",
                   "replaces": f"unrelated-prior:{n}"} for n in batch]
        edges = [{**ROWS["edge"](n), **planes[n], "id": f"unrelated-edge:{n}",
                  "src_id": f"unrelated-claim:{n}", "dst_id": f"unrelated-entity:{n}"}
                 for n in batch]
        social = [{**ROWS["social_item"](n), **planes[n], "graph_id": f"unrelated-social:{n}",
                   "person": f"unrelated-person-{n % 130}", "caption": "Generated social content"}
                  for n in batch]
        for table, kind, rows in (("entity", "entity", entity), ("claim", "claim", prior),
                                  ("claim", "claim", claims), ("edge", "edge", edges),
                                  ("social_item", "item", social)):
            await conn.execute(sa.insert(registry), [
                {"id": row.get("graph_id", row["id"]), "kind": kind, "table_name": table,
                 "unit": unit} for row in rows
            ])
            await conn.execute(sa.insert(METADATA.tables[table]), rows)
        claim = METADATA.tables["claim"]
        await conn.execute(sa.update(claim).where(claim.c.unit == unit,
                           claim.c.id.in_([row["id"] for row in prior])).values(state="superseded"))


def _unrelated_room_planes(unit: str, n: int, room_lineage: bool) -> dict:
    room = f"signal:unrelated-room-{n % 40}"
    return {"unit": unit, "origin_room": room,
            "lineage": Lineage.of({ROW: (message(room),)}).to_json() if room_lineage else {}}


async def _seed_request_health(conn: AsyncConnection, unit: str, start: int, end: int) -> None:
    params = {"unit": unit, "start": start, "end": end}
    await conn.execute(sa.text("""
        INSERT INTO registry(id, unit, kind, table_name)
        SELECT 'unrelated-health:' || n, :unit, 'item', 'source_health'
          FROM generate_series(CAST(:start AS integer), CAST(:end AS integer)) n
    """), params)
    await conn.execute(sa.text("""
        INSERT INTO source_health(source, scope, event, outcome, at_ms,
                                  unit, graph_id, occurred_at)
        SELECT 'presence', 'unrelated-scope-' || n % 40, 'poll', 'ok', 1764000000000 + n,
               :unit, 'unrelated-health:' || n, to_timestamp((1764000000000 + n) / 1000.0)
          FROM generate_series(CAST(:start AS integer), CAST(:end AS integer)) n
    """), params)


async def _seed_request_daybooks(conn: AsyncConnection, unit: str, start: int, end: int) -> None:
    if start == 0:
        build = ROWS["rollup_build"](0)
        await conn.execute(sa.insert(METADATA.tables["rollup_build"]).values(build))
    for batch in batched(range(start, end), 500):
        rows = [
            {**ROWS["rollup_daybook"](index), "unit": unit, "graph_id": f"daybook:{index}",
             "person_id": f"unrelated-person-{index % 130}",
             "local_date": (date(2024, 1, 1) + timedelta(days=index // 130)).isoformat()}
            for index in batch
        ]
        await conn.execute(sa.insert(METADATA.tables["registry"]), [
            {"id": row["graph_id"], "unit": unit,
             "kind": "aggregate", "table_name": "rollup_daybook"}
            for row in rows
        ])
        await conn.execute(sa.insert(METADATA.tables["rollup_daybook"]), rows)

"""Derive matched search heaps from the preserved synthetic acceptance databases."""
import asyncio
import json
from datetime import timedelta
from inspect import getsource
from itertools import batched
from time import perf_counter

import psycopg
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import (
    _analyze_graph_query_tables,
    _vacuum_search_room_key,
    head_revision,
)
from tests.fixtures.graph_query_cases import request_foreground_templates
from tests.fixtures.graph_query_shapes import (
    REAL_UNIT_MESSAGES,
    REQUEST_SHAPES,
    _seed_request_daybooks,
    _seed_request_health,
)
from tests.fixtures.graph_query_templates import (
    persistent_fixture_url,
    populated_template,
    retained_template,
)
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import UNIT

_VECTOR = "idx_graph_search_embedding_256"


def _dsn(url):
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def _reset_heap(url, source=None):
    """Retain all native tables and reload only the synthetic search projection."""
    with psycopg.connect(_dsn(url), connect_timeout=5) as target, target.cursor() as to:
        to.execute("CREATE TEMP TABLE layout_prefix (LIKE graph_search)")
        if source is None:
            to.execute("INSERT INTO layout_prefix SELECT * FROM graph_search")
        else:
            with (
                psycopg.connect(_dsn(source), connect_timeout=5) as origin,
                origin.cursor() as cursor,
                cursor.copy("COPY graph_search TO STDOUT (FORMAT BINARY)") as output,
                to.copy("COPY layout_prefix FROM STDIN (FORMAT BINARY)") as copy,
            ):
                for chunk in output:
                    copy.write(chunk)
            to.execute("""
                SELECT count(*) FROM layout_prefix p
                LEFT JOIN graph_search s USING (graph_id, unit)
                WHERE ROW(p.*) IS DISTINCT FROM ROW(s.*)
            """)
            (mismatch,) = to.fetchone()
            assert not mismatch, {"prefix_payload_mismatches": mismatch}
            to.execute("""
                CREATE TEMP TABLE layout_tail AS SELECT s.* FROM graph_search s
                WHERE NOT EXISTS (
                    SELECT 1 FROM layout_prefix p
                    WHERE (p.graph_id, p.unit) = (s.graph_id, s.unit)
                )
            """)
        to.execute("SELECT pg_get_indexdef(%s::regclass)", (_VECTOR,))
        (vector_definition,) = to.fetchone()
        to.execute("SET LOCAL max_parallel_maintenance_workers = 0")
        to.execute("DROP INDEX idx_graph_search_embedding_256")
        to.execute("TRUNCATE graph_search")
        to.execute("""
            INSERT INTO graph_search SELECT * FROM layout_prefix
            ORDER BY unit COLLATE "C", graph_id COLLATE "C"
        """)
        if source is not None:
            to.execute("""
                INSERT INTO graph_search SELECT * FROM layout_tail
                ORDER BY unit COLLATE "C", graph_id COLLATE "C"
            """)
        to.execute(vector_definition)
        to.execute("""
            SELECT count(*), count(DISTINCT split_part(s.ctid::text, ',', 1)),
                   md5(string_agg(s.unit || '/' || s.graph_id || ':' || s.ctid::text,
                                  ',' ORDER BY s.unit, s.graph_id))
            FROM graph_search s JOIN layout_prefix p USING (graph_id, unit)
        """)
        count, pages, signature = to.fetchone()
        return {"prefix_rows": count, "prefix_pages": pages, "prefix_placement": signature}

async def _database_proofs(url):
    db = create_sql_engine(url)
    try:
        async with db.connect() as conn:
            result = (await conn.execute(sa.text("""
                SELECT count(*) AS search_rows,
                       count(*) FILTER (WHERE lineage_room IS DISTINCT FROM
                         nora_graph_lineage_room(lineage)) AS bad_room_keys
                FROM graph_search
            """))).mappings().one()
            pages = (await conn.execute(sa.text("""
                SELECT relpages AS heap_pages, relallvisible AS all_visible_heap_pages
                FROM pg_class WHERE oid = 'graph_search'::regclass
            """))).mappings().one()
            focus = (await conn.execute(sa.text("""
                SELECT count(*) AS foreground_rows,
                       count(DISTINCT split_part(ctid::text, ',', 1)) AS foreground_pages,
                       md5(string_agg(graph_id || ':' || ctid::text, ',' ORDER BY graph_id))
                           AS foreground_placement
                FROM graph_search WHERE unit = :unit AND graph_id NOT LIKE 'unrelated-%'
            """), {"unit": UNIT})).mappings().one()
            return dict(result) | dict(pages) | dict(focus)
    finally:
        await db.dispose()


async def shift_search_messages(db, keys, at, *, far_from_query=False):
    """Shift synthetic messages and their search planes on a disposable clone."""
    from tests.fixtures.graph_query_vector_probe import (
        _remove_vector_index,
        fixture_vector_index_ddl,
    )

    url = db.url.render_as_string(hide_password=False)
    before = await _database_proofs(url)
    definition = await _remove_vector_index(db)
    changed = 0
    for batch in batched(keys, 2_000):
        async with db.begin() as conn:
            await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
            result = await conn.execute(sa.text("""
                WITH changed AS (
                    UPDATE messages m SET occurred_at = :at,
                        ts = CAST(extract(epoch FROM CAST(:at AS timestamptz)) * 1000 AS bigint)
                             + (m.ts % 86400000)
                    WHERE m.unit = :unit AND m.graph_id = ANY(CAST(:keys AS text[]))
                    RETURNING m.graph_id, m.unit, m.occurred_at
                )
                UPDATE graph_search s SET occurred_at = changed.occurred_at,
                    embedding = CASE WHEN :far THEN (
                        ARRAY[-0.8::real,
                              (0.6 * cos(split_part(s.graph_id, ':', 2)::integer * 0.13))::real,
                              (0.6 * sin(split_part(s.graph_id, ':', 2)::integer * 0.13))::real]
                        || array_fill(0::real, ARRAY[2045]))::halfvec(2048)
                        ELSE s.embedding END
                FROM changed WHERE (s.unit, s.graph_id) = (changed.unit, changed.graph_id)
                  AND s.embedding IS NOT NULL AND s.lineage_room = ''
            """), {"unit": UNIT, "keys": list(batch), "at": at, "far": far_from_query})
            changed += result.rowcount
    async with db.begin() as conn:
        await fixture_vector_index_ddl(conn, definition)
    assert changed == len(keys), (changed, len(keys))
    # Large fixture updates can start an autovacuum before explicit
    # preparation. Let that worker leave the cloned heap before the
    # production command takes its short lock.
    waits = await _wait_for_search_autovacuum(db)
    try:
        await asyncio.to_thread(_vacuum_search_room_key, url)
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        await asyncio.sleep(1)
        await asyncio.to_thread(_vacuum_search_room_key, url)
    after = await _database_proofs(url)
    for key in ("foreground_rows", "foreground_pages", "foreground_placement", "search_rows"):
        assert before[key] == after[key], (key, before, after)
    assert not after["bad_room_keys"]
    assert after["heap_pages"] == after["all_visible_heap_pages"]
    return after | {"shifted_messages": changed, "shifted_at": at.isoformat(),
                    "far_from_query": far_from_query, "autovacuum_wait_seconds": waits}


async def _wait_for_search_autovacuum(db):
    for waited in range(61):
        async with db.connect() as conn:
            running = await conn.scalar(sa.text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_locks l JOIN pg_stat_activity a USING (pid)
                    WHERE l.relation = 'graph_search'::regclass AND l.granted
                      AND a.datname = current_database() AND a.backend_type = 'autovacuum worker'
                )
            """))
        if not running:
            return waited
        await asyncio.sleep(1)
    raise AssertionError("fixture graph_search autovacuum did not finish within 60 seconds")


async def populate_in_window_search_cohort(db, scale):
    keys = tuple(f"unrelated-message:{n}" for n in range(1, REAL_UNIT_MESSAGES * scale + 1))
    return await shift_search_messages(db, keys, NOW - timedelta(days=30), far_from_query=True)


async def request_growth_templates(scenario, size, *, real_unit_growth=False):
    """Reuse one pair with identical foreground keys and physical placement."""
    if persistent_fixture_url() is None:
        return {}
    if real_unit_growth:
        retained = {
            scale: await retained_template(f"request-growth-real-unit-{size}-{scale}")
            for scale in (1, 10)
        }
        if any(retained.values()):
            assert all(retained.values()), "retain both scales of the same fixture pair"
            return retained
    if size == "large" and real_unit_growth:
        small = await request_growth_templates(scenario, "small", real_unit_growth=True)
        return await _large_templates(small)
    old = await request_foreground_templates(scenario, size, real_unit_growth=real_unit_growth)
    one = old[1]
    source = make_url(one.cache_url).set(database=one.name).render_as_string(hide_password=False)
    fixed = {}
    for scale in (1, 10):
        async def rebuild(url, scale=scale):
            started = perf_counter()
            proof = await asyncio.to_thread(_reset_heap, url, source if scale == 10 else None)
            rebuilt = perf_counter() - started
            started = perf_counter()
            await asyncio.to_thread(_vacuum_search_room_key, url)
            proof.update(await _database_proofs(url))
            proof["heap_rebuild_s"] = rebuilt
            proof["vacuum_s"] = perf_counter() - started
            assert proof["bad_room_keys"] == 0, proof
            assert proof["heap_pages"] == proof["all_visible_heap_pages"], proof
            return old[scale].foreground | {"layout_proof": json.dumps(proof)}
        layout = "request-growth-real-unit" if real_unit_growth else "request-growth"
        fixed[scale] = await populated_template(
            f"{layout}-{size}-{scale}", head_revision(), rebuild, base=old[scale],
            recipe=getsource(_reset_heap) + getsource(_database_proofs)
                + one.digest + old[scale].digest,
        )
    a, b = (json.loads(fixed[scale].foreground["layout_proof"]) for scale in (1, 10))
    for name in ("prefix_rows", "prefix_pages", "prefix_placement",
                 "foreground_rows", "foreground_pages", "foreground_placement"):
        assert a[name] == b[name], (name, a, b)
    return fixed


async def _extend_large_history(url, scale):
    _, health, daybooks = REQUEST_SHAPES["large"]
    db = create_sql_engine(url)
    try:
        for first in range(1, health * scale + 1, 20_000):
            async with db.begin() as conn:
                await _seed_request_health(conn, UNIT, first, min(first + 19_999, health * scale))
        for first in range(0, daybooks * scale, 500):
            async with db.begin() as conn:
                await _seed_request_daybooks(conn, UNIT, first, min(first + 500, daybooks * scale))
        await _analyze_graph_query_tables(db, reader_indexes=True)
        await asyncio.to_thread(_vacuum_search_room_key, url)
    finally:
        await db.dispose()


async def _large_templates(small):
    """Add the large cohort's health and daybook history to the verified pair."""
    large = {}
    for scale, base in small.items():
        async def append(url, scale=scale, base=base):
            before = json.loads(base.foreground["layout_proof"])
            started = perf_counter()
            await _extend_large_history(url, scale)
            after = await _database_proofs(url)
            for key in ("foreground_rows", "foreground_pages", "foreground_placement",
                        "search_rows", "heap_pages", "all_visible_heap_pages", "bad_room_keys"):
                assert after[key] == before[key], (key, before, after)
            return base.foreground | {
                "layout_proof": json.dumps(before | after),
                "history_append_ms": round(1000 * (perf_counter() - started)),
                "search_template": base.name,
            }

        large[scale] = await populated_template(
            f"request-growth-real-unit-large-{scale}", head_revision(), append, base=base,
            recipe=getsource(_extend_large_history) + getsource(_large_templates) + base.digest,
        )
    return large

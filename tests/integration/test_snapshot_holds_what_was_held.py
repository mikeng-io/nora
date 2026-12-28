"""Write, revise and retire across every migrated store, snapshot twice, get EXACTLY what was held.

WHAT IS HELD is read from the live tables (`to_jsonb` of every row), never `row_history`;
equality is of whole row sets, so one row too many, too few or with a later value fails."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.media import MediaBlob
from nora.infra.sql import create_sql_engine, graph_search_embed
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    MEDIA_ITEM,
    REGISTRY,
)
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.history import APPEND_ONLY, CAPTURE_SETTING, HISTORY_TABLES
from nora.infra.sql.media_items import derive_media_items
from nora.infra.sql.migrations_runner import (
    prepare_graph_query_schema,
    run_migrations,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import EMBEDDING_DIMENSIONS, MESSAGES, ROW_HISTORY
from nora.infra.sql.snapshot_at import SnapshotRefusedError, copied_tables, plan
from nora.memory import BEFORE_THE_GRAPH
from nora.memory.adapters.graph_search import rebuild_graph_search
from nora.subject import sandbox_as_of
from tests.infra.test_item_registration import _PERSON, _ROOM, _UNIT, _registration, _Writer
from tests.integration.snapshot_rows import APPEND, DERIVED, MS0, REVISE, ROWS

#: The edit of message 2 that the prune cascades away.
PRUNED_EDIT = 3100


def test_the_fixture_covers_every_restorable_table() -> None:
    assert set(ROWS) == set(REVISE) == set(HISTORY_TABLES)
    assert set(APPEND) == set(APPEND_ONLY)


def _table(name: str) -> sa.Table:
    from nora.infra.sql.schema import METADATA
    return METADATA.tables[name]


def _key(table: str, row: dict[str, Any]) -> list[Any]:
    t = _table(table)
    return [t.c[c] == row[c] for c in HISTORY_TABLES[table]]


#: The kind tables `_write` also seeds registry parents for (and an edge's
#: endpoints) — the same registry+row write the store makes.
_GRAPH_TABLES = ("entity", "claim", "intention", "edge")


async def _write(conn: Any, table: str, i: int) -> None:
    row = ROWS[table](i)
    if table in _GRAPH_TABLES:
        parents = [{"id": row["id"], "unit": row["unit"], "kind": row["kind"], "table_name": table}]
        parents += [{
            "id": row[e], "unit": row["unit"], "kind": "entity", "table_name": "entity",
        }
                    for e in ("src_id", "dst_id") if table == "edge"]
        await conn.execute(sa.insert(_table("registry")).values(parents))
    if table.startswith("rollup_") and "unit" in row:
        graph_id = f"generated:{table}:{i}"
        await conn.execute(sa.insert(_table("registry")).values(
            id=graph_id, unit=row["unit"], kind="aggregate", table_name=table,
        ))
        row["graph_id"] = graph_id
    if table in {"claim_support", "lesson_tally"}:
        claim = {**ROWS["claim"](i), "id": row["claim_id"]}
        await conn.execute(sa.insert(_table("registry")).values(
            id=claim["id"], unit=claim["unit"], kind="claim", table_name="claim",
        ))
        await conn.execute(sa.insert(_table("claim")).values(claim))
    if table in ("intention_verdict", "intention_stop"):
        ended = {**ROWS["intention_verdict"](i), "ending": "dropped", **row}
        intention = dict(ROWS["intention"](i), id=row["intention_id"], state="ended",
                         ending=ended["ending"], ended_at=ended["ended_at"])
        await conn.execute(sa.insert(_table("registry")).values(
            id=intention["id"], unit=intention["unit"], kind="intention", table_name="intention",
        ))
        await conn.execute(sa.insert(_table("intention")).values(intention))
    if table == "graph_stimulus_claim":
        await conn.execute(sa.insert(_table("registry")).values(
            id=row["graph_id"], unit=row["unit"], kind="intention", table_name="intention",
        ))
        await conn.execute(sa.insert(_table("graph_stimulus")).values(
            **{key: row[key] for key in ("unit", "kind", "graph_id", "occurrence")},
            source="clock", eligible_at=row["claimed"],
        ))
    if table in ("unit", "space", "room"):
        await conn.execute(sa.insert(_table("resource")).values(
            id=row["id"], kind=table, slug=f"generated-{i}" if table == "unit" else None,
            operation_id=ROWS["managed_operation"](0)["id"]))
    if table == "watch_result":
        await _seed_watch(conn, row["watch_edge"], i)
    aggregates = {
        "claim_support", "intention_verdict", "lesson_tally", "graph_exchange", "activity_session",
        "graph_deed",
    }
    if table in aggregates | {"forget_request", "dispute", "intention_stop", "watch_result",
                              "activity_event"}:
        await conn.execute(sa.insert(_table("registry")).values(
            id=row["graph_id"], unit=row["unit"],
            kind="aggregate" if table in aggregates else "item", table_name=table,
        ))
    await conn.execute(sa.insert(_table(table)).values(row))


async def _revise(conn: Any, table: str, i: int) -> None:
    column, value = REVISE[table]
    await conn.execute(
        sa.update(_table(table)).where(*_key(table, ROWS[table](i))).values({column: value(i)})
    )


async def _retire(conn: Any, table: str, i: int) -> None:
    await conn.execute(sa.delete(_table(table)).where(*_key(table, ROWS[table](i))))


async def _append(conn: Any, table: str, n: int) -> None:
    row = APPEND[table](n)
    if graph_id := row.get("graph_id"):
        await conn.execute(sa.insert(_table("registry")).values(
            id=graph_id, unit=row["unit"], kind="item", table_name=table,
        ))
    await conn.execute(sa.insert(_table(table)).values(row))


async def _seed_watch(conn: Any, edge_id: str, n: int) -> None:
    target_id = f"{edge_id}-target"
    intention_id = f"{edge_id}-intention"
    parents = {
        "entity": {**ROWS["entity"](n), "id": target_id},
        "intention": {
            **ROWS["intention"](n), "id": intention_id, "form": "maintain",
            "done_when_form": None, "done_when": None, "holds_while_form": "predicate",
            "holds_while": {"graph_id": target_id, "path": ["state"], "equals": "admitted"},
        },
        "edge": {
            **ROWS["edge"](n), "id": edge_id, "type": "watches", "basis": "committed",
            "src_id": intention_id, "dst_id": target_id,
        },
    }
    await conn.execute(sa.insert(_table("registry")).values([
        {**{key: row[key] for key in ("id", "unit", "kind")}, "table_name": table}
        for table, row in parents.items()
    ]))
    for table, row in parents.items():
        await conn.execute(sa.insert(_table(table)).values(row))


def _kept_tables() -> list[str]:
    """Every table whose past is kept, parents first."""
    from nora.infra.sql.schema import METADATA
    return [t.name for t in METADATA.sorted_tables if t.name in {*HISTORY_TABLES, *APPEND_ONLY}]


async def _held(engine: Any) -> dict[str, list[str]]:
    """The rows of every table whose past is kept, as canonical JSON, sorted."""
    out: dict[str, list[str]] = {}
    async with engine.connect() as conn:
        for table in _kept_tables():
            images = (await conn.execute(
                sa.text(f'SELECT to_jsonb(t)::text FROM "{table}" t')  # noqa: S608 — module constant
            )).scalars().all()
            out[table] = sorted(json.dumps(json.loads(i), sort_keys=True) for i in images)
    return out


async def _clock(engine: Any) -> datetime:
    async with engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT clock_timestamp()"))).scalar_one()


@pytest.mark.asyncio
async def test_a_snapshot_at_each_moment_holds_exactly_what_was_held(
    clean_pg_url: str, pg_template: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    tables = [t for t in _kept_tables() if t in HISTORY_TABLES]
    try:
        async with engine.begin() as conn:  # before t1
            # `culture.head_revision_id` is a foreign key: its revisions first.
            for i in range(6):
                await _append(conn, "culture_revision", 100 + i)
            for table in tables:
                for i in (0, 1, 2, 3):
                    await _write(conn, table, i)
            for table, row in DERIVED.items():
                await conn.execute(sa.insert(_table(table)).values(row(0)))
            await conn.execute(sa.insert(_table("message_edit")).values(
                id=PRUNED_EDIT, message_id=ROWS["messages"](2)["id"], ts=MS0, body="edited",
            ))
        async with engine.begin() as conn:
            for table in tables:
                await _revise(conn, table, 3)
                await _retire(conn, table, 3)
            for table in APPEND:
                await _append(conn, table, 1)
        t1 = await _clock(engine)
        held_t1 = await _held(engine)

        async with engine.begin() as conn:  # between t1 and t2
            for table in tables:
                await _revise(conn, table, 1)
                await _retire(conn, table, 2)
                await _write(conn, table, 4)
            for table in APPEND:
                await _append(conn, table, 2)
        t2 = await _clock(engine)
        held_t2 = await _held(engine)

        async with engine.begin() as conn:  # after t2
            for table in tables:
                await _revise(conn, table, 4)
                await _retire(conn, table, 1)
                await _write(conn, table, 5)
            for table in APPEND:
                await _append(conn, table, 3)
        now = await _held(engine)
    finally:
        await engine.dispose()

    # Positive control: every table moved at each step, so a restore that
    # returned today's rows, or t1's at t2, cannot pass.
    for table in (*tables, *APPEND):
        assert held_t1[table] != held_t2[table] != now[table], table

    def edits(held: dict[str, list[str]]) -> set[int]:
        return {json.loads(r)["id"] for r in held["message_edit"]}

    assert PRUNED_EDIT in edits(held_t1) and PRUNED_EDIT not in edits(held_t2)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.connect() as conn:
            hidden = (await conn.execute(sa.text(
                "SELECT op FROM row_history WHERE table_name = 'message_edit' "
                "AND row_key = jsonb_build_object('id', CAST(:i AS integer)) "
                "AND superseded_at IS NULL"
            ), {"i": PRUNED_EDIT})).scalar_one()
    finally:
        await engine.dispose()
    assert hidden == "delete"  # the cascade was recorded: hidden, and kept

    for at, held in ((t1, held_t1), (t2, held_t2)):
        async with sandbox_as_of(
            clean_pg_url,
            at,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, report):
            restored_engine = create_sql_engine(url)
            try:
                restored = await _held(restored_engine)
                async with restored_engine.connect() as conn:
                    for table in DERIVED:
                        assert await conn.scalar(
                            sa.select(sa.func.count()).select_from(_table(table)),
                        ) == 0
            finally:
                await restored_engine.dispose()
        assert report.orphaned == {}
        for table in _kept_tables():
            # The memory before the graph is held there and left out here.
            wanted = held[table] if table in copied_tables() else []
            assert restored[table] == wanted, f"{table} at {at.isoformat()}"
        assert BEFORE_THE_GRAPH.isdisjoint(copied_tables())


@pytest.mark.asyncio
async def test_a_history_version_missing_a_later_column_restores_it_as_null(
    clean_pg_url: str, pg_template: str,
) -> None:
    """0075_withdrawal added `hidden_at` to `messages` with no row_history
    catch-up: a version recorded before that migration has no `hidden_at` key in
    its `image` at all, never a `null` value. A restore to an instant covered by
    such a version must still produce a row — with `hidden_at` NULL, the column's
    own default for a row nothing ever hid — not an error and not a
    spuriously-hidden one."""
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await _write(conn, "messages", 0)
        t1 = await _clock(engine)
        async with engine.begin() as conn:
            # Simulate a pre-0075 version: strip `hidden_at` from the image
            # `row_history` already holds, rather than leaving it `null` —
            # a key ABSENT is what every version recorded before the
            # migration actually looks like.
            await conn.execute(sa.text(
                "UPDATE row_history SET image = image - 'hidden_at' "
                "WHERE table_name = 'messages' "
                "AND row_key = jsonb_build_object('id', CAST(:i AS bigint))"
            ), {"i": ROWS["messages"](0)["id"]})
    finally:
        await engine.dispose()

    async with sandbox_as_of(
        clean_pg_url,
        t1,
        revocation_authority_url=clean_pg_url,
        template=pg_template,
    ) as (url, report):
        restored_engine = create_sql_engine(url)
        try:
            async with restored_engine.connect() as conn:
                hidden_at = (await conn.execute(sa.text(
                    'SELECT hidden_at FROM "messages" WHERE id = :i'
                ), {"i": ROWS["messages"](0)["id"]})).scalar_one_or_none()
        finally:
            await restored_engine.dispose()
    assert report.orphaned == {}
    assert hidden_at is None


async def test_restore_routes_pre_column_registry(pg_url: str, pg_template: str) -> None:
    engine = create_sql_engine(pg_url)
    message = ROWS["messages"](0)
    rollup = ROWS["rollup_tie"](0)
    entity = ROWS["entity"](0)
    item_id = "generated:pre-route-message"
    aggregate_id = "generated:pre-route-rollup"
    expected = {entity["id"]: "entity", item_id: "messages", aggregate_id: "rollup_tie"}
    try:
        async with engine.begin() as conn:
            for graph_id, kind in ((entity["id"], "entity"), (item_id, "item"),
                                   (aggregate_id, "aggregate")):
                await conn.execute(sa.insert(_table("registry")).values(
                    id=graph_id, unit="u", kind=kind,
                ))
            await conn.execute(sa.insert(_table("entity")).values(entity))
            await conn.execute(sa.insert(_table("messages")).values(
                {**message, "unit": "u", "graph_id": item_id},
            ))
            await conn.execute(sa.insert(_table("rollup_build")).values(ROWS["rollup_build"](0)))
            await conn.execute(sa.insert(_table("rollup_tie")).values(
                {**rollup, "unit": "u", "graph_id": aggregate_id},
            ))
            # A registry image recorded before routing has no table name.
            await conn.execute(sa.text("""
                UPDATE row_history SET image = image - 'table_name' WHERE table_name = 'registry'
            """))
        cut = await _clock(engine)
    finally:
        await engine.dispose()
    await asyncio.to_thread(prepare_graph_query_schema, pg_url)
    run_migrations(pg_url)

    async with sandbox_as_of(
        pg_url, cut, revocation_authority_url=pg_url, template=pg_template
    ) as (url, report):
        restored = create_sql_engine(url)
        try:
            async with restored.connect() as conn:
                assert dict((await conn.execute(sa.text(
                    "SELECT id, table_name FROM registry WHERE unit = 'u'"
                ))).all()) == expected
                assert await conn.scalar(sa.text(
                    "SELECT count(*) FROM row_history WHERE table_name = 'registry' "
                    "AND NOT jsonb_exists(image, 'table_name')"
                )) == len(expected)
        finally:
            await restored.dispose()
    assert report.orphaned == {}
    assert report.replay_readiness == "not_ready"


async def test_snapshot_restores_scoped_rollup_written_before_graph_planes(
    clean_pg_url: str, pg_template: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await _write(conn, "rollup_build", 0)
            await _write(conn, "rollup_tie", 0)
            await conn.execute(sa.text(
                "DELETE FROM row_history WHERE table_name = 'registry'"
            ))
            await conn.execute(sa.text(
                "UPDATE row_history SET image = image - 'graph_id' "
                "WHERE table_name = 'rollup_tie'"
            ))
        at = await _clock(engine)
        async with sandbox_as_of(
            clean_pg_url,
            at,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, report):
            target = create_sql_engine(url)
            try:
                async with target.connect() as conn:
                    tie, registry = _table("rollup_tie"), _table("registry")
                    pair = await conn.execute(sa.select(
                        tie.c.unit, tie.c.person_a, tie.c.graph_id, registry.c.kind,
                    ).select_from(tie.join(registry, (
                        tie.c.graph_id == registry.c.id
                    ) & (tie.c.unit == registry.c.unit))))
                    assert pair.one()[:2] == ("u", "a")
                assert report.orphaned == {}
            finally:
                await target.dispose()
    finally:
        await engine.dispose()


async def _strip_items(engine: Any, message_id: int) -> None:
    """Before media derivation: the message is held and its items are not."""
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        items = list(await conn.scalars(sa.select(MEDIA_ITEM.c.graph_id).where(
            MEDIA_ITEM.c.message_id == message_id,
        )))
        edges = list(await conn.scalars(sa.select(EDGE.c.id).where(EDGE.c.dst_id.in_(items))))
        assert items and edges  # positive control: the live append wrote them
        await conn.execute(sa.delete(GRAPH_SEARCH).where(GRAPH_SEARCH.c.graph_id.in_(items)))
        await conn.execute(sa.delete(EDGE).where(EDGE.c.id.in_(edges)))
        await conn.execute(sa.delete(MEDIA_ITEM).where(MEDIA_ITEM.c.message_id == message_id))
        # The live append raised each item's stimulus and queued it for replay.
        await conn.execute(sa.delete(GRAPH_STIMULUS).where(GRAPH_STIMULUS.c.graph_id.in_(items)))
        await conn.execute(sa.delete(GRAPH_REPLAY_READY_INPUT).where(
            GRAPH_REPLAY_READY_INPUT.c.graph_id.in_(items),
        ))
        await conn.execute(sa.delete(REGISTRY).where(REGISTRY.c.id.in_(items + edges)))
        await conn.execute(sa.text(
            "DELETE FROM row_history WHERE (table_name = 'media_item' "
            "AND row_key->>'message_id' = :message) "
            "OR (table_name IN ('registry', 'edge') AND row_key->>'id' = ANY(:ids))"
        ), {"message": str(message_id), "ids": items + edges})


async def test_a_restore_holds_one_item_per_visual_attachment_visible_at_the_cut(
    clean_pg_url: str, pg_template: str,
) -> None:
    def digest(name: str) -> str:
        return hashlib.sha256(name.encode()).hexdigest()

    registration = _registration()
    engine = create_sql_engine(clean_pg_url)
    store = SqlRecordStore(engine, registration=registration)
    base = _Writer(engine, registration)._message()

    async def append(*names: str) -> int:
        blobs = tuple(MediaBlob(digest(name), "audio/ogg" if name == "voice" else "image/png",
                                8, f"{name}.bin") for name in names)
        return await store.append(message=replace(base, media_blobs=blobs), person_id=_PERSON)

    try:
        held = await append("held")  # its item's versions predate the cut
        backfilled = await append("backfilled", "voice")
        hidden = await append("hidden")
        await _strip_items(engine, backfilled)
        await _strip_items(engine, hidden)
        assert await store.hide_message(message_id=hidden, now_ms=base.timestamp + 1)
        at = await _clock(engine)
        async with engine.begin() as conn:  # media derivation, after the cut
            assert await derive_media_items(conn) == 1
        later = await append("later")
    finally:
        await engine.dispose()

    async with sandbox_as_of(
        clean_pg_url, at, revocation_authority_url=clean_pg_url, template=pg_template,
    ) as (url, report):
        restored = create_sql_engine(url)
        try:
            async with restored.begin() as conn:
                items = (await conn.execute(
                    sa.select(MEDIA_ITEM).order_by(MEDIA_ITEM.c.message_id),
                )).mappings().all()
                messages = {row["id"]: row for row in (await conn.execute(
                    sa.select(MESSAGES),
                )).mappings()}
                edges = set((await conn.execute(sa.select(EDGE.c.src_id, EDGE.c.dst_id).where(
                    EDGE.c.type == "carries", EDGE.c.state == "live",
                ))).all())
                registered = set(await conn.scalars(sa.select(REGISTRY.c.id).where(
                    REGISTRY.c.table_name == "media_item", REGISTRY.c.state == "live",
                )))
                assert await derive_media_items(conn) == 0  # a second run adds nothing
                again = await conn.scalar(sa.select(sa.func.count()).select_from(MEDIA_ITEM))
                await rebuild_graph_search(conn, _UNIT)
                queued = [item for item in await graph_search_embed.pick(
                    conn, limit=10, now_ms=0, units=(_UNIT,),
                ) if item.table_name == "media_item"]
                for item in queued:
                    assert await graph_search_embed.store(
                        conn, item, vector=[1.0] + [0.0] * (EMBEDDING_DIMENSIONS - 1),
                        model="generated-model", now_ms=1,
                    )
                inputs = dict((await conn.execute(sa.select(
                    GRAPH_SEARCH.c.graph_id, GRAPH_SEARCH.c.embed_input,
                ).where(GRAPH_SEARCH.c.table_name == "media_item"))).all())
        finally:
            await restored.dispose()
    assert report.orphaned == {}

    assert {held, backfilled, hidden} <= messages.keys() and later not in messages
    assert [(item["message_id"], item["sha256"]) for item in items] == [
        (held, digest("held")), (backfilled, digest("backfilled")),
    ]
    for item in items:
        message = messages[item["message_id"]]
        for plane in ("unit", "origin_room", "identities", "exposure", "occurred_at",
                      "asserted_at"):
            assert item[plane] == message[plane], plane
        assert item["lineage"] == [["message", None, f"signal:{_ROOM}"]]
    assert edges == {(messages[i["message_id"]]["graph_id"], i["graph_id"]) for i in items}
    assert registered == {item["graph_id"] for item in items}
    assert again == len(items)
    assert {item.id: item.embed_input for item in queued} == {
        item["graph_id"]: "bytes" for item in items
    }
    assert inputs == {item["graph_id"]: "bytes" for item in items}


async def test_a_copy_leaves_out_the_history_of_the_tables_from_before_the_graph(
    pg_url: str, pg_template: str,
) -> None:
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            for table in ("note", "messages"):
                await conn.execute(sa.insert(ROW_HISTORY).values(
                    table_name=table, row_key={"id": 1}, op="delete", image={"id": 1},
                    recorded_at=sa.func.statement_timestamp()))
        cut = await _clock(engine)
        assert (await plan(engine, cut)).history_rows == 1
        async with engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE forget_request RENAME TO generated_absent"))
        with pytest.raises(SnapshotRefusedError, match="from before the graph"):
            await plan(engine, cut)
        async with engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE generated_absent RENAME TO forget_request"))
    finally:
        await engine.dispose()
    async with sandbox_as_of(
        pg_url, cut, revocation_authority_url=pg_url, template=pg_template
    ) as (url, report):
        restored = create_sql_engine(url)
        try:
            async with restored.connect() as conn:
                assert (await conn.scalars(sa.select(ROW_HISTORY.c.table_name))).all() == [
                    "messages"]
        finally:
            await restored.dispose()
    assert report.history_rows == 1

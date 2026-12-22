"""Cutover import: what a reference may name, and the same result in batches of any size."""

# ruff: noqa: F811 - pytest resolves the imported two-database fixture.

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import item_graph_id
from nora.infra.sql.schema import PRESENCE_PLACES, ROW_HISTORY
from nora.memory.adapters import cutover_import, cutover_import_io
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.adapters.cutover_import import import_graph
from nora.memory.app.condition_matcher import Witness
from nora.memory.domain.cutover_rules import COPY_TABLES, GraphImportError
from tests.conftest import _pg_database
from tests.infra.cutover_import_fixtures import (
    T1,
    T2,
    T_IMPORT,
    UNIT_A,
    UNIT_B,
    CutoverIds,
    cutover_dbs,  # noqa: F401 — fixture
    table_digest,
    target_snapshot,
)


async def _publish_witnessed(source: AsyncEngine, ids: CutoverIds, witness_id: str) -> None:
    """Publish a due intention through the condition matcher, and close its proactive claim."""
    async with source.begin() as conn:
        intention = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id == ids.intention_open, INTENTION.c.unit == UNIT_B,
        ))).mappings().one()
        await SqlIntentionBatch(conn, SqlCognitiveGraph(source)).publish_due(
            intention, Witness(witness_id, T1, {}, "social_item_count"),
        )
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM), [{
            "unit": UNIT_B, "kind": "intention_due", "graph_id": ids.intention_open,
            "occurrence": witness_id, "claimant": "proactive", "pass_id": "proactive:generated",
            "state": "closed", "claimed": T1, "settled": T2, "attempts": 1,
        }])


async def test_import_graph_translates_the_witness_that_keys_a_due_occurrence(cutover_dbs) -> None:
    source, target, ids = cutover_dbs
    await _publish_witnessed(source, ids, ids.social_count_src)

    await import_graph(source, target, now=T_IMPORT)

    async with target.connect() as conn:
        stimuli = dict((await conn.execute(sa.select(
            GRAPH_STIMULUS.c.source, GRAPH_STIMULUS.c.occurrence,
        ).where(GRAPH_STIMULUS.c.kind == "intention_due"))).tuples().all())
        # The other occurrence is not keyed by a witness, so it stays as it is.
        assert stimuli == {"condition_matcher": ids.social_count_tgt, "intention": "1"}
        assert await conn.scalar(sa.select(GRAPH_STIMULUS_CLAIM.c.occurrence).where(
            GRAPH_STIMULUS_CLAIM.c.claimant == "proactive",
        )) == ids.social_count_tgt
        versions = (await conn.execute(sa.select(
            ROW_HISTORY.c.row_key, ROW_HISTORY.c.image,
        ).where(
            ROW_HISTORY.c.table_name == "graph_stimulus_claim",
            ROW_HISTORY.c.row_key["claimant"].astext == "proactive",
        ))).all()
        assert versions
        assert {(key["occurrence"], image["occurrence"]) for key, image in versions} == {
            (ids.social_count_tgt, ids.social_count_tgt),
        }


async def test_import_graph_refuses_a_witness_nothing_registers(cutover_dbs) -> None:
    source, target, ids = cutover_dbs
    bogus = "item:" + "f" * 64
    await _publish_witnessed(source, ids, bogus)
    before = await target_snapshot(target)
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "unresolved_reference"
    assert exc_info.value.details == (f"graph_stimulus:{UNIT_B}:{bogus}",)
    assert await target_snapshot(target) == before


@pytest.mark.parametrize("changed", [{"table_name": "social_item"}, {"kind": "aggregate"}])
async def test_import_graph_refuses_a_reference_to_another_row_in_the_target(
    cutover_dbs, changed: dict[str, str], monkeypatch,
) -> None:
    source, target, ids = cutover_dbs
    # One reference a page, so the changed row is past the first one.
    monkeypatch.setattr(cutover_import_io, "BATCH_SIZE", 1)
    async with target.begin() as conn:
        # The registry key spans the kind, so the rows that use it are released first.
        await conn.exec_driver_sql("SET LOCAL session_replication_role = replica")
        await conn.execute(sa.update(REGISTRY).where(
            REGISTRY.c.unit == UNIT_A, REGISTRY.c.id == ids.msg_shared,
        ).values(**changed))
    before = await target_snapshot(target)
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "target_conflict"
    assert exc_info.value.details == (f"registry:{UNIT_A}:{ids.msg_shared}",)
    assert await target_snapshot(target) == before


async def test_import_graph_keeps_the_tombstone_of_evidence_production_withdrew(
    cutover_dbs,
) -> None:
    source, target, ids = cutover_dbs
    async with target.begin() as conn:
        await conn.execute(sa.update(REGISTRY).where(
            REGISTRY.c.unit == UNIT_A, REGISTRY.c.id == ids.msg_shared,
        ).values(state="tombstoned", content_hash="a" * 64, tombstoned_at=T2))

    report = await import_graph(source, target, now=T_IMPORT)

    assert (UNIT_A, ids.msg_shared) not in {(t.unit, t.graph_id) for t in report.tombstones}
    async with target.connect() as conn:
        assert (await conn.execute(sa.select(
            REGISTRY.c.state, REGISTRY.c.tombstoned_at,
        ).where(REGISTRY.c.unit == UNIT_A, REGISTRY.c.id == ids.msg_shared))).one() == (
            "tombstoned", T2,
        )


async def test_import_graph_counts_places_only_the_finished_copy_has(cutover_dbs) -> None:
    source, target, _ = cutover_dbs
    shared = {"circle_id": "generated-circle", "place_id": "both", "updated_ms": 1,
              "name": "Generated place", "lat": 1.0, "lng": 2.0}
    async with source.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_PLACES), [
            shared, {**shared, "place_id": "copy-only"},
            {**shared, "circle_id": "generated-circle-2"},
        ])
    async with target.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_PLACES), [shared])

    report = await import_graph(source, target, now=T_IMPORT)

    assert report.table_counts["presence_places"].source_only == 2


async def test_import_graph_gives_the_same_result_in_batches_of_any_size(
    cutover_dbs, pg_admin, monkeypatch,
) -> None:
    source, target, ids = cutover_dbs
    await _publish_witnessed(source, ids, ids.social_count_src)
    tables = (
        *sorted(COPY_TABLES), "registry", "entity", "edge", "tool_call_log", "computer_events",
        "row_history",
    )
    await target.dispose()
    with _pg_database(pg_admin, target.url.database) as twin_url:
        whole = await import_graph(source, target, now=T_IMPORT)
        for name in ("BATCH_SIZE", "HISTORY_BATCH_SIZE"):
            monkeypatch.setattr(cutover_import_io, name, 1)
        monkeypatch.setattr(cutover_import, "PK_BATCH_SIZE", 1)
        monkeypatch.setitem(cutover_import_io.keyset_batches.__kwdefaults__, "batch_size", 1)
        twin = create_sql_engine(twin_url)
        try:
            paged = await import_graph(source, twin, now=T_IMPORT)
            paged_rows = await table_digest(twin, tables)
        finally:
            await twin.dispose()
    assert paged == whole
    assert paged_rows == await table_digest(target, tables)


async def test_import_graph_keeps_the_history_of_every_row_with_a_number_for_a_key(
    cutover_dbs, monkeypatch,
) -> None:
    source, target, _ = cutover_dbs
    numbers = (7, 9, 10, 100)
    async with source.begin() as conn:
        event = dict((await conn.execute(sa.select(PRESENCE_EVENT))).mappings().one())
        for number in numbers:
            graph_id = item_graph_id("presence_event", (number,), event["unit"])
            await conn.execute(sa.insert(REGISTRY).from_select(
                [c.name for c in REGISTRY.c if c.computed is None],
                sa.select(*(
                    sa.literal(graph_id).label("id") if c.name == "id" else c
                    for c in REGISTRY.c if c.computed is None
                )).where(REGISTRY.c.unit == event["unit"], REGISTRY.c.id == event["graph_id"]),
            ))
            await conn.execute(sa.insert(PRESENCE_EVENT).values(
                {**event, "id": number, "graph_id": graph_id, "episode_ts": 1000 + number},
            ))
    monkeypatch.setattr(cutover_import_io, "HISTORY_BATCH_SIZE", 2)

    await import_graph(source, target, now=T_IMPORT)

    def keys(name: str) -> sa.Select[tuple[int]]:
        return sa.select(ROW_HISTORY.c.row_key["id"].as_integer()).where(
            ROW_HISTORY.c.table_name == name,
        )

    async with source.connect() as src, target.connect() as tgt:
        kept = set(await tgt.scalars(keys("presence_event")))
        assert kept == set(await src.scalars(keys("presence_event"))) == {*numbers, event["id"]}

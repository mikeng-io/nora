"""Two-database Postgres tests for cutover graph import and every planted-fault refusal."""

# ruff: noqa: F811 - pytest resolves the imported two-database fixture.

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.graph_stimuli import EmissionPolicy
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    FORGET_REQUEST,
    GRAPH_EXCHANGE,
    GRAPH_REPLAY_RECEIPT,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    MEDIA_ITEM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    PENDING_PASS_STIMULUS,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.room_roster import ROOM_ROSTER
from nora.infra.sql.schema import (
    COMPUTER_EVENTS,
    METADATA,
    ROW_HISTORY,
    SOCIAL_ITEM_COUNT,
    TOOL_CALL_LOG,
)
from nora.memory.adapters.cutover_import import import_graph
from nora.memory.domain.cutover_rules import (
    COPY_TABLES,
    GraphImportError,
    GraphImportReport,
    UnworkedStimulusCount,
)
from tests.conftest import _pg_database
from tests.infra.cutover_import_fixtures import (
    T0,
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


async def _assert_social_translations(
    conn: sa.ext.asyncio.AsyncConnection, report: GraphImportReport, ids: CutoverIds,
) -> None:
    assert report.social_translations[(UNIT_B, ids.social_item_src)] == ids.social_item_tgt
    assert report.social_translations[(UNIT_B, ids.social_count_src)] == ids.social_count_tgt
    assert report.social_translations[(UNIT_B, ids.social_state_src)] == ids.social_state_tgt
    assert report.social_translations[(UNIT_B, ids.social_poll_src)] == ids.social_poll_tgt
    assert report.translated_references >= 8
    assert await conn.scalar(sa.select(EDGE.c.dst_id).where(
        EDGE.c.id == "edge:" + "6" * 32, EDGE.c.unit == UNIT_B,
    )) == ids.social_item_tgt
    # Authored prose and executor payloads are never rewritten or treated as graph references.
    assert await conn.scalar(sa.select(CLAIM.c.content).where(
        CLAIM.c.id == "claim:" + "4" * 32, CLAIM.c.unit == UNIT_B,
    )) == f"Shared posted {ids.social_item_src} and claim:not-a-real-ref"
    int_row = (await conn.execute(sa.select(
        INTENTION.c.done_when, INTENTION.c.trigger,
    ).where(INTENTION.c.id == ids.intention_open, INTENTION.c.unit == UNIT_B))).one()
    assert int_row.done_when["graph_id"] == ids.social_count_tgt
    assert int_row.trigger["value"]["graph_id"] == ids.social_state_tgt
    assert (await conn.scalar(sa.select(NORA_ACT_OUTCOME.c.result).where(
        NORA_ACT_OUTCOME.c.id == 1,
    )))["poll"] == ids.social_poll_src
    assert await conn.scalar(sa.select(NORA_PASS_OUTPUT.c.content).where(
        NORA_PASS_OUTPUT.c.id == ids.pass_output_id,
    )) == [f"Noted {ids.social_item_src} and edge:prose-only"]
    f_row = (await conn.execute(sa.select(
        FORGET_REQUEST.c.targets, FORGET_REQUEST.c.blocked,
    ).where(FORGET_REQUEST.c.id == 20))).one()
    assert ids.social_item_tgt in f_row.targets
    assert f_row.blocked[0]["graph_id"] == ids.social_item_tgt
    assert ids.social_item_tgt in (await conn.scalar(sa.select(
        GRAPH_REPLAY_RECEIPT.c.inputs,
    ).where(GRAPH_REPLAY_RECEIPT.c.unit == UNIT_B)))
    assert await conn.scalar(sa.select(sa.exists().where(
        GRAPH_STIMULUS.c.unit == UNIT_B, GRAPH_STIMULUS.c.graph_id == ids.social_item_tgt,
    )))
    assert await conn.scalar(sa.select(sa.exists().where(
        GRAPH_STIMULUS_CLAIM.c.unit == UNIT_B,
        GRAPH_STIMULUS_CLAIM.c.graph_id == ids.social_item_tgt,
    )))


async def _assert_tombstones_history_and_sequences(
    conn: sa.ext.asyncio.AsyncConnection,
    report: GraphImportReport,
    ids: CutoverIds,
    target_max_history_before: int,
    target_prod_history_before: list[sa.RowMapping],
) -> None:
    by_gid = {(t.unit, t.graph_id): t.reason for t in report.tombstones}
    assert by_gid[(UNIT_A, ids.msg_expired)] == "missing_in_target"
    assert by_gid[(UNIT_A, ids.media_missing_gid)] == "missing_in_target"
    assert (UNIT_A, ids.media_gid) not in by_gid
    assert (UNIT_A, ids.exchange_gid) not in by_gid
    assert by_gid[(UNIT_B, ids.claim_tombstoned)] == "source_tombstone"
    for live_gid in (ids.media_gid, ids.exchange_gid):
        assert await conn.scalar(sa.select(REGISTRY.c.state).where(
            REGISTRY.c.unit == UNIT_A, REGISTRY.c.id == live_gid,
        )) == "live"
    for unit, gid in by_gid:
        reg_row = (await conn.execute(sa.select(
            REGISTRY.c.state, REGISTRY.c.content_hash, REGISTRY.c.tombstoned_at,
        ).where(REGISTRY.c.unit == unit, REGISTRY.c.id == gid))).one()
        assert reg_row.state == "tombstoned"
        assert reg_row.content_hash and reg_row.tombstoned_at is not None

    all_history = (await conn.execute(
        sa.select(ROW_HISTORY).order_by(ROW_HISTORY.c.id),
    )).mappings().all()
    assert all_history[:len(target_prod_history_before)] == target_prod_history_before
    imported_history = all_history[len(target_prod_history_before):]
    assert len(imported_history) == report.history_rows_imported > 0
    assert min(r["id"] for r in imported_history) > target_max_history_before
    claim_chain = [
        r for r in imported_history
        if r["table_name"] == "claim" and r["row_key"] == {"id": ids.claim_base, "unit": UNIT_A}
    ]
    assert len(claim_chain) == 2
    assert claim_chain[0]["op"] == "insert" and claim_chain[1]["op"] == "update"
    assert claim_chain[0]["superseded_by"] == claim_chain[1]["id"]
    assert claim_chain[1]["superseded_by"] is None
    expired_chain = [
        r for r in imported_history
        if r["table_name"] == "registry"
        and r["row_key"] == {"id": ids.msg_expired, "unit": UNIT_A}
    ]
    assert len(expired_chain) == 2
    assert expired_chain[0]["superseded_by"] == expired_chain[1]["id"]
    assert expired_chain[1]["superseded_by"] is None
    assert expired_chain[1]["image"]["state"] == "tombstoned"

    for name, expected_min in (("dispute", 10), ("forget_request", 20), ("watch_result", 30),
                               ("expired_coverage", 40), ("presence_event", 50)):
        seq = await conn.scalar(sa.select(sa.func.pg_get_serial_sequence(name, "id")))
        assert seq is not None
        last = await conn.scalar(
            sa.text(
                "SELECT last_value FROM pg_sequences "
                "WHERE schemaname = 'public' AND sequencename = :bare"
            ),
            {"bare": seq.split(".")[-1]},
        )
        assert last >= expected_min, (name, last)


async def test_import_graph_full_roundtrip_satisfies_every_rule_and_preserves_production(
    cutover_dbs,
) -> None:
    source, target, ids = cutover_dbs
    prod_tables = (
        "messages", "social_item", "social_item_count", "social_item_state", "social_poll",
    )
    source_before = await table_digest(source, (*prod_tables, "claim", "edge", "row_history"))
    target_prod_before = await table_digest(target, prod_tables)
    async with target.connect() as conn:
        target_max_history_before = int(
            await conn.scalar(sa.select(sa.func.max(ROW_HISTORY.c.id))) or 0
        )
        target_prod_history_before = list((await conn.execute(
            sa.select(ROW_HISTORY).order_by(ROW_HISTORY.c.id),
        )).mappings().all())

    report = await import_graph(source, target, now=T_IMPORT)

    assert await table_digest(source, (*prod_tables, "claim", "edge", "row_history")) == (
        source_before
    )
    assert await table_digest(target, prod_tables) == target_prod_before

    async with target.connect() as conn:
        for name in COPY_TABLES:
            assert report.table_counts[name].copied > 0, name
        for table in (ROOM_ROSTER, PRESENCE_MEMBER_STATE, PENDING_PASS_STIMULUS):
            assert await conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0, table.name
        assert await conn.scalar(sa.select(sa.func.count()).select_from(MEDIA_ITEM)) == 1
        assert await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_EXCHANGE)) == 1
        assert await conn.scalar(sa.select(sa.func.count()).select_from(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.table_name.in_(("claim", "intention", "nora_pass_output")),
        )) == 0

        ptr_time = await conn.scalar(sa.select(ENTITY.c.asserted_at).where(
            ENTITY.c.id == ids.shared_pointer, ENTITY.c.unit == UNIT_A,
        ))
        assert ptr_time == T2
        assert await conn.scalar(sa.select(sa.exists().where(
            ENTITY.c.id == ids.source_only_pointer, ENTITY.c.unit == UNIT_A,
        )))
        about_time = await conn.scalar(sa.select(EDGE.c.asserted_at).where(
            EDGE.c.id == ids.shared_about_edge, EDGE.c.unit == UNIT_A,
        ))
        assert about_time == T2
        social_abouts = (await conn.scalars(sa.select(EDGE.c.id).where(
            EDGE.c.unit == UNIT_B, EDGE.c.type == "about", EDGE.c.src_id == ids.social_item_tgt,
        ))).all()
        assert social_abouts == [ids.social_about_tgt]
        assert report.table_counts["edge"].skipped == 2

        assert set(await conn.scalars(sa.select(TOOL_CALL_LOG.c.tool_name))) == {
            "generated_tool", "named_tool",
        }
        assert (report.table_counts["tool_call_log"].copied,
                report.table_counts["tool_call_log"].skipped) == (1, 1)
        assert set(await conn.scalars(sa.select(COMPUTER_EVENTS.c.operation_id))) == {
            UUID("31000000-0000-0000-0000-000000000001"),
            UUID("51000000-0000-0000-0000-000000000001"),
        }
        assert (report.table_counts["computer_events"].copied,
                report.table_counts["computer_events"].skipped) == (1, 1)

        await _assert_social_translations(conn, report, ids)
        await _assert_tombstones_history_and_sequences(
            conn, report, ids, target_max_history_before, target_prod_history_before,
        )

        assert report.table_counts["messages"].source_only == 1
        assert report.rule_counts["production"].source_only >= 1
        assert report.rule_counts["copy"].copied > 0
        assert report.rule_counts["merge_derived"].kept_target == 4
        assert report.rule_counts["audit_if_named"].copied == 2
        assert report.rule_counts["audit_if_named"].skipped == 2
        assert report.rule_counts["registered_before_import"].kept_target == 2
        assert report.rule_counts["registered_before_import"].skipped == 3
        assert report.rule_counts["not_copied"].skipped == 3
        assert report.unworked_stimuli == ()


@pytest.mark.parametrize("side", ["source", "target"])
async def test_import_graph_refuses_database_not_at_head(cutover_dbs, side: str) -> None:
    source, target, _ = cutover_dbs
    before = await target_snapshot(target)
    broken = source if side == "source" else target
    async with broken.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE alembic_version SET version_num = '0164_resource_registry'",
        ))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == f"{side}_not_at_head"
    assert await target_snapshot(target) == before


async def test_import_graph_refuses_wake_in_flight(cutover_dbs) -> None:
    source, target, ids = cutover_dbs
    before = await target_snapshot(target)
    async with source.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
            GRAPH_STIMULUS_CLAIM.c.unit == UNIT_A,
            GRAPH_STIMULUS_CLAIM.c.graph_id == ids.msg_shared,
        ).values(state="claimed", settled=None))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "wake_in_flight"
    assert await target_snapshot(target) == before


@pytest.mark.parametrize("mode", ["unruled_table_row", "parked_pass_without_table"])
async def test_import_graph_refuses_partial_wake_without_ruling(cutover_dbs, mode: str) -> None:
    source, target, ids = cutover_dbs
    before = await target_snapshot(target)
    async with source.begin() as conn:
        if mode == "unruled_table_row":
            await conn.execute(sa.text(
                "INSERT INTO nora_eval_clock.backfill_partial "
                "(unit, pass_id, stimuli, cause, recorded_at, resolution, resolved_at) "
                "VALUES (:u, 'pass-2', '[]'::jsonb, 'killed', :t, NULL, NULL)"
            ), {"u": UNIT_A, "t": T1})
        else:
            await conn.execute(sa.text("DROP TABLE nora_eval_clock.backfill_partial"))
            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                GRAPH_STIMULUS_CLAIM.c.unit == UNIT_A,
                GRAPH_STIMULUS_CLAIM.c.graph_id == ids.msg_shared,
            ).values(state="parked", settled=T1))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "unruled_partial_wake"
    assert await target_snapshot(target) == before


@pytest.mark.parametrize("side", ["source", "target"])
async def test_import_graph_refuses_unknown_table(cutover_dbs, side: str) -> None:
    source, target, _ = cutover_dbs
    before = await target_snapshot(target)
    broken = source if side == "source" else target
    async with broken.begin() as conn:
        await conn.execute(sa.text("CREATE TABLE public.generated_unlisted_table (id int)"))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "unknown_table"
    assert exc_info.value.details == ("generated_unlisted_table",)
    assert await target_snapshot(target) == before


@pytest.mark.parametrize("fault", [
    "authority_intention",
    "forget_targets",
    "forget_blocked",
    "receipt_inputs",
    "intention_predicate",
    "watch_edge",
])
async def test_import_graph_refuses_unresolved_reference(cutover_dbs, fault: str) -> None:
    source, target, ids = cutover_dbs
    before = await target_snapshot(target)
    bogus = "claim:" + "f" * 32
    async with source.begin() as conn:
        await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
        if fault == "authority_intention":
            await conn.execute(sa.text(
                "ALTER TABLE nora_act DISABLE TRIGGER nora_act_append_only",
            ))
            await conn.execute(sa.update(NORA_ACT).where(
                NORA_ACT.c.id == ids.act_id,
            ).values(authority_intention=bogus))
            await conn.execute(sa.text(
                "ALTER TABLE nora_act ENABLE TRIGGER nora_act_append_only",
            ))
        elif fault == "forget_targets":
            await conn.execute(sa.update(FORGET_REQUEST).where(
                FORGET_REQUEST.c.id == 20,
            ).values(targets=[bogus]))
        elif fault == "forget_blocked":
            await conn.execute(sa.update(FORGET_REQUEST).where(
                FORGET_REQUEST.c.id == 20,
            ).values(blocked=[{"graph_id": bogus, "table": "claim", "reason": "foreign_key"}]))
        elif fault == "receipt_inputs":
            await conn.execute(sa.text(
                "ALTER TABLE graph_replay_receipt DISABLE TRIGGER "
                "nora_graph_replay_receipt_append_only",
            ))
            await conn.execute(sa.update(GRAPH_REPLAY_RECEIPT).where(
                GRAPH_REPLAY_RECEIPT.c.unit == UNIT_B,
            ).values(inputs={bogus: "bad-digest"}))
            await conn.execute(sa.text(
                "ALTER TABLE graph_replay_receipt ENABLE TRIGGER "
                "nora_graph_replay_receipt_append_only",
            ))
        elif fault == "intention_predicate":
            await conn.execute(sa.update(INTENTION).where(
                INTENTION.c.id == ids.intention_open,
            ).values(done_when={"graph_id": bogus, "path": ["likes"], "equals": 10}))
        elif fault == "watch_edge":
            await conn.execute(sa.text(
                "ALTER TABLE watch_result DROP CONSTRAINT fk_watch_result_edge",
            ))
            await conn.execute(sa.update(WATCH_RESULT).where(
                WATCH_RESULT.c.id == 30,
            ).values(watch_edge=bogus))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "unresolved_reference"
    assert any(bogus in item for item in exc_info.value.details)
    assert await target_snapshot(target) == before


async def test_import_graph_refuses_ambiguous_social_pair(cutover_dbs) -> None:
    source, target, _ = cutover_dbs
    dup_uid = UUID("20000000-0000-0000-0000-000000000099")
    dup_gid = "item:" + "e" * 64
    async with target.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=dup_gid, unit=UNIT_B, kind="item", table_name="social_item_count",
            state="live", registered_at=T1,
        ))
        await conn.execute(sa.insert(SOCIAL_ITEM_COUNT).values(
            id=dup_uid, network="instagram", item_id="post-generated-1", likes=7, comments=2,
            reposts=0, likes_hidden=False, recorded_at=T0, graph_id=dup_gid, unit=UNIT_B,
            kind="item", basis="observed", state="live", exposure="external",
            writer="SqlSocialStreamStore", identities=[], lineage={}, occurred_at=T1,
            asserted_at=T1,
        ))
    before = await target_snapshot(target)
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "ambiguous_social_pair"
    assert await target_snapshot(target) == before


@pytest.mark.parametrize("kind", ["pointer", "about_edge"])
async def test_import_graph_refuses_derived_pointer_or_about_edge_conflict(
    cutover_dbs, kind: str,
) -> None:
    source, target, ids = cutover_dbs
    before = await target_snapshot(target)
    async with source.begin() as conn:
        if kind == "pointer":
            await conn.execute(sa.update(ENTITY).where(
                ENTITY.c.id == ids.shared_pointer, ENTITY.c.unit == UNIT_A,
            ).values(pointer_ref="generated-different-person"))
        else:
            await conn.execute(sa.update(EDGE).where(
                EDGE.c.id == ids.shared_about_edge, EDGE.c.unit == UNIT_A,
            ).values(dst_id=ids.source_only_pointer))
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "derived_conflict"
    assert await target_snapshot(target) == before


async def test_import_graph_rolls_back_atomically_on_failure_and_repeats_cleanly(
    cutover_dbs,
) -> None:
    source, target, _ = cutover_dbs
    before = await target_snapshot(target)
    async with target.begin() as conn:
        await conn.execute(sa.text("""
            CREATE FUNCTION generated_fail_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'planted mid-import failure';
            END;
            $$
        """))
        await conn.execute(sa.text("""
            CREATE TRIGGER generated_fail_receipt_trg BEFORE INSERT ON graph_replay_receipt
            FOR EACH ROW EXECUTE FUNCTION generated_fail_receipt()
        """))

    with pytest.raises(sa.exc.DBAPIError, match="planted mid-import failure"):
        await import_graph(source, target, now=T_IMPORT)
    assert await target_snapshot(target) == before

    async with target.begin() as conn:
        await conn.execute(sa.text(
            "DROP TRIGGER generated_fail_receipt_trg ON graph_replay_receipt",
        ))
        await conn.execute(sa.text("DROP FUNCTION generated_fail_receipt()"))

    report = await import_graph(source, target, now=T_IMPORT)
    assert report.rule_counts["copy"].copied > 0
    assert report.history_rows_imported > 0


async def _plant_unworked_stimuli(source: AsyncEngine, ids: CutoverIds) -> None:
    july = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
    async with source.begin() as conn:
        await conn.execute(sa.insert(GRAPH_STIMULUS), [
            {"unit": UNIT_A, "kind": "new_item", "graph_id": ids.msg_expired, "occurrence": "u1",
             "eligible_at": T1, "recorded_at": T1, "source": "messages", "room": None,
             "identity": None, "cues": [], "revision_id": None, "dependents": []},
            {"unit": UNIT_A, "kind": "strong_cue", "graph_id": ids.msg_shared, "occurrence": "u2",
             "eligible_at": july, "recorded_at": july, "source": "messages", "room": None,
             "identity": None, "cues": ["direct"], "revision_id": None, "dependents": []},
            {"unit": UNIT_B, "kind": "presence_change", "graph_id": ids.social_poll_src,
             "occurrence": "u3", "eligible_at": T2, "recorded_at": T2, "source": "social_poll",
             "room": None, "identity": None, "cues": [], "revision_id": None, "dependents": []},
        ])
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM), [{
            "unit": UNIT_A, "kind": "strong_cue", "graph_id": ids.msg_shared, "occurrence": "u2",
            "claimant": "wake", "pass_id": "pass-released", "state": "released",
            "claimed": july, "settled": july, "attempts": 1,
        }])


async def test_import_graph_refuses_unworked_stimuli_with_counts_and_no_content(
    cutover_dbs,
) -> None:
    source, target, ids = cutover_dbs
    await _plant_unworked_stimuli(source, ids)
    before = await target_snapshot(target)

    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)

    err = exc_info.value
    assert err.code == "unworked_stimuli"
    assert f"{UNIT_A}:2026-06=1(actionable=1,revoked=0,suppressed=0)" in err.details
    assert f"{UNIT_A}:2026-07=1(actionable=1,revoked=0,suppressed=0)" in err.details
    assert f"{UNIT_B}:2026-06=1(actionable=1,revoked=0,suppressed=0)" in err.details
    rendered = f"{err} {' '.join(err.details)}"
    assert "Shared production message" not in rendered
    assert "Expired in production" not in rendered
    assert ids.msg_shared not in rendered
    assert ids.msg_expired not in rendered
    assert await target_snapshot(target) == before


async def test_import_graph_accepts_explicit_ruling_for_unworked_stimuli(cutover_dbs) -> None:
    source, target, ids = cutover_dbs
    await _plant_unworked_stimuli(source, ids)

    report = await import_graph(
        source, target, now=T_IMPORT, accepted_unworked={UNIT_A: 2, UNIT_B: 1},
    )

    assert report.unworked_stimuli == (
        UnworkedStimulusCount(UNIT_A, "2026-06", 1),
        UnworkedStimulusCount(UNIT_A, "2026-07", 1),
        UnworkedStimulusCount(UNIT_B, "2026-06", 1),
    )
    assert report.rule_counts["copy"].copied > 0


@pytest.mark.parametrize(("plant", "ruling"), [
    (True, {UNIT_A: 1, UNIT_B: 1}),
    (True, {UNIT_A: 3, UNIT_B: 1}),
    (True, {UNIT_A: 2}),
    (False, {UNIT_A: 1}),
])
async def test_import_graph_refuses_unworked_stimuli_ruling_with_wrong_count(
    cutover_dbs, plant: bool, ruling: dict[str, int],
) -> None:
    source, target, ids = cutover_dbs
    if plant:
        await _plant_unworked_stimuli(source, ids)
    before = await target_snapshot(target)

    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT, accepted_unworked=ruling)

    assert exc_info.value.code == "unworked_stimuli"
    assert await target_snapshot(target) == before


async def test_import_graph_unworked_stimuli_reports_revoked_and_suppressed_separately(
    cutover_dbs,
) -> None:
    source, target, ids = cutover_dbs
    tomb_gid = "item:" + "9" * 64
    async with source.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=tomb_gid, unit=UNIT_A, kind="item", table_name="messages", state="tombstoned",
            registered_at=T0, content_hash="a" * 64, tombstoned_at=T1, occurred_at=T0,
        ))
        await conn.execute(sa.insert(GRAPH_STIMULUS), [
            {"unit": UNIT_A, "kind": "new_item", "graph_id": ids.msg_shared, "occurrence": "a1",
             "eligible_at": T1, "recorded_at": T1, "source": "messages", "event_kind": None,
             "room": None, "identity": None, "cues": [], "revision_id": None, "dependents": []},
            {"unit": UNIT_A, "kind": "new_item", "graph_id": tomb_gid, "occurrence": "r1",
             "eligible_at": T1, "recorded_at": T1, "source": "messages", "event_kind": None,
             "room": None, "identity": None, "cues": [], "revision_id": None, "dependents": []},
            {"unit": UNIT_A, "kind": "presence_change", "graph_id": ids.msg_shared,
             "occurrence": "s1", "eligible_at": T1, "recorded_at": T1, "source": "presence_event",
             "event_kind": "stay_began", "room": None, "identity": None, "cues": [],
             "revision_id": None, "dependents": []},
        ])
    emission = EmissionPolicy({"presence_event": {"stay_began": "record_only"}})
    before = await target_snapshot(target)

    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT, emission=emission)
    assert exc_info.value.code == "unworked_stimuli"
    assert f"{UNIT_A}:2026-06=3(actionable=1,revoked=1,suppressed=1)" in exc_info.value.details
    assert await target_snapshot(target) == before

    report = await import_graph(
        source, target, now=T_IMPORT, accepted_unworked={UNIT_A: 3}, emission=emission,
    )
    assert report.unworked_stimuli == (
        UnworkedStimulusCount(UNIT_A, "2026-06", count=3, revoked_or_tombstoned=1, suppressed=1),
    )
    assert report.unworked_stimuli[0].actionable == 1


async def _seed_claim_and_edges(
    conn: sa.ext.asyncio.AsyncConnection, unit: str, dsts: tuple[str, ...],
) -> None:
    claim_id = "claim:" + "7" * 32
    await conn.execute(sa.insert(REGISTRY).values(
        id=claim_id, unit=unit, kind="claim", table_name="claim", state="live", registered_at=T1,
    ))
    await conn.execute(sa.insert(CLAIM).values(
        id=claim_id, unit=unit, kind="claim", basis="inferred", state="live",
        exposure="internal", writer="Admission", identities=[], lineage={},
        occurred_at=T1, asserted_at=T1, reasoning="told", confidence="high",
        part="fact", content="Claim citing media and exchange",
    ))
    for idx, dst in enumerate(dsts, start=1):
        eid = f"edge:{str(idx) * 32}"
        await conn.execute(sa.insert(REGISTRY).values(
            id=eid, unit=unit, kind="edge", table_name="edge", state="live", registered_at=T1,
        ))
        await conn.execute(sa.insert(EDGE).values(
            id=eid, unit=unit, kind="edge", basis="inferred", state="live",
            exposure="internal", writer="Admission", identities=[], lineage={},
            occurred_at=T1, asserted_at=T1, reasoning="told", confidence="high",
            type="draws_on", src_id=claim_id, dst_id=dst,
        ))


async def test_register_without_search_then_import_resolves_live_media_and_exchange(
    pg_admin, pg_template,
) -> None:
    from nora.domain.media import MediaBlob
    from nora.domain.models import NormalizedMessage, PersonRef
    from nora.infra.sql.audit import SqlRecordStore
    from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
    from nora.memory.adapters.register_stored import register_rows
    from nora.persons import Persons
    from nora.policy import Conversation, Policy

    unit = "generated-order-unit"
    room = "generated-order-room"
    people = {"reader": PersonRef("reader", "Generated reader")}
    persons = Persons(people, {("signal", "reader"): "reader"})
    conv = Conversation("signal", frozenset({room}), frozenset(people), unit=unit)
    policy = Policy((conv,), _by_id={("signal", room): conv})

    with (
        _pg_database(pg_admin, pg_template) as source_url,
        _pg_database(pg_admin, pg_template) as target_url,
    ):
        source = create_sql_engine(source_url)
        target = create_sql_engine(target_url)
        try:
            live_msg = NormalizedMessage(
                "signal", room, "group", "reader", None, round(T0.timestamp() * 1000),
                "Generated live photo message", {},
                media_blobs=(MediaBlob("a" * 64, "image/png", 128, "live.png", "attachment"),),
            )
            hidden_msg = NormalizedMessage(
                "signal", room, "group", "reader", None, round(T1.timestamp() * 1000),
                "Generated hidden photo message", {},
                media_blobs=(MediaBlob("b" * 64, "image/png", 64, "hidden.png", "attachment"),),
            )
            await SqlRecordStore(source).append(message=live_msg)
            await SqlRecordStore(source).append(message=hidden_msg)
            await SqlRecordStore(target).append(message=live_msg)

            await register_rows(source, policy=policy, persons=persons, rebuild_search=False)
            sentinel_id = f"{unit}:unit:{unit}"
            async with target.begin() as conn:
                await SqlCognitiveGraph.pointers_in(conn, {(unit, "unit", unit)}, historical_at=T0)
                await conn.execute(sa.delete(GRAPH_SEARCH).where(
                    GRAPH_SEARCH.c.graph_id == sentinel_id,
                ))
            await register_rows(target, policy=policy, persons=persons, rebuild_search=False)

            async with target.connect() as conn:
                live_media = await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id))
                live_exchange = await conn.scalar(sa.select(GRAPH_EXCHANGE.c.graph_id))
                assert live_media and live_exchange
                stim_count = await conn.scalar(
                    sa.select(sa.func.count()).select_from(GRAPH_STIMULUS),
                )
                assert stim_count == 0
                assert not await conn.scalar(sa.select(sa.exists().where(
                    GRAPH_SEARCH.c.graph_id == sentinel_id,
                )))

            async with source.begin() as conn:
                missing_media = await conn.scalar(
                    sa.select(MEDIA_ITEM.c.graph_id).where(MEDIA_ITEM.c.graph_id != live_media),
                )
                assert missing_media
                hidden_msg_gid = await conn.scalar(
                    sa.select(MEDIA_ITEM.c.message_id)
                    .where(MEDIA_ITEM.c.graph_id == missing_media),
                )
                assert hidden_msg_gid is not None
                msg_tbl = METADATA.tables["messages"]
                hidden_item_gid = await conn.scalar(
                    sa.select(msg_tbl.c.graph_id).where(msg_tbl.c.id == hidden_msg_gid),
                )
                assert hidden_item_gid
                await _seed_claim_and_edges(conn, unit, (live_media, live_exchange, missing_media))

            report = await import_graph(source, target, now=T_IMPORT)
            assert {(t.unit, t.graph_id): t.reason for t in report.tombstones} == {
                (unit, missing_media): "missing_in_target",
                (unit, hidden_item_gid): "missing_in_target",
            }
            async with target.connect() as conn:
                for gid in (live_media, live_exchange):
                    assert await conn.scalar(sa.select(REGISTRY.c.state).where(
                        REGISTRY.c.unit == unit, REGISTRY.c.id == gid,
                    )) == "live"
                assert await conn.scalar(sa.select(REGISTRY.c.state).where(
                    REGISTRY.c.unit == unit, REGISTRY.c.id == missing_media,
                )) == "tombstoned"
                stim_count = await conn.scalar(
                    sa.select(sa.func.count()).select_from(GRAPH_STIMULUS),
                )
                assert stim_count == 0
                assert not await conn.scalar(sa.select(sa.exists().where(
                    GRAPH_SEARCH.c.graph_id == sentinel_id,
                )))
        finally:
            await source.dispose()
            await target.dispose()


@pytest.mark.parametrize("history", [True, False])
async def test_import_graph_refuses_an_audit_row_whose_deletion_production_recorded(
    cutover_dbs, history: bool,
) -> None:
    """Copied back, a named tool call would stand beside the record of its own deletion."""
    source, target, ids = cutover_dbs
    async with source.connect() as conn:
        row = (await conn.execute(sa.select(TOOL_CALL_LOG).where(
            TOOL_CALL_LOG.c.graph_id == ids.tool_named_gid,
        ))).mappings().one()
    async with target.begin() as conn:
        if not history:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
        await conn.execute(sa.insert(TOOL_CALL_LOG).values(**{key: row[key] for key in (
            "id", "conversation_id", "conversation_type", "tag_id", "tool_name", "tool_input",
            "tool_result", "created_at",
        )}))
        await conn.execute(sa.delete(TOOL_CALL_LOG).where(TOOL_CALL_LOG.c.id == row["id"]))
    before = await target_snapshot(target)
    if not history:
        await import_graph(source, target, now=T_IMPORT)
        return
    with pytest.raises(GraphImportError) as exc_info:
        await import_graph(source, target, now=T_IMPORT)
    assert exc_info.value.code == "audit_deleted"
    assert exc_info.value.details == (f'tool_call_log:{{"id": "{row["id"]}"}}',)
    assert await target_snapshot(target) == before

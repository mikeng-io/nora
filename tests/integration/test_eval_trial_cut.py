"""A registered T2 clone admits only the source state held at the trial's T1."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from evals.frontdoor import Admitted
from evals.journey_graph import Cause, JourneyGraph
from evals.templates_cli import _print_survey
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY, GRAPH_SEARCH, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.schema import (
    CULTURE_REVISION,
    EVENTS,
    EXTRACTION,
    EXTRACTION_ATTEMPT,
    MESSAGES,
    PRESENCE_CORRIDOR_SPEED,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_OCCUPANCY,
    PRESENCE_PLACE_RHYTHM,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    ROW_HISTORY,
    SOURCE_HEALTH,
)
from nora.infra.sql.snapshot_at import seed
from nora.memory import wire
from nora.subject import sandbox_registration
from nora.subject.eval_evidence import EvidenceError, read_events
from nora.subject.journey import envelope
from nora.subject.obtain import default_policy
from nora.subject.sandbox import sandbox_database
from nora.subject.sandbox_registration import RegisteredTemplates, _registration_inputs
from nora.subject.sandbox_trial import _prune_exchange_edges, trim_trial, verify_trial_cut
from tests.integration.subject.eval_runner_support import evidence_run
from tests.integration.trial_catalog_rows import seed_catalog_cut

ROOM = ("signal", "generated-room")
UNIT = "generated-unit"
T1 = datetime(2026, 8, 4, tzinfo=UTC)
T2 = T1 + timedelta(seconds=1)
LATER = T1 + timedelta(milliseconds=1)
BEFORE_MS = int(T1.timestamp() * 1000)
STIMULUS = envelope(SimpleNamespace(_account_key="generated-account"), ROOM[1], BEFORE_MS + 1)


async def _message(conn: AsyncConnection, at: datetime, text: str) -> int:
    key = await conn.scalar(sa.insert(MESSAGES).values(
        platform=ROOM[0], conversation_id=ROOM[1], conversation_type="group",
        sender_id=STIMULUS.sender_id, ts=int(at.timestamp() * 1000),
        platform_message_id=str(int(at.timestamp() * 1000)), created_at=at.isoformat(),
        asserted_at=at, body=text,
    ).returning(MESSAGES.c.id))
    assert key is not None
    return key


@pytest.fixture
async def registered_trial(
    clean_pg_url: str, pg_template: str,
) -> AsyncIterator[tuple[str, AsyncEngine, str, str]]:
    async with AsyncExitStack() as stack:
        source = create_sql_engine(clean_pg_url)
        stack.push_async_callback(source.dispose)
        async with source.begin() as conn:
            old = await _message(conn, T1, "earlier body")
            future = await _message(conn, LATER, "later stimulus")
            deleted = await _message(conn, T1, "held at the trial cut")
            await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == deleted))
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == old).values(
                body="edited after the trial",
            ))
            # Fix system time of the trigger images in their write order.
            await conn.execute(sa.text("""
                UPDATE row_history SET
                    recorded_at = CASE WHEN op IN ('update', 'delete') OR row_key->>'id' = :future
                                       THEN CAST(:later AS timestamptz)
                                       ELSE CAST(:at AS timestamptz) END,
                    superseded_at = CASE WHEN superseded_by IS NOT NULL
                                         THEN CAST(:later AS timestamptz) END
                 WHERE table_name = 'messages'
            """), {"at": T1, "later": LATER, "future": str(future)})
            await conn.execute(sa.insert(CULTURE_REVISION), [
                {"culture_key": "generated", "body": body, "established_by": "generated",
                 "recorded_at": at, "written_at": int(at.timestamp() * 1000)}
                for at, body in ((T1, "earlier revision"), (LATER, "later revision"))
            ])
        template_url = await stack.enter_async_context(
            sandbox_database(clean_pg_url, template=pg_template),
        )
        template = create_sql_engine(template_url)
        await seed(source, template, T2)
        policy, persons = _registration_inputs(default_policy(ROOM, unit=UNIT), "", None)
        await wire.register_rows(template, policy=policy, persons=persons)
        async with template.connect() as conn:
            keys = dict((await conn.execute(sa.select(MESSAGES.c.id, MESSAGES.c.graph_id))).all())
            assert set(keys) == {old, future} and all(keys.values())
            assert await conn.scalar(sa.select(sa.func.count()).where(
                GRAPH_SEARCH.c.table_name == "messages",
            )) == 0
            assert await conn.scalar(sa.select(sa.func.count()).where(
                GRAPH_SEARCH.c.table_name == "graph_exchange",
            )) >= 1
            items = sa.select(EDGE.c.src_id).where(EDGE.c.writer == "SqlCognitiveGraph")
            assert set(await conn.scalars(items)) == set(keys.values())
            exchange_citations = sa.select(EDGE.c.dst_id).where(
                EDGE.c.writer == "SqlExchanges", EDGE.c.type == "cites",
            )
            assert set(await conn.scalars(exchange_citations)) == set(keys.values())
        await template.dispose()
        name = template.url.database
        assert name is not None
        url = await stack.enter_async_context(sandbox_database(clean_pg_url, template=name))
        trial = create_sql_engine(url)
        stack.push_async_callback(trial.dispose)
        yield url, trial, keys[old], keys[future]


async def test_rewind_removes_later_sources_and_restores_a_prior_image(registered_trial):
    url, trial, old_graph_id, future_graph_id = registered_trial
    await trim_trial(url, BEFORE_MS, T2)
    async with trial.connect() as conn:
        assert set(await conn.scalars(sa.select(MESSAGES.c.body))) == {
            "earlier body", "held at the trial cut",
        }
        items = sa.select(EDGE.c.src_id).where(EDGE.c.writer == "SqlCognitiveGraph")
        assert (await conn.scalars(items)).all() == [old_graph_id]
        assert await conn.scalar(sa.select(sa.exists().where(
            ENTITY.c.unit == UNIT, ENTITY.c.pointer_kind == "room",
            ENTITY.c.pointer_ref == ROOM[1],
        )))
        assert await conn.scalar(sa.text(
            "SELECT count(*) FROM registry WHERE id = :id"
        ), {"id": future_graph_id}) == 0
        assert await conn.scalar(sa.text(
            "SELECT count(*) FROM graph_search WHERE graph_id = :id"
        ), {"id": future_graph_id}) == 0
        assert await conn.scalar(sa.text(
            "SELECT count(*) FROM row_history WHERE table_name = 'messages'"
        )) == 2
        assert (await conn.scalars(sa.select(CULTURE_REVISION.c.body))).all() == [
            "earlier revision",
        ]
        exchange_text = await conn.scalar(sa.text(
            "SELECT text FROM graph_search WHERE table_name = 'graph_exchange' "
            "AND text LIKE '%earlier body%'"
        ))
        assert exchange_text is not None
        assert "edited after trial" not in exchange_text


async def test_rewind_leaves_one_exact_match_for_the_replayed_stimulus(registered_trial):
    url, trial, _, _ = registered_trial
    graph = JourneyGraph(trial, UNIT, ROOM)
    cause = Cause(Admitted(STIMULUS, {}, []))
    async with trial.connect() as conn:
        original_id = await graph.message_id(conn, cause)
        assert original_id is not None
    await trim_trial(url, BEFORE_MS, T2)
    async with trial.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO registry (id, unit, kind, table_name) "
            "VALUES ('generated-replay', :unit, 'item', 'messages')"
        ), {"unit": UNIT})
        key = await _message(conn, LATER, "replayed stimulus")
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == key).values(
            graph_id="generated-replay", unit=UNIT,
        ))
        assert await graph.message_id(conn, cause) == "generated-replay"


@pytest.mark.fresh_database
async def test_cut_gate_refuses_a_future_row_in_a_new_catalog_table(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "CREATE TABLE generated_clock_probe (observed_at timestamptz NOT NULL)"
            ))
            await conn.execute(sa.text(
                "INSERT INTO generated_clock_probe VALUES (:at), (:later)"
            ), {"at": T1, "later": LATER})
        with pytest.raises(
            EvidenceError, match=r"trial cut gate: future rows \(generated_clock_probe=1\)",
        ):
            await verify_trial_cut(clean_pg_url, BEFORE_MS, T2)
    finally:
        await engine.dispose()


async def test_catalog_trim_rewinds_populated_tables_with_guards_active(
    clean_pg_url, pg_template,
):
    at = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
    later = at + timedelta(seconds=1)
    async with sandbox_database(clean_pg_url, template=pg_template) as url:
        engine = create_sql_engine(url)
        try:
            async with engine.begin() as conn:
                expected = await seed_catalog_cut(conn, at - timedelta(seconds=1), later)
                at_ms = int(at.timestamp() * 1000)
                fixes = []
                for clock in (at_ms - 1, at_ms + 1):
                    fix = await conn.scalar(sa.insert(PRESENCE_FIXES).values(
                        circle_id="generated-circle", person_id="generated-probe",
                        ts=clock, recorded_at=clock, lat=0, lng=0, wire_state="generated",
                    ).returning(PRESENCE_FIXES.c.id))
                    fixes.append(fix)
                await conn.execute(sa.update(PRESENCE_FIXES).where(
                    PRESENCE_FIXES.c.id == fixes[0],
                ).values(lat=1))
                fix_history = sa.update(ROW_HISTORY).where(
                    ROW_HISTORY.c.table_name == "presence_fixes",
                    ROW_HISTORY.c.image["id"].as_integer().in_(fixes),
                )
                await conn.execute(fix_history.where(ROW_HISTORY.c.op == "insert").values(
                    recorded_at=later + timedelta(seconds=1),
                    superseded_at=sa.case(
                        (ROW_HISTORY.c.superseded_at.is_not(None), later + timedelta(seconds=2)),
                    ),
                ))
                await conn.execute(fix_history.where(ROW_HISTORY.c.op == "update").values(
                    recorded_at=later,
                ))
            await trim_trial(url, at_ms, later)
            async with engine.connect() as conn:
                for name, (early, late) in expected.items():
                    relation = sa.table(name, *(sa.column(key) for key in early), schema="public")
                    rows = (await conn.execute(sa.select(relation))).mappings().all()
                    assert early in rows, name
                    assert late not in rows, name
                survived = (await conn.scalars(sa.select(PRESENCE_FIXES.c.id).where(
                    PRESENCE_FIXES.c.id.in_(fixes),
                ))).all()
                assert survived == fixes[:1]
                assert await conn.scalar(sa.text("SHOW session_replication_role")) == "origin"
                with pytest.raises(sa.exc.DBAPIError, match="computer_events is append-only"):
                    await conn.execute(sa.text("DELETE FROM computer_events"))
        finally:
            await engine.dispose()

async def test_chained_moment_trial_matches_a_direct_rewind(registered_trial):
    source_url, root_engine, _, _ = registered_trial
    root = make_url(source_url).database
    assert root is not None
    middle = T1 + timedelta(milliseconds=10)
    async with root_engine.begin() as conn:
        for offset in (5, 15):
            clock = BEFORE_MS + offset
            await conn.execute(sa.insert(PRESENCE_FIXES).values(
                circle_id="generated-circle", person_id="generated-probe", ts=clock,
                recorded_at=clock, lat=0, lng=0, wire_state="generated",
            ))
    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack)
        names = await templates.rewind_moments(source_url, root, (T1, T2, middle, T1))
        assert len(names) == 3 and len(set(names)) == 3
        assert await templates.rewind_moments(source_url, root, (T2, middle, T1)) == names
        middle_url = await stack.enter_async_context(sandbox_database(
            source_url, template=names[1],
        ))
        middle_engine = create_sql_engine(middle_url)
        stack.push_async_callback(middle_engine.dispose)
        async with middle_engine.connect() as conn:
            assert await conn.scalar(sa.text("""
                SELECT EXISTS (
                    SELECT FROM pg_indexes WHERE schemaname = 'public'
                    AND tablename = 'presence_fixes' AND indexname LIKE 'nora_e6_cut_%'
                    AND indexdef LIKE '%USING btree (ts)%'
                )
            """))
            fixes = await conn.scalars(sa.select(PRESENCE_FIXES.c.ts))
            assert fixes.all() == [BEFORE_MS + 5]
        chained = await stack.enter_async_context(sandbox_database(source_url, template=names[-1]))
        direct = await stack.enter_async_context(sandbox_database(source_url, template=root))
        await trim_trial(direct, BEFORE_MS, T2)
        await verify_trial_cut(chained, BEFORE_MS, T2)
        states = []
        for url in (chained, direct):
            engine = create_sql_engine(url)
            stack.push_async_callback(engine.dispose)
            async with engine.connect() as conn:
                states.append([(await conn.execute(sa.text(sql))).all() for sql in (
                    "SELECT id, ts, body, graph_id, unit FROM messages ORDER BY id",
                    "SELECT id, unit, kind FROM registry ORDER BY id, unit",
                    "SELECT graph_id, unit, text FROM graph_search ORDER BY graph_id, unit",
                    "SELECT culture_key, body FROM culture_revision ORDER BY id",
                    "SELECT ts FROM presence_fixes ORDER BY ts",
                    "SELECT writer, src_id, dst_id FROM edge ORDER BY writer, src_id, dst_id",
                )])
        assert states[0] == states[1]
        assert {row.body for row in states[0][0]} == {"earlier body", "held at the trial cut"}
        assert states[0][4] == []
        assert {edge.src_id for edge in states[0][5] if edge.writer == "SqlCognitiveGraph"} == {
            registered_trial[2]
        }
        assert registered_trial[3] not in {
            edge.src_id for edge in states[0][5]
        } | {edge.dst_id for edge in states[0][5]}


async def test_chained_rewind_prunes_a_registered_birth_without_history(registered_trial):
    source_url, root_engine, _, _ = registered_trial
    root = make_url(source_url).database
    assert root is not None
    early_graph = "generated-earlier-probe"
    later_graph = "generated-later-probe"
    async with root_engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": "item", "table_name": "source_health"}
            for key in (early_graph, later_graph)
        ])
        ids = []
        for at, key in ((T1, early_graph), (LATER, later_graph)):
            ids.append(await conn.scalar(sa.insert(SOURCE_HEALTH).values(
                source="presence", scope="generated", event="poll", outcome="ok",
                recorded_at=at, at_ms=round(at.timestamp() * 1000),
                asserted_at=at, occurred_at=at, graph_id=key, unit=UNIT,
            ).returning(SOURCE_HEALTH.c.id)))
        early_id, later_id = ids
        history = ROW_HISTORY.c
        await conn.execute(sa.update(ROW_HISTORY).where(
            history.table_name == "source_health", history.row_key["id"].as_integer() == early_id,
        ).values(recorded_at=T1))
        await conn.execute(sa.update(SOURCE_HEALTH).where(SOURCE_HEALTH.c.id == early_id).values(
            recorded_at=LATER, detail="later write",
        ))
        projected_id = await _message(conn, T1, "generated projection source")
    policy, persons = _registration_inputs(default_policy(ROOM, unit=UNIT), "", None)
    await wire.register_rows(root_engine, policy=policy, persons=persons)
    async with root_engine.begin() as conn:
        projected_message = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.id == projected_id,
        ))
        projected = await conn.scalar(sa.select(EDGE.c.src_id).where(
            EDGE.c.writer == "SqlExchanges", EDGE.c.type == "cites",
            EDGE.c.dst_id == projected_message, EDGE.c.state == "live",
        ))
        assert projected is not None
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == projected,
        ).values(asserted_at=LATER))

    async with AsyncExitStack() as stack:
        templates = RegisteredTemplates(stack)
        first, = await templates.rewind_moments(source_url, root, (T2,))
        first_url = await stack.enter_async_context(sandbox_database(source_url, template=first))
        engine = create_sql_engine(first_url)
        stack.push_async_callback(engine.dispose)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.select(SOURCE_HEALTH.c.graph_id).where(
                SOURCE_HEALTH.c.id == later_id,
            )) == later_graph
            assert not await conn.scalar(sa.select(sa.exists().where(
                history.table_name == "source_health",
                history.row_key["id"].as_integer() == later_id,
            )))
            assert await conn.scalar(sa.select(GRAPH_SEARCH.c.asserted_at).where(
                GRAPH_SEARCH.c.graph_id == projected,
            )) == LATER

        reused, earlier = await templates.rewind_moments(source_url, root, (T2, T1))
        assert reused == first
        earlier_url = await stack.enter_async_context(sandbox_database(
            source_url, template=earlier,
        ))
        engine = create_sql_engine(earlier_url)
        stack.push_async_callback(engine.dispose)
        async with engine.connect() as conn:
            assert (await conn.execute(sa.select(
                SOURCE_HEALTH.c.graph_id, SOURCE_HEALTH.c.recorded_at, SOURCE_HEALTH.c.detail,
            ))).one() == (early_graph, T1, "")
            assert not await conn.scalar(sa.select(sa.exists().where(REGISTRY.c.id == later_graph)))
            assert await conn.scalar(sa.select(GRAPH_SEARCH.c.asserted_at).where(
                GRAPH_SEARCH.c.graph_id == projected,
            )) == T1


async def test_pruning_drops_an_exchange_edge_when_its_key_or_an_endpoint_goes(clean_pg_url):
    rows = [
        ("gone-edge", "u", "SqlExchanges", "kept-a", "kept-b"),
        ("e-src", "u", "SqlExchanges", "gone", "kept-b"),
        ("e-dst", "u", "SqlExchanges", "kept-a", "gone"),
        ("e-kept", "u", "SqlExchanges", "kept-a", "kept-b"),
        ("e-restored", "u", "SqlExchanges", "restored", "kept-b"),
        ("e-other-unit", "v", "SqlExchanges", "gone", "kept-b"),
        ("e-other-writer", "u", "SqlCognitiveGraph", "gone", "kept-b"),
    ]
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            await conn.execute(sa.text("""
                CREATE TEMP TABLE trial_delta (
                    table_name text, row_key jsonb, image jsonb, PRIMARY KEY (table_name, row_key)
                ) ON COMMIT DROP
            """))
            await conn.execute(sa.text("""
                INSERT INTO trial_delta VALUES
                    ('registry', '{"id": "gone-edge", "unit": "u"}', NULL),
                    ('registry', '{"id": "gone", "unit": "u"}', NULL),
                    ('registry', '{"id": "restored", "unit": "u"}', '{}')
            """))
            await conn.execute(sa.insert(EDGE), [
                {"id": key, "unit": unit, "kind": "edge", "basis": "computed", "state": "live",
                 "writer": writer, "exposure": "external", "type": "about",
                 "src_id": src, "dst_id": dst}
                for key, unit, writer, src, dst in rows
            ])
            await _prune_exchange_edges(conn)
            assert set(await conn.scalars(sa.select(EDGE.c.id))) == {
                "e-kept", "e-restored", "e-other-unit", "e-other-writer",
            }
            dropped = set(await conn.scalars(sa.text(
                "SELECT row_key->>'id' FROM trial_delta WHERE image IS NULL")))
            assert dropped == {"gone", "gone-edge", "e-src", "e-dst"}
    finally:
        await engine.dispose()


async def test_chained_rewind_drops_future_mobility_and_its_graph_rows(registered_trial, tmp_path):
    source_url, trial, _, _ = registered_trial
    root = make_url(source_url).database
    assert root is not None
    bins = PRESENCE_OCCUPANCY.c
    async with trial.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        places = {}
        for key, last_seen in (("held-place", BEFORE_MS), ("later-place", BEFORE_MS + 1)):
            places[key] = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id="generated-subject", circle_id="generated-circle", build_id=build,
                build_lineage={}, lat=0, lng=0, radius_m=5, source_kind="unlabeled",
                place_confidence=0, first_seen_ts=BEFORE_MS - 1000, last_seen_ts=last_seen,
                recorded_at=T1,
            ).returning(PRESENCE_DERIVED_PLACES.c.id))
        await conn.execute(sa.insert(PRESENCE_STAYS).values(
            subject_id="generated-subject", person_id="generated-subject",
            circle_id="generated-circle",
            build_id=build, build_lineage={}, place_id=places["later-place"],
            started_ts=BEFORE_MS - 1000, ended_ts=BEFORE_MS, recorded_at=T1,
            lat=0, lng=0, radius_m=5, fix_count=3,
        ))
        await conn.execute(sa.insert(PRESENCE_PLACE_RHYTHM).values(
            subject_id="generated-subject", place_id=places["held-place"],
            build_id=build, build_lineage={}, recorded_at=T1, updated_ts=BEFORE_MS + 1,
        ))
        corridor = await conn.scalar(sa.insert(PRESENCE_CORRIDORS).values(
            subject_id="generated-subject", build_id=build, build_lineage={},
            sequence=["generated road"], sample_count=2, first_seen_ts=BEFORE_MS - 1000,
            last_seen_ts=BEFORE_MS + 1, recorded_at=T1,
        ).returning(PRESENCE_CORRIDORS.c.id))
        await conn.execute(sa.insert(PRESENCE_CORRIDOR_SPEED).values(
            subject_id="generated-subject", corridor_id=corridor, hour_of_week=1,
            p50_kmh=10, p90_kmh=15, sample_count=2, updated_ts=BEFORE_MS,
        ))
        for hour, key, place, update in (
            (1, "held-bin", "held-place", BEFORE_MS),
            (2, "updated-bin", "held-place", BEFORE_MS + 1),
            (3, "dependent-bin", "later-place", BEFORE_MS),
        ):
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="aggregate", table_name="presence_occupancy",
            ))
            await conn.execute(sa.insert(ROW_HISTORY).values(
                table_name="registry", row_key={"id": key, "unit": UNIT}, op="backfill",
                image={"id": key, "unit": UNIT, "kind": "aggregate", "state": "live",
                       "table_name": "presence_occupancy", "registered_at": T1.isoformat()},
                recorded_at=T1,
            ))
            await conn.execute(sa.insert(PRESENCE_OCCUPANCY).values(
                subject_id="generated-subject", place_id=places[place], build_id=build,
                build_lineage={}, recorded_at=T1, updated_ts=update, asserted_at=T1,
                hour_of_week=hour, dwell_ms=1000, graph_id=key, unit=UNIT,
            ))
            await conn.execute(sa.insert(GRAPH_SEARCH).values(
                graph_id=key, unit=UNIT, text=key, table_name="presence_occupancy",
                asserted_at=T1,
            ))

    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack)
            newest, oldest = await templates.rewind_moments(source_url, root, (T2, T1))
            for name, expected in (
                (newest, ["dependent-bin", "held-bin", "updated-bin"]), (oldest, ["held-bin"]),
            ):
                url = await stack.enter_async_context(sandbox_database(source_url, template=name))
                engine = create_sql_engine(url)
                stack.push_async_callback(engine.dispose)
                async with engine.connect() as conn:
                    assert (await conn.scalars(sa.select(bins.graph_id)
                                               .order_by(bins.graph_id))).all() == expected
                    assert (await conn.scalars(sa.select(REGISTRY.c.id).where(
                        REGISTRY.c.table_name == "presence_occupancy",
                    ).order_by(REGISTRY.c.id))).all() == expected
                    assert (await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
                        GRAPH_SEARCH.c.table_name == "presence_occupancy",
                    ).order_by(GRAPH_SEARCH.c.graph_id))).all() == expected
                    history_id = ROW_HISTORY.c.row_key["id"].as_string()
                    assert (await conn.scalars(sa.select(history_id).where(
                        ROW_HISTORY.c.table_name == "registry",
                        ROW_HISTORY.c.image["table_name"].as_string() == "presence_occupancy",
                    ).order_by(history_id))).all() == expected
                    links = await conn.scalars(sa.select(PRESENCE_STAYS.c.place_id))
                    assert links.all() == [places["later-place"] if name == newest else None]
    cuts = [event for event in read_events(evidence.path) if event["kind"] == "moment.rewound"]
    assert cuts[0]["mobility_deleted"].get("presence_occupancy", 0) == 0
    assert cuts[1]["mobility_deleted"] == {
        "presence_occupancy": 2, "presence_place_rhythm": 1, "presence_derived_places": 1,
        "presence_corridors": 1, "presence_corridor_speed": 1,
    }


async def test_rewind_clears_unrecorded_event_venue_resolution(registered_trial):
    url, trial, _, _ = registered_trial
    event = uuid4()
    schedule = T2 + timedelta(days=5)
    resolved = {
        "venue_place_id": "generated-id", "venue_name": "generated-venue",
        "venue_address": "generated-address", "venue_rating": 4.0, "venue_price_level": "high",
        "venue_maps_url": "https://example.invalid/", "venue_district": "generated-district",
        "venue_city": "generated-city", "venue_resolved_at": LATER,
    }
    async with trial.begin() as conn:
        await conn.execute(sa.insert(EVENTS).values(
            id=event, conversation_id=ROOM[1], title="generated", created_by="generated",
            created_at=T1, when=schedule, venue_text="as stated", status="confirmed", **resolved,
        ))
        await conn.execute(sa.update(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "events",
        ).values(op="backfill", recorded_at=T1))
    await trim_trial(url, BEFORE_MS, T2)
    async with trial.connect() as conn:
        row = (await conn.execute(sa.select(EVENTS).where(EVENTS.c.id == event))).mappings().one()
        assert row["when"] == schedule
        assert row["venue_text"] == "as stated"
        assert row["created_at"] == T1
        assert row["status"] == "confirmed"
        assert {key: row[key] for key in resolved} == {
            key: "" if key == "venue_price_level" else None for key in resolved
        }


async def test_vacuumed_kept_moments_can_be_cloned_and_keep_their_gate_receipt(
    registered_trial, tmp_path, monkeypatch,
):
    source_url, trial, _, _ = registered_trial
    root = make_url(source_url).database
    assert root is not None
    await trial.dispose()
    monkeypatch.setattr(sandbox_registration, "_TRIAL_GATE_SECONDS", 0)
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            build = RegisteredTemplates(stack, code_sha="a" * 40, keep=True)
            stack.push_async_callback(build.discard_published, source_url)
            newest, earliest = await build.rewind_moments(source_url, root, (T2, T1))
            reader = RegisteredTemplates(stack)
            await reader._ready_kept_moment(source_url, earliest, T1, T2)
            assert reader.moment_verified_at_build(source_url, earliest, T1, T2)
            assert not reader.moment_verified_at_build(source_url, earliest, T2, T2)
            async with sandbox_database(source_url, template=earliest) as url:
                await verify_trial_cut(url, BEFORE_MS, T2)
            legacy = reader._moment_name(source_url, root, T2, "b" * 40)
            async with sandbox_database(source_url, template=newest, name=legacy):
                await reader._ready_kept_moment(source_url, legacy, T2, T2)
                assert reader.moment_verified_at_build(source_url, legacy, T2, T2)
    rewinds = [row for row in read_events(evidence.path) if row["kind"] == "moment.rewound"]
    assert len(rewinds) == 2
    assert all(row["vacuum_seconds"] > 0 and row["steps_seconds"]["vacuumed_gate"] > 0
               for row in rewinds)


async def test_moment_survey_reports_both_gates_and_drops_its_chain(
    registered_trial, tmp_path, capsys,
):
    source_url, trial, _, later = registered_trial
    root = make_url(source_url).database
    assert root is not None
    async with trial.begin() as conn:
        await conn.execute(sa.text("""
            CREATE TABLE generated_survey_probe (
                parent integer REFERENCES messages(id), observed_at timestamptz, marker text
            )
        """))
        await conn.execute(sa.text("""
            INSERT INTO generated_survey_probe
            SELECT id, :later, 'private-probe-marker' FROM messages WHERE graph_id = :graph
        """), {"later": LATER, "graph": later})
    await trial.dispose()
    cuts = (T2, T1, T1 - timedelta(seconds=1))
    results = []
    with evidence_run(tmp_path) as evidence:
        async with AsyncExitStack() as stack:
            templates = RegisteredTemplates(stack, reuse_template=root, keep=True)
            await templates.survey_moments(source_url, root, cuts, results)
        _print_survey(results)
    assert [row.cut for row in results] == [cut.isoformat() for cut in cuts]
    assert [row.status for row in results] == ["PASS", "ERROR", "ERROR"]
    for row in results[1:]:
        assert row.future_rows["generated_survey_probe.observed_at"] == 1
        assert row.unreverted_updates["generated_survey_probe.observed_at"] == 1
        assert row.fk_orphans == {
            "generated_survey_probe.generated_survey_probe_parent_fkey (parent)": 1,
        }
    events = read_events(evidence.path)
    assert "private-probe-marker" not in str(events) + capsys.readouterr().out
    assert len([row for row in events if row["kind"] == "moment.survey"]) == 3
    linked = [row["template"] for row in events if row["kind"] == "moment.rewound"]
    assert len(set(linked)) == 3
    async with trial.connect() as conn:
        assert not await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_database WHERE datname = ANY(:linked))"
        ), {"linked": linked})
        assert not await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_indexes WHERE indexname LIKE 'nora_e6_cut_%')"
        ))


@pytest.mark.parametrize("has_history", [True, False], ids=["restored", "refused"])
async def test_rewind_restores_retired_extraction_and_keeps_its_attempt(
    registered_trial, tmp_path, has_history,
):
    url, trial, _, _ = registered_trial
    async with trial.begin() as conn:
        parent = await conn.scalar(sa.insert(EXTRACTION).values(
            unit=UNIT, platform=ROOM[0], origin_room=ROOM[1], source_ids=[], context_ids=[],
            snapshot={}, version=1, model="generated", created_at=T1, due_at=T1,
        ).returning(EXTRACTION.c.id))
        attempt = await conn.scalar(sa.insert(EXTRACTION_ATTEMPT).values(
            extraction_id=parent, attempt=1, model="generated", started_at=T1,
        ).returning(EXTRACTION_ATTEMPT.c.id))
        if has_history:
            await conn.execute(sa.update(ROW_HISTORY).where(
                ROW_HISTORY.c.table_name.in_(("extraction", "extraction_attempt")),
            ).values(recorded_at=T1))
        await conn.execute(sa.update(EXTRACTION).where(EXTRACTION.c.id == parent).values(
            retired_at=LATER, state="retired",
        ))

    if has_history:
        await trim_trial(url, BEFORE_MS, T2)
        expected = (None, "pending")
    else:
        with (
            evidence_run(tmp_path) as evidence,
            pytest.raises(EvidenceError, match=r"unreverted updates \(extraction=1\)"),
        ):
            await trim_trial(url, BEFORE_MS, T2)
        [gate] = [row for row in read_events(evidence.path) if row["kind"] == "trial.cut"]
        assert gate["status"] == "ERROR"
        assert gate["unreverted_updates"] == {"extraction": 1}
        expected = (LATER, "retired")
    async with trial.connect() as conn:
        assert (await conn.execute(sa.select(
            EXTRACTION.c.retired_at, EXTRACTION.c.state,
        ).where(EXTRACTION.c.id == parent))).one() == expected
        assert await conn.scalar(sa.select(EXTRACTION_ATTEMPT.c.extraction_id).where(
            EXTRACTION_ATTEMPT.c.id == attempt,
        )) == parent


async def test_rewind_applies_fk_delete_actions_in_replica_mode(registered_trial):
    url, trial, _, _ = registered_trial
    async with trial.begin() as conn:
        for name, action in (("generated_cascade", "CASCADE"), ("generated_null", "SET NULL")):
            await conn.execute(sa.text(
                f"CREATE TABLE {name} (message_id integer REFERENCES messages(id) "
                f"ON DELETE {action}, created_at timestamptz)"
            ))
            await conn.execute(sa.text(
                f"INSERT INTO {name} SELECT id, :at FROM messages WHERE ts > :cut"  # noqa: S608
            ), {"at": T1, "cut": BEFORE_MS})
    await trim_trial(url, BEFORE_MS, T2)
    async with trial.connect() as conn:
        assert await conn.scalar(sa.text("SELECT count(*) FROM generated_cascade")) == 0
        null_ref, = (await conn.execute(sa.text("SELECT message_id FROM generated_null"))).one()
        assert null_ref is None


async def test_rewind_keeps_registered_rollup_pair_and_restores_content(registered_trial):
    url, trial, _, _ = registered_trial
    async with trial.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="current", created_at=T1,
        ).returning(ROLLUP_BUILD.c.id))
        # Reproduce a row carried through the cutover's NOT VALID constraint.
        await conn.execute(sa.text(
            "ALTER TABLE rollup_colocation DROP CONSTRAINT ck_rollup_colocation_graph_pair"
        ))
        row = await conn.scalar(sa.insert(ROLLUP_COLOCATION).values(
            build_id=build, unit=UNIT, build_lineage={}, valid_from_ms=BEFORE_MS - 1000,
            valid_to_ms=BEFORE_MS, as_of_ms=BEFORE_MS, recorded_at=T1,
            persons=[], lat=0, lng=0, radius_m=4, stay_count=1, place_label="held",
        ).returning(ROLLUP_COLOCATION.c.id))
        await conn.execute(sa.text(
            "ALTER TABLE rollup_colocation ADD CONSTRAINT ck_rollup_colocation_graph_pair "
            "CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID"
        ))
        await conn.execute(sa.update(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name.in_(("rollup_build", "rollup_colocation")),
        ).values(recorded_at=T1))
    policy, persons = _registration_inputs(default_policy(ROOM, unit=UNIT), "", None)
    report = await wire.register_rows(trial, policy=policy, persons=persons)
    assert report["rollup_colocation"].registered == 1
    async with trial.begin() as conn:
        graph = await conn.scalar(sa.select(ROLLUP_COLOCATION.c.graph_id))
        assert graph is not None
        await conn.execute(sa.update(ROLLUP_COLOCATION).where(
            ROLLUP_COLOCATION.c.id == row,
        ).values(place_label="later"))
        await conn.execute(sa.update(ROW_HISTORY).where(
            ROW_HISTORY.c.table_name == "rollup_colocation", ROW_HISTORY.c.op == "update",
            ROW_HISTORY.c.superseded_at.is_(None),
        ).values(recorded_at=LATER))
    await trim_trial(url, BEFORE_MS, T2)
    async with trial.connect() as conn:
        assert (await conn.execute(sa.select(
            ROLLUP_COLOCATION.c.unit, ROLLUP_COLOCATION.c.graph_id, ROLLUP_COLOCATION.c.place_label,
        ))).one() == (UNIT, graph, "held")


async def test_rewind_reports_constraint_identifiers_without_row_detail(registered_trial, tmp_path):
    url, trial, _, _ = registered_trial
    async with trial.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE messages ADD CONSTRAINT ck_generated_rewind "
            "CHECK (body <> 'earlier body') NOT VALID"
        ))
    with (
        evidence_run(tmp_path) as evidence,
        pytest.raises(
            EvidenceError, match=r"table_name=messages constraint_name=ck_generated_rewind",
        ) as failure,
    ):
        await trim_trial(url, BEFORE_MS, T2)
    [gate] = [row for row in read_events(evidence.path) if row["kind"] == "trial.cut"]
    assert (gate["table_name"], gate["constraint_name"]) == ("messages", "ck_generated_rewind")
    assert "earlier body" not in str(failure.value) + str(gate)


@pytest.mark.fresh_database
async def test_trial_fk_gate_refuses_an_orphan(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "CREATE TABLE generated_parent (id integer PRIMARY KEY, observed_at timestamptz)"
            ))
            await conn.execute(sa.text(
                "CREATE TABLE generated_child (parent_id integer, observed_at timestamptz, "
                "CONSTRAINT generated_parent_fk FOREIGN KEY (parent_id) "
                "REFERENCES generated_parent (id))"
            ))
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            await conn.execute(sa.text("INSERT INTO generated_child VALUES (1, :at)"), {"at": T1})
        with pytest.raises(EvidenceError, match=r"generated_child.generated_parent_fk=1"):
            await verify_trial_cut(clean_pg_url, BEFORE_MS, T2)
    finally:
        await engine.dispose()
